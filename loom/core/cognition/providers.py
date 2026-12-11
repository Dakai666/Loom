"""
LLM Provider abstractions.

All providers expose a single async `chat()` method that returns a
normalized `LLMResponse`.  The rest of the framework never imports
a provider SDK directly — it always goes through this interface.

Supported providers
-------------------
OpenAIProvider     — api.openai.com/v1 (OpenAI-compatible chat completions)
CodexResponsesProvider — chatgpt.com/backend-api/codex/responses (Codex OAuth)
XAIResponsesProvider — api.x.ai/v1/responses (xAI OAuth)
AnthropicProvider  — api.anthropic.com  (also MiniMax via base_url="https://api.minimax.io/anthropic")
OpenRouterProvider — openrouter.ai/api/v1 (OpenAI-compatible aggregator)
OpenCodeGoProvider — opencode.ai/inference/go/openai/v1 (OpenCode Console
                     subscription gateway, provider id "opencode-go"; fronts
                     DeepSeek / GLM / Qwen / Kimi / MiniMax / … behind one
                     personal API key, model ids passed through verbatim)
DeepSeek           — official api.deepseek.com via Anthropic-compatible endpoint
                     (registered as AnthropicProvider with name="deepseek",
                      base_url="https://api.deepseek.com/anthropic")
OllamaProvider     — local Ollama server (default http://localhost:11434/v1)
LMStudioProvider   — local LM Studio server (default http://localhost:1234/v1)

Internal message format (OpenAI-style, used as canonical across the framework)
----
User:      {"role": "user", "content": "..."}
Assistant: {"role": "assistant", "content": "...", "tool_calls": [...]}  # tool_calls optional
           May also carry "_thinking_blocks": [{"type": "thinking", "thinking": "..."}]
Tool:      {"role": "tool", "tool_call_id": "...", "content": "..."}
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from .forensics import get_forensics
from . import vision as _vision
from .responses_sse import QUOTA_FAILURE_TYPE, ResponsesProviderError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Retry helper
# ---------------------------------------------------------------------------

_RETRYABLE_STATUSES = {429, 500, 502, 503, 504, 529}


class SensitiveContentError(RuntimeError):
    """A provider rejected input as sensitive/disallowed content.

    Distinct from a transient 5xx: retrying the identical payload can
    never succeed, so this is non-retryable. The session layer catches
    it to self-heal (strip the offending image, or redact fetched external
    content, from history and retry) rather than wedging the conversation.

    Kept a ``RuntimeError`` subclass so existing broad handlers that
    don't know about it still degrade gracefully.
    """


def _is_sensitive_content_rejection(exc: BaseException) -> bool:
    """True when *exc* is a provider content-moderation rejection.

    Conservative on purpose — a generic 5xx, timeout, or rate limit must
    NOT match, or we'd wrongly skip retries on transient failures. Keys
    off provider signatures in the error body:

    * MiniMax: the word ``sensitive`` (as in ``"... image is sensitive
      ..."``) or its error code ``1026``. Mislabeled as HTTP 500, so status
      alone can't classify it.
    * DeepSeek: ``Content Exists Risk`` (HTTP 400) — the whole request is
      refused when any part of history trips its filter (#660).
    """
    msg = (str(exc) or "").lower()
    return "sensitive" in msg or "(1026)" in msg or "content exists risk" in msg


def _echo_thinking_blocks(anthropic_msgs: list[dict]) -> None:
    """Give every assistant wire message a thinking block (DeepSeek, #660).

    DeepSeek's thinking mode 400s (``content[].thinking ... must be passed
    back``) when a tool-call round of the current turn has none — which is
    every round produced before a mid-turn failover from a provider without
    thinking (ChatGPT). An empty block satisfies the check (live-probed
    2026-10-29); DeepSeek itself emits empty ones. Never apply to real
    Anthropic, which rejects unsigned thinking blocks.
    """
    for msg in anthropic_msgs:
        if msg["role"] != "assistant":
            continue
        content = msg["content"]
        if not isinstance(content, list):
            content = [{"type": "text", "text": content}] if content else []
        if not any(b.get("type") == "thinking" for b in content):
            content = [{"type": "thinking", "thinking": ""}, *content]
        msg["content"] = content


def _reduce_tool_result_to_text(content: Any) -> str:
    """Reduce tool_result content to a plain string.

    The Responses API ``function_call_output`` can't carry an image, so a
    vision tool result (canonical ``[text, image]`` list) is reduced to
    its text parts; anything else is ``str()``-ed. Shared by the Codex and
    xAI Responses providers so the degradation lives in one place. Defined
    above the codex/xai imports below so they can import it at module load.
    """
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return str(content)


async def _retry_async(
    coro_fn,
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
) -> Any:
    """
    Call ``coro_fn()`` up to ``max_retries`` times with exponential backoff.

    Retryable conditions:
    - HTTP status in {429, 500, 502, 503, 504}
    - asyncio.TimeoutError
    - Any exception whose class name contains "timeout" or "connection"
    """
    last_exc: BaseException = RuntimeError("no attempts made")
    for attempt in range(max_retries):
        try:
            return await coro_fn()
        except BaseException as exc:
            last_exc = exc
            # Content-moderation rejection: never retryable (the payload
            # is deterministically refused). Re-raise typed so the session
            # layer can self-heal instead of wedging.
            if _is_sensitive_content_rejection(exc):
                raise SensitiveContentError(str(exc)) from exc
            status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
            exc_name = type(exc).__name__.lower()
            retryable = (
                isinstance(exc, asyncio.TimeoutError)
                or (isinstance(status, int) and status in _RETRYABLE_STATUSES)
                or "timeout" in exc_name
                or "connection" in exc_name
            )
            if not retryable or attempt == max_retries - 1:
                raise
            await asyncio.sleep(base_delay * (2 ** attempt))
    raise last_exc  # unreachable


# ---------------------------------------------------------------------------
# Normalized data types
# ---------------------------------------------------------------------------

@dataclass
class ToolUse:
    """A tool call requested by the model, normalized across providers."""
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class LLMResponse:
    """
    Normalized response from any LLM provider.

    `raw_message` is the provider-specific assistant message dict that
    must be appended back into the message history for multi-turn correctness.
    """
    text: str | None
    tool_uses: list[ToolUse]
    stop_reason: str          # "end_turn" | "tool_use" | "max_tokens"
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    raw_message: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Provider base
# ---------------------------------------------------------------------------

class LLMProvider(ABC):
    """Abstract base for all LLM providers."""
    name: str

    # Issue #272: each provider declares its own model→native max output
    # tokens table here. ``native_max_tokens`` consults the table; the
    # session-level resolver uses this as a fallback when loom.toml
    # doesn't override. Subclasses populate; default is empty.
    NATIVE_OUTPUT_LIMITS: dict[str, int] = {}

    # Model → native context window (input + output tokens). Drives the
    # session's ContextBudget so compaction triggers relative to what the
    # serving model actually holds. Unknown models fall back in the resolver.
    NATIVE_CONTEXT_WINDOWS: dict[str, int] = {}

    def native_context_window(self, model: str) -> int | None:
        """Declared context window for *model* (case-insensitive), or ``None``."""
        if not model:
            return None
        return self.NATIVE_CONTEXT_WINDOWS.get(model.lower())

    def for_model(self, model: str) -> "LLMProvider":
        """Return a view of this provider that serves *model*.

        Providers put ``self.model`` on the wire, so a provider registered at
        build time would otherwise keep serving its build-time model no matter
        which tier asked. The router binds every call through here. A shallow
        copy shares the HTTP clients and auth state but owns its ``model``, so
        the registered instance is never mutated and concurrent calls with
        different models (judge / reflection beside the main turn) can't race.
        Providers keep no per-call state they reassign after ``__init__``.
        """
        if not model or model == self.model:
            return self
        bound = copy.copy(self)
        bound.model = model
        return bound

    def native_max_tokens(self, model: str) -> int | None:
        """Return the provider's declared native output cap for *model*.

        Returns ``None`` when the model is unknown to this provider — the
        session resolver should then fall back to its conservative default.
        Lookup is case-insensitive so loom.toml entries like
        ``"MiniMax-M3.1-Flash"`` and ``"minimax-m3.1-flash"`` both resolve correctly
        against the canonical lower-cased table.
        """
        if not model:
            return None
        return self.NATIVE_OUTPUT_LIMITS.get(model.lower())

    @abstractmethod
    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8096,
    ) -> LLMResponse:
        """Send a chat request and return a normalized response."""
        ...

    @abstractmethod
    def format_tool_result(
        self,
        tool_use_id: str,
        content: str,
        success: bool = True,
    ) -> dict[str, Any]:
        """Build the provider-correct tool-result message to append to history."""
        ...

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8096,
        *,
        abort_signal: Any = None,
    ) -> AsyncIterator[tuple[str, LLMResponse | None]]:
        """
        Stream a chat response.

        Yields ``(chunk, None)`` for each text fragment and
        ``("", LLMResponse)`` once as the final item.

        Parameters
        ----------
        abort_signal:
            An ``asyncio.Event`` from an ``AbortController``. When the event
            is set (abort requested), the HTTP request is cancelled and the
            stream exits cleanly.  Pass ``None`` for no abort support.
        """
        response = await self.chat(messages=messages, tools=tools, max_tokens=max_tokens)
        if response.text:
            yield (response.text, None)
        yield ("", response)

    def format_tools(
        self, tools: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """
        Convert Loom-internal tool definitions to provider wire format.
        Default: OpenAI format.  Anthropic overrides this.
        """
        return [
            {"type": "function", "function": t}
            for t in tools
        ]



# ---------------------------------------------------------------------------
# Anthropic provider
# ---------------------------------------------------------------------------


class AnthropicProvider(LLMProvider):
    """
    Anthropic Claude via the anthropic SDK.

    Also handles MiniMax models via the Anthropic-compatible endpoint:
        AnthropicProvider(
            api_key=minimax_key,
            base_url="https://api.minimax.io/anthropic",
            name="minimax",
            model="MiniMax-M3.1-Flash",
        )

    Messages are converted to/from Anthropic format internally.
    The canonical external format is always OpenAI-style.
    Thinking blocks (type="thinking") are preserved in raw_message["_thinking_blocks"]
    so that multi-turn tool use works correctly with reasoning models.
    """

    name = "anthropic"

    # Issue #272: model→native output cap. Keys are lower-cased for
    # case-insensitive lookup. Includes MiniMax + DeepSeek because both
    # ride the Anthropic-compatible endpoint via this same class.
    #
    # Sources:
    #   - Anthropic: https://docs.anthropic.com/en/docs/about-claude/models
    #     Sonnet 4.6 needs the ``output-128k-2025-02-19`` beta header to
    #     reach 64K; without it the cap is 8K. We assume the harness's
    #     anthropic SDK opt-in is active (it is, per providers.py:228).
    #   - MiniMax: 64K matches the user-validated value previously sitting
    #     in loom.toml ``output_max_tokens_overrides``.
    #   - DeepSeek: 8K is the documented standard cap for deepseek-chat
    #     and deepseek-coder; deepseek-reasoner is the same.
    #   - MiniMax-M3 / M3.1-Flash: 1M context windows, so the
    #     input + max_tokens budget leaves plenty of room. Live-probed at
    #     131072 on 2026-10-16 (M3.1-Flash accepted up to 200000, no 400).
    #     M2.7 is retiring 2026-11-18; Token Plan requests to it have
    #     auto-routed to M3.1-Flash since 2026-10-19.
    #   - DeepSeek V4 family: vendor max output 384K, 1M context. Live-probed
    #     at 131072 on 2026-10-16 (deepseek-flash, deepseek-v4-pro; no 400).
    #     Unlisted models silently fall back to 8192 and abort long-form
    #     turns with stop_reason=max_tokens once a tool has run.
    NATIVE_OUTPUT_LIMITS: dict[str, int] = {
        # Anthropic Claude family
        "claude-opus-4-7": 32768,
        "claude-sonnet-4-6": 65536,
        "claude-haiku-4-5": 8192,
        "claude-haiku-4-5-20251001": 8192,
        # MiniMax via Anthropic-compat endpoint
        "minimax-m2.7": 65536,
        "minimax-m3": 131072,
        "minimax-m3.1-flash": 131072,
        "minimax-m3.1-flash-preview": 131072,   # pre-GA id (until 2026-10-21)
        # DeepSeek via Anthropic-compat endpoint
        "deepseek-flash": 131072,
        "deepseek-v4-flash": 131072,
        "deepseek-v4-pro": 131072,
        "deepseek-v3": 8192,
        "deepseek-chat": 8192,
        "deepseek-reasoner": 8192,
    }

    # Sources (2026-10-16): MiniMax models-intro (M3 / M3.1-Flash 1M);
    # DeepSeek pricing page (deepseek-flash / v4-pro 1M; deepseek-v4-flash
    # is a legacy alias served by V4.1 Flash). M2.7 keeps the 204_800 the
    # session budget was hard-coded to. Claude is left to the fallback.
    NATIVE_CONTEXT_WINDOWS: dict[str, int] = {
        "minimax-m2.7": 204_800,
        "minimax-m3": 1_000_000,
        "minimax-m3.1-flash": 1_000_000,
        "minimax-m3.1-flash-preview": 1_000_000,
        "deepseek-flash": 1_000_000,
        "deepseek-v4-flash": 1_000_000,
        "deepseek-v4-pro": 1_000_000,
    }

    # Models that accept ``output_config.effort`` → vendor default applied
    # when the field is omitted. Only these get the field on the wire; every
    # other model on this class keeps its payload unchanged. MiniMax documents
    # effort for M3.1-Flash only (not M3, not M2.x) as of 2026-10-16.
    EFFORT_MODELS: dict[str, str] = {
        "minimax-m3.1-flash": "max",
        "minimax-m3.1-flash-preview": "max",
    }

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-4-6",
        timeout: float = 60.0,
        max_retries: int = 3,
        base_url: str | None = None,
        name: str | None = None,
    ) -> None:
        import anthropic as _anthropic
        if name is not None:
            self.name = name
        self._api_key = api_key
        self._client = _anthropic.Anthropic(
            api_key=api_key, base_url=base_url, timeout=timeout
        )
        self._async_client = _anthropic.AsyncAnthropic(
            api_key=api_key, base_url=base_url, timeout=timeout
        )
        self.model = model
        self._timeout = timeout
        self._max_retries = max_retries
        # Session-owned: LoomSession pushes its resolved effort here. ``None``
        # omits the field so the vendor default applies.
        self.effort: str | None = None

    def _wire_messages(self, messages: list[dict]) -> tuple[str | None, list[dict]]:
        system_text, anthropic_msgs = _to_anthropic_messages(messages)
        if self.name == "deepseek":
            _echo_thinking_blocks(anthropic_msgs)
        return system_text, anthropic_msgs

    def supports_effort(self, model: str | None = None) -> bool:
        return (model if model is not None else self.model or "").lower() in self.EFFORT_MODELS

    def default_effort(self, model: str | None = None) -> str | None:
        """Vendor default effort for *model*, or ``None`` if unsupported."""
        return self.EFFORT_MODELS.get((model if model is not None else self.model or "").lower())

    def _apply_effort(self, kwargs: dict[str, Any]) -> None:
        if self.effort and self.supports_effort():
            kwargs["output_config"] = {"effort": self.effort}

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 8096,
    ) -> LLMResponse:
        loop = asyncio.get_event_loop()

        async def _call() -> LLMResponse:
            return await asyncio.wait_for(
                loop.run_in_executor(
                    None, self._sync_chat, messages, tools, max_tokens,
                ),
                timeout=self._timeout,
            )

        return await _retry_async(_call, max_retries=self._max_retries)

    def _sync_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        max_tokens: int,
    ) -> LLMResponse:
        system_text, anthropic_msgs = self._wire_messages(messages)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": anthropic_msgs,
        }
        if system_text:
            kwargs["system"] = [
                {"type": "text", "text": system_text,
                 "cache_control": {"type": "ephemeral"}}
            ]
        if tools:
            kwargs["tools"] = [
                {"name": t["name"], "description": t.get("description", ""),
                 "input_schema": t.get("parameters", t.get("input_schema", {}))}
                for t in tools
            ]
        self._apply_effort(kwargs)

        forensics = get_forensics()
        forensics.record(
            provider="anthropic",
            model=self.model,
            canonical_messages=messages,
            wire_messages=anthropic_msgs,
            tools_count=len(tools or []),
        )
        try:
            response = self._client.messages.create(**kwargs)
        except BaseException as _exc:
            # User-initiated cancellation is not a failure — don't pollute
            # the forensics directory with normal abort flow.
            if not isinstance(_exc, asyncio.CancelledError):
                forensics.dump_on_failure(
                    provider="anthropic",
                    model=self.model,
                    canonical_messages=messages,
                    wire_messages=anthropic_msgs,
                    error=_exc,
                )
            raise

        text: str | None = None
        tool_uses: list[ToolUse] = []
        thinking_blocks: list[dict] = []

        for block in response.content:
            if block.type == "thinking":
                thinking_blocks.append({"type": "thinking", "thinking": block.thinking})
            elif hasattr(block, "text"):
                text = block.text
            elif block.type == "tool_use":
                tool_uses.append(ToolUse(
                    id=block.id, name=block.name, args=dict(block.input)
                ))

        stop_reason_map = {
            "end_turn": "end_turn",
            "tool_use": "tool_use",
            "max_tokens": "max_tokens",
        }
        stop_reason = stop_reason_map.get(response.stop_reason, "end_turn")

        raw_message: dict[str, Any] = {"role": "assistant", "content": text or ""}
        if thinking_blocks:
            raw_message["_thinking_blocks"] = thinking_blocks
        if tool_uses:
            raw_message["tool_calls"] = [
                {
                    "id": tu.id,
                    "type": "function",
                    "function": {
                        "name": tu.name,
                        "arguments": json.dumps(tu.args),
                    },
                }
                for tu in tool_uses
            ]

        # Diagnostic: dump the raw usage payload when LOOM_DEBUG_USAGE=1.
        # Cheap one-shot for verifying which cache fields the provider's wire
        # actually returns (e.g. whether DeepSeek's /anthropic compat endpoint
        # passes through prompt_cache_hit_tokens). Off by default.
        if response.usage and os.environ.get("LOOM_DEBUG_USAGE") == "1":
            try:
                payload = response.usage.model_dump()
            except Exception:
                payload = {k: getattr(response.usage, k, None) for k in dir(response.usage) if not k.startswith("_")}
            logger.warning(
                "LOOM_DEBUG_USAGE provider=%s model=%s usage=%s",
                self.name, self.model, json.dumps(payload, default=str),
            )

        cache_read = (
            getattr(response.usage, "cache_read_input_tokens", 0)  # Anthropic
            or getattr(response.usage, "prompt_cache_hit_tokens", 0)  # DeepSeek
            or 0
        )
        cache_creation = (
            getattr(response.usage, "cache_creation_input_tokens", 0)  # Anthropic
            or getattr(response.usage, "prompt_cache_miss_tokens", 0)  # DeepSeek
            or 0
        )
        return LLMResponse(
            text=text,
            tool_uses=tool_uses,
            stop_reason=stop_reason,
            input_tokens=response.usage.input_tokens if response.usage else 0,
            output_tokens=response.usage.output_tokens if response.usage else 0,
            cache_read_input_tokens=cache_read,
            cache_creation_input_tokens=cache_creation,
            raw_message=raw_message,
        )

    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 8096,
        *,
        abort_signal: Any = None,
    ) -> AsyncIterator[tuple[str, LLMResponse | None]]:
        system_text, anthropic_msgs = self._wire_messages(messages)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": anthropic_msgs,
        }
        if system_text:
            kwargs["system"] = system_text
        if tools:
            kwargs["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t.get("parameters", t.get("input_schema", {})),
                }
                for t in tools
            ]
        self._apply_effort(kwargs)

        full_text = ""
        tool_uses: list[ToolUse] = []
        input_tokens = 0
        output_tokens = 0
        stop_reason = "end_turn"

        forensics = get_forensics()
        forensics.record(
            provider="anthropic",
            model=self.model,
            canonical_messages=messages,
            wire_messages=anthropic_msgs,
            tools_count=len(tools or []),
        )

        aborted = False
        _base_delay = 1.0
        _forensics_dumped = False
        _retry_started = time.monotonic()
        for _attempt in range(self._max_retries):
            _yielded_any = False
            try:
                async with self._async_client.messages.stream(**kwargs) as stream:
                    async for text in stream.text_stream:
                        if abort_signal is not None and abort_signal.is_set():
                            aborted = True
                            break
                        _yielded_any = True
                        full_text += text
                        yield (text, None)
                    final = None if aborted else await stream.get_final_message()
                break  # success
            except BaseException as _exc:
                # User-initiated cancellation: graceful abort path,
                # don't dump and don't retry. Just propagate.
                if isinstance(_exc, asyncio.CancelledError):
                    raise
                # Dump forensics on the first failure only — retries on the
                # same payload would just produce identical dumps.
                if not _forensics_dumped:
                    forensics.dump_on_failure(
                        provider="anthropic",
                        model=self.model,
                        canonical_messages=messages,
                        wire_messages=anthropic_msgs,
                        error=_exc,
                    )
                    _forensics_dumped = True
                if _yielded_any:
                    raise  # mid-stream failure — can't retry safely
                # Content-moderation rejection (e.g. MiniMax 1026 image is
                # sensitive, mislabeled as 500): never retryable. Re-raise
                # typed so the session layer self-heals (strip the image)
                # instead of burning retries on a deterministically refused
                # payload. Safe here because it fires before any token is
                # yielded (_yielded_any is False).
                if _is_sensitive_content_rejection(_exc):
                    raise SensitiveContentError(str(_exc)) from _exc
                exc_name = type(_exc).__name__.lower()
                status = getattr(_exc, "status_code", None) or getattr(_exc, "status", None)
                retryable = (
                    isinstance(_exc, asyncio.TimeoutError)
                    or (isinstance(status, int) and status in _RETRYABLE_STATUSES)
                    or "timeout" in exc_name
                    or "connection" in exc_name
                )
                if not retryable or _attempt == self._max_retries - 1:
                    # Annotate the exception with retry context so the
                    # user-visible error is not just an empty "ReadTimeout: ".
                    elapsed = time.monotonic() - _retry_started
                    attempts = _attempt + 1
                    orig = str(_exc) or type(_exc).__name__
                    note = f" (after {attempts} attempt(s) in {elapsed:.1f}s)"
                    try:
                        _exc.args = (orig + note, *_exc.args[1:])
                    except Exception:
                        pass
                    raise
                await asyncio.sleep(_base_delay * (2 ** _attempt))

        thinking_blocks: list[dict] = []
        if final is not None:
            for block in final.content:
                if block.type == "thinking":
                    thinking_blocks.append({"type": "thinking", "thinking": block.thinking})
                elif block.type == "tool_use":
                    tool_uses.append(ToolUse(
                        id=block.id,
                        name=block.name,
                        args=dict(block.input),
                    ))
            stop_reason_map = {
                "end_turn": "end_turn",
                "tool_use": "tool_use",
                "max_tokens": "max_tokens",
            }
            stop_reason = stop_reason_map.get(final.stop_reason, "end_turn")
            if final.usage:
                input_tokens = final.usage.input_tokens
                output_tokens = final.usage.output_tokens

        # Cache token extraction — must mirror _sync_chat. The original PR #229
        # added this only to the sync path, but streaming consumers (CLI /
        # Discord) go through stream_chat — without these the cache hit % is
        # always 0 in the live UIs even when the wire returns cache fields.
        cache_read = 0
        cache_creation = 0
        if final is not None and final.usage:
            cache_read = (
                getattr(final.usage, "cache_read_input_tokens", 0)
                or getattr(final.usage, "prompt_cache_hit_tokens", 0)
                or 0
            )
            cache_creation = (
                getattr(final.usage, "cache_creation_input_tokens", 0)
                or getattr(final.usage, "prompt_cache_miss_tokens", 0)
                or 0
            )

            if os.environ.get("LOOM_DEBUG_USAGE") == "1":
                try:
                    payload = final.usage.model_dump()
                except Exception:
                    payload = {k: getattr(final.usage, k, None) for k in dir(final.usage) if not k.startswith("_")}
                logger.warning(
                    "LOOM_DEBUG_USAGE provider=%s model=%s usage=%s",
                    self.name, self.model, json.dumps(payload, default=str),
                )

        raw_message: dict[str, Any] = {"role": "assistant", "content": full_text or ""}
        if thinking_blocks:
            raw_message["_thinking_blocks"] = thinking_blocks
        if tool_uses:
            raw_message["tool_calls"] = [
                {
                    "id": tu.id,
                    "type": "function",
                    "function": {
                        "name": tu.name,
                        "arguments": json.dumps(tu.args),
                    },
                }
                for tu in tool_uses
            ]

        yield ("", LLMResponse(
            text=full_text or None,
            tool_uses=tool_uses,
            stop_reason=stop_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_input_tokens=cache_read,
            cache_creation_input_tokens=cache_creation,
            raw_message=raw_message,
        ))

    def format_tool_result(
        self, tool_use_id: str, content: str, success: bool = True
    ) -> dict[str, Any]:
        return {
            "role": "tool",
            "tool_call_id": tool_use_id,
            "content": content if success else f"Error: {content}",
        }

    def format_tools(self, tools: list[dict]) -> list[dict]:
        return [
            {
                "name": t["name"],
                "description": t.get("description", ""),
                "input_schema": t.get("parameters", t.get("input_schema", {})),
            }
            for t in tools
        ]


# ---------------------------------------------------------------------------
# Local OpenAI-compatible providers (Ollama, LM Studio)
# ---------------------------------------------------------------------------

class _OpenAICompatibleBase(LLMProvider):
    """
    Shared base for any provider that speaks the OpenAI REST API.

    Subclasses set:
      name            — provider name used in the registry
      ROUTING_PREFIX  — e.g. "ollama/" stripped before the API call
      DEFAULT_BASE_URL
      DEFAULT_MODEL   — bare model name (no prefix)
      DEFAULT_TIMEOUT — local models may need more time
    """

    name: str = ""
    ROUTING_PREFIX: str = ""
    DEFAULT_BASE_URL: str = ""
    DEFAULT_MODEL: str = ""
    DEFAULT_TIMEOUT: float = 120.0
    # OpenAI's GPT-5 era models reject `max_tokens` and require
    # `max_completion_tokens`. OpenRouter / Ollama / LMStudio still accept
    # the classic name, so subclasses override only when needed.
    MAX_TOKENS_PARAM: str = "max_tokens"

    def __init__(
        self,
        base_url: str = "",
        model: str = "",
        api_key: str = "local",
        timeout: float = 0.0,
        max_retries: int = 2,
    ) -> None:
        from openai import AsyncOpenAI
        self._base_url = base_url or self.DEFAULT_BASE_URL
        # Accept bare names ("llama3.2") or prefixed ("ollama/llama3.2") — both work
        self.model = model or (self.ROUTING_PREFIX + self.DEFAULT_MODEL)
        self._timeout = timeout or self.DEFAULT_TIMEOUT
        self._max_retries = max_retries
        self._async_client = AsyncOpenAI(
            api_key=api_key,
            base_url=self._base_url,
            timeout=self._timeout,
            # Explicit (equals the SDK default of 2, so every existing
            # provider's retry behaviour is unchanged); OpenCodeGoProvider
            # overrides with 0 — a 429 must reach the router's quota
            # fallback immediately, not be retried in place for minutes.
            max_retries=self._max_retries,
        )

    def _api_model(self) -> str:
        """Strip routing prefix before sending to the API."""
        return self.model.removeprefix(self.ROUTING_PREFIX)

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 8096,
    ) -> LLMResponse:
        # Collect the full stream into a single response
        text_parts: list[str] = []
        final: LLMResponse | None = None
        async for chunk, resp in self.stream_chat(
            messages=messages, tools=tools, max_tokens=max_tokens
        ):
            if resp is not None:
                final = resp
            elif chunk:
                text_parts.append(chunk)
        return final or LLMResponse(
            text="".join(text_parts) or None,
            tool_uses=[],
            stop_reason="end_turn",
        )

    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 8096,
        *,
        abort_signal: Any = None,
    ) -> AsyncIterator[tuple[str, LLMResponse | None]]:
        kwargs: dict[str, Any] = {
            "model": self._api_model(),
            "messages": _to_openai_messages(messages),
            self.MAX_TOKENS_PARAM: max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = self.format_tools(tools)

        full_content = ""
        full_reasoning = ""
        tc_accum: dict[int, dict] = {}
        finish_reason: str | None = None
        input_tokens = 0
        output_tokens = 0

        try:
            stream = await self._async_client.chat.completions.create(**kwargs)
        except Exception as exc:
            # A model/gateway without vision rejects image_url blocks with a
            # 400/422. Retry once with the images swapped for a text note so
            # the turn degrades instead of failing.
            if (
                getattr(exc, "status_code", None) in (400, 422)
                and "image_url" in repr(kwargs["messages"])
            ):
                kwargs["messages"] = _strip_images_for_text_only(kwargs["messages"])
                stream = await self._async_client.chat.completions.create(**kwargs)
            else:
                raise
        try:
            async for chunk in stream:
                if abort_signal is not None and abort_signal.is_set():
                    break
                # Some providers (DeepSeek) report usage on the final chunk
                # alongside choices instead of in a usage-only chunk.
                if getattr(chunk, "usage", None):
                    input_tokens = chunk.usage.prompt_tokens or input_tokens
                    output_tokens = chunk.usage.completion_tokens or output_tokens
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                # DeepSeek thinking-mode emits reasoning_content separately
                # from content. The API requires it to be echoed back in
                # subsequent turns or it returns 400, so we have to capture
                # and preserve it on raw_message.
                reasoning = getattr(delta, "reasoning_content", None)
                if reasoning:
                    full_reasoning += reasoning
                if delta.content:
                    full_content += delta.content
                    yield (delta.content, None)
                if delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index
                        if idx not in tc_accum:
                            tc_accum[idx] = {"id": "", "name": "", "arguments": ""}
                        if tc_delta.id:
                            tc_accum[idx]["id"] = tc_delta.id
                        if tc_delta.function and tc_delta.function.name:
                            tc_accum[idx]["name"] = tc_delta.function.name
                        if tc_delta.function and tc_delta.function.arguments:
                            tc_accum[idx]["arguments"] += tc_delta.function.arguments
                if choice.finish_reason:
                    finish_reason = choice.finish_reason
        finally:
            await stream.close()

        tool_uses: list[ToolUse] = []
        for idx in sorted(tc_accum):
            tc = tc_accum[idx]
            try:
                args = json.loads(tc["arguments"])
            except (json.JSONDecodeError, ValueError):
                args = {"_raw": tc["arguments"]}
            tool_uses.append(ToolUse(
                id=tc["id"] or str(uuid.uuid4()),
                name=tc["name"],
                args=args,
            ))

        if finish_reason in ("tool_calls", "function_call"):
            stop_reason = "tool_use"
        elif finish_reason == "length":
            stop_reason = "max_tokens"
        else:
            stop_reason = "end_turn"
        if tool_uses and stop_reason != "tool_use":
            stop_reason = "tool_use"

        raw_message: dict[str, Any] = {"role": "assistant", "content": full_content}
        if full_reasoning:
            raw_message["reasoning_content"] = full_reasoning
        if tc_accum:
            raw_message["tool_calls"] = [
                {
                    "id": tc_accum[i]["id"],
                    "type": "function",
                    "function": {
                        "name": tc_accum[i]["name"],
                        "arguments": tc_accum[i]["arguments"],
                    },
                }
                for i in sorted(tc_accum)
            ]

        yield ("", LLMResponse(
            text=full_content or None,
            tool_uses=tool_uses,
            stop_reason=stop_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            raw_message=raw_message,
        ))

    def format_tool_result(
        self, tool_use_id: str, content: str, success: bool = True
    ) -> dict[str, Any]:
        return {
            "role": "tool",
            "tool_call_id": tool_use_id,
            "content": content if success else f"Error: {content}",
        }


class OllamaProvider(_OpenAICompatibleBase):
    """
    Ollama local model server via its OpenAI-compatible endpoint.

    Routing prefix: ``ollama/``
    Default base URL: ``http://localhost:11434/v1``

    Usage::

        /model ollama/llama3.2
        /model ollama/qwen2.5-coder:7b

    Configure in loom.toml::

        [providers.ollama]
        enabled = true
        base_url = "http://localhost:11434/v1"   # optional override
        default_model = "llama3.2"
    """

    name = "ollama"
    ROUTING_PREFIX = "ollama/"
    DEFAULT_BASE_URL = "http://localhost:11434/v1"
    DEFAULT_MODEL = "llama3.2"
    DEFAULT_TIMEOUT = 180.0


class OpenRouterProvider(_OpenAICompatibleBase):
    """
    OpenRouter — OpenAI-compatible aggregator routing many models behind one API.

    Routing prefix: ``openrouter/``
    Default base URL: ``https://openrouter.ai/api/v1``

    Model identifiers carry their own provider/model-name segments
    (e.g. ``deepseek/deepseek-v4-pro``), so the full Loom model name is
    ``openrouter/<vendor>/<model>``. Only the leading ``openrouter/`` prefix
    is stripped before the API call — the rest is forwarded verbatim.

    Usage::

        /model openrouter/deepseek/deepseek-v4-pro
        /model openrouter/anthropic/claude-sonnet-4

    Configure in ``.env``::

        OPENROUTER_API_KEY=sk-or-v1-...
    """

    name = "openrouter"
    ROUTING_PREFIX = "openrouter/"
    DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
    DEFAULT_MODEL = "deepseek/deepseek-v4-pro"
    DEFAULT_TIMEOUT = 180.0


class OpenAIProvider(_OpenAICompatibleBase):
    """
    OpenAI — official OpenAI API via the chat completions endpoint.

    Routing prefixes: ``gpt-*`` and ``openai/``.
    Default base URL: ``https://api.openai.com/v1``

    Usage::

        /model gpt-5.5
        /model openai/gpt-5.5

    Configure in ``.env``::

        OPENAI_API_KEY=sk-...
    """

    name = "openai"
    ROUTING_PREFIX = "openai/"
    DEFAULT_BASE_URL = "https://api.openai.com/v1"
    DEFAULT_MODEL = "gpt-5.5"
    DEFAULT_TIMEOUT = 180.0
    MAX_TOKENS_PARAM = "max_completion_tokens"


class OpenCodeGoProvider(_OpenAICompatibleBase):
    """
    OpenCode Go — the OpenCode Console coding-agent subscription gateway.

    An OpenAI-compatible endpoint fronting many open-weight vendors
    (DeepSeek, GLM, Qwen, Kimi, MiniMax, LongCat, MiMo, …) with a single
    personal API key. All text models (including tool-call models) ride the
    same chat-completions path — the Console translates per vendor — so the
    model id is passed through verbatim and no model list is hard-coded
    here. Loom only strips its own ``opencode-go/`` routing prefix before
    the wire call.

    Routing prefix: ``opencode-go/`` (canonical; short alias ``opencode/``)
    Default base URL: ``https://opencode.ai/inference/go/openai/v1``

    Usage::

        /model opencode-go/glm-5.3
        /model opencode-go/deepseek-v4.1-flash
        /model opencode/glm-5.3          # short alias, same provider

    Configure in ``.env``::

        OPENCODE_API_KEY=...    # OpenCode Console personal API key

    Optionally in ``loom.toml``::

        [providers.opencode_go]
        base_url      = "https://opencode.ai/inference/go/openai/v1"
        default_model = "deepseek-v4.1-flash"   # bare id — no "opencode-go/" prefix here

    Client requirements from the OpenCode Go docs:

    * a coding-agent ``User-Agent`` (never the generic SDK / HTTP-library
      name) — Loom sends ``loom-agent/<version>``;
    * a stable ``x-opencode-session`` header per conversation (used for
      routing and prompt caching) — Loom sends its own session id, falling
      back to a per-provider-instance generated id when none is given.

    Quota note: every Go model draws from one shared allowance (5-hour /
    weekly / monthly), which is also shared with OpenCode itself. The SDK's
    built-in retries are disabled for this provider (``max_retries=0``): a
    429 is a typed quota error the router turns into an immediate failover,
    not something to sleep out in place. 429 is translated into a readable
    message pointing at the usage endpoint; 401 / 403 likewise, without
    ever echoing the API key.
    """

    name = "opencode-go"
    ROUTING_PREFIX = "opencode-go/"
    DEFAULT_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
    DEFAULT_MODEL = "deepseek-v4.1-flash"
    DEFAULT_TIMEOUT = 180.0

    # Canonical Loom name: ``opencode-go/<model-id>`` (provider id + model id).
    # The short ``opencode/<model-id>`` spelling keeps working as an alias.
    _LOOM_PREFIXES = ("opencode-go/", "opencode/")

    def __init__(
        self,
        base_url: str = "",
        model: str = "",
        api_key: str = "",
        timeout: float = 0.0,
        max_retries: int = 0,
        session_id: str | None = None,
        http_client: Any = None,
    ) -> None:
        key = (api_key or "").strip()
        if not key:
            # Never send an empty key or silently fall back to another
            # provider — surface the missing configuration instead.
            raise RuntimeError(
                "OpenCode Go provider needs an OpenCode Console personal API "
                "key. Set OPENCODE_API_KEY in .env (create one in the OpenCode "
                "Console). Refusing to send requests without credentials."
            )
        self._api_key = key  # kept only to redact it from error details
        self._base_url = base_url or self.DEFAULT_BASE_URL
        self.model = model or (self.ROUTING_PREFIX + self.DEFAULT_MODEL)
        self._timeout = timeout or self.DEFAULT_TIMEOUT
        self._max_retries = max_retries
        # Stable per-conversation session header (routing + prompt caching).
        # Callers pass Loom's session id; without one, generate an id that is
        # stable for this provider instance's lifetime.
        self.session_header = session_id or f"loom-{uuid.uuid4().hex[:8]}"
        import loom as _loom_pkg

        from openai import AsyncOpenAI
        self._async_client = AsyncOpenAI(
            api_key=key,
            base_url=self._base_url,
            timeout=self._timeout,
            # Default 0 on purpose: a 429 (Retry-After ≤120s) must NOT be
            # retried in place by the SDK — it is a typed quota error that
            # the router turns into an immediate failover to
            # [cognition]fallback_model. SDK retries would sleep out the
            # Retry-After twice (~240s) before the router ever sees it.
            max_retries=max_retries,
            http_client=http_client,
            default_headers={
                # Docs: a coding-agent User-Agent, never a generic SDK one.
                "User-Agent": f"loom-agent/{getattr(_loom_pkg, '__version__', 'dev')}",
                "x-opencode-session": self.session_header,
            },
        )

    def _api_model(self) -> str:
        """Strip Loom's routing prefix (either spelling) before the wire call."""
        model = self.model
        for prefix in self._LOOM_PREFIXES:
            if model.startswith(prefix):
                return model.removeprefix(prefix)
        return model

    def _translate_status_error(self, exc: BaseException) -> BaseException:
        """Map OpenCode Go HTTP status errors to readable messages.

        Never includes the API key — the key is redacted from any server
        detail before the message is built. Non-status errors (connection
        failures, timeouts) pass through unchanged, matching the behaviour
        of the other OpenAI-compatible providers.
        """
        import openai

        status = getattr(exc, "status_code", None)
        if status is None:
            return exc
        detail = str(exc).replace(self._api_key, "<redacted>")
        if status == 401:
            return RuntimeError(
                f"OpenCode Go rejected the API key (HTTP 401): {detail}. "
                "Check that OPENCODE_API_KEY holds a valid OpenCode Console "
                "personal API key."
            )
        if status == 403:
            return RuntimeError(
                f"OpenCode Go refused this request (HTTP 403): {detail}. "
                "Your OpenCode subscription does not cover this model "
                "(EntitlementError) — choose a model your plan includes or "
                "check the subscription in the OpenCode Console."
            )
        if status == 429:
            # Typed quota failure: the router's quota fallback acts only on
            # ``failure_type=entitlement_or_quota``, so a Go allowance
            # exhaustion can automatically serve [cognition]fallback_model.
            headers = getattr(getattr(exc, "response", None), "headers", None) or {}
            raw_retry_after = headers.get("retry-after")
            retry_after: float | None = None
            if raw_retry_after:
                try:
                    retry_after = float(raw_retry_after)
                except (TypeError, ValueError):
                    retry_after = None
            return ResponsesProviderError(
                provider=self.name,
                model=self._api_model(),
                failure_type=QUOTA_FAILURE_TYPE,
                phase="headers_received",
                detail=(
                    f"OpenCode Go allowance exhausted (HTTP 429): {detail}. "
                    "All Go models share one 5-hour / weekly / monthly "
                    "allowance, and it is shared with OpenCode itself. "
                    "Remaining quota: GET https://opencode.ai/inference/go/v1/usage."
                ),
                retry_after_seconds=retry_after,
            )
        return exc

    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 8096,
        *,
        abort_signal: Any = None,
    ) -> AsyncIterator[tuple[str, LLMResponse | None]]:
        # Same streaming machinery as every OpenAI-compatible provider; only
        # the status-error translation is provider-specific.
        stream = super().stream_chat(
            messages=messages, tools=tools, max_tokens=max_tokens,
            abort_signal=abort_signal,
        )
        try:
            async for item in stream:
                yield item
        except BaseException as exc:
            translated = self._translate_status_error(exc)
            if translated is not exc:
                # ``from None``: the original openai error (potentially an
                # unredacted response body) must not ride along as __cause__.
                raise translated from None
            raise



from .codex_responses_provider import CodexResponsesProvider
from .xai_responses_provider import XAIResponsesProvider


class LMStudioProvider(_OpenAICompatibleBase):
    """
    LM Studio local inference server via its OpenAI-compatible endpoint.

    Routing prefix: ``lmstudio/``
    Default base URL: ``http://localhost:1234/v1``

    Usage::

        /model lmstudio/phi-4
        /model lmstudio/mistral-7b-instruct

    Configure in loom.toml::

        [providers.lmstudio]
        enabled = true
        base_url = "http://localhost:1234/v1"    # optional override
        default_model = "phi-4"
    """

    name = "lmstudio"
    ROUTING_PREFIX = "lmstudio/"
    DEFAULT_BASE_URL = "http://localhost:1234/v1"
    DEFAULT_MODEL = "phi-4"
    DEFAULT_TIMEOUT = 180.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _canonical_blocks_to_anthropic(content: list) -> list[dict]:
    """Convert canonical list content (``[{type:text}, {type:image}, ...]``)
    to Anthropic wire blocks.

    Shared by the ``user`` and ``tool`` branches of
    :func:`_to_anthropic_messages` — a user vision turn and a ``see_image``
    tool result (#510-era vision + agent-initiated viewing) carry the exact
    same canonical image block, so both go through one converter. ``image``
    blocks become Anthropic ``image`` blocks (base64 for file/raw, url for
    url); ``text`` blocks pass through; unknown blocks are kept verbatim.
    """
    anth_blocks: list[dict] = []
    for block in content:
        btype = block.get("type") if isinstance(block, dict) else None
        if btype == "text":
            anth_blocks.append({"type": "text", "text": block.get("text", "")})
        elif btype == "image":
            src = block.get("source", {}) or {}
            if src.get("kind") == "url":
                anth_blocks.append({
                    "type": "image",
                    "source": {"type": "url", "url": src.get("ref")},
                })
                continue
            if src.get("kind") == "raw":
                raw_bytes = src.get("ref")
                vision_input = _vision.VisionInput(
                    source=_vision.VisionSource(kind="raw", ref=raw_bytes),
                    media_type=src.get("media_type", ""),
                    size_bytes=len(raw_bytes) if raw_bytes else 0,
                    digest=src.get("digest", ""),
                )
                anth_blocks.append(_vision.to_anthropic_image_block(vision_input))
                continue
            # file: use the ref path; we re-read at wire time. A file gone
            # since it was seen degrades to a note instead of raising.
            try:
                vision_input = _vision.load_vision_input(src.get("ref"))
                anth_blocks.append(_vision.to_anthropic_image_block(vision_input))
            except _vision.VisionInputError as exc:
                anth_blocks.append({
                    "type": "text", "text": _vision.unavailable_image_note(exc),
                })
        else:
            # Unknown block type — keep verbatim so we don't silently drop
            # provider-specific extensions.
            anth_blocks.append(block)
    return anth_blocks


def _canonical_blocks_to_openai(content: list) -> list[dict]:
    """Convert canonical list content to OpenAI chat-completions blocks.

    ``image`` blocks become ``image_url`` blocks (data URL for file/raw,
    plain URL for url); a file gone since it was seen degrades to the shared
    note rather than raising. Text and unknown blocks pass through.
    """
    out: list[dict] = []
    for block in content:
        btype = block.get("type") if isinstance(block, dict) else None
        if btype != "image":
            out.append(block)
            continue
        src = block.get("source", {}) or {}
        try:
            if src.get("kind") == "url":
                vi = _vision.VisionInput(
                    source=_vision.VisionSource(kind="url", ref=src.get("ref")),
                    media_type=src.get("media_type", ""),
                )
            elif src.get("kind") == "raw":
                raw = src.get("ref")
                vi = _vision.VisionInput(
                    source=_vision.VisionSource(kind="raw", ref=raw),
                    media_type=src.get("media_type", ""),
                    size_bytes=len(raw) if raw else 0,
                    digest=src.get("digest", ""),
                )
            else:
                vi = _vision.load_vision_input(src.get("ref"))
            out.append(_vision.to_openai_image_block(vi))
        except _vision.VisionInputError as exc:
            out.append({"type": "text", "text": _vision.unavailable_image_note(exc)})
    return out


_TOOL_IMAGE_HEADER = {
    "type": "text", "text": "[image(s) returned by the tool call(s) above]",
}


def _to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert canonical messages for OpenAI-compatible ``/chat/completions``.

    Plain-text conversations are returned untouched (same list). Otherwise:

    * ``user`` list content: ``image`` blocks -> ``image_url`` blocks.
    * ``tool`` list content (e.g. ``see_image``): the chat ``tool`` role is
      text-only, so the message keeps its text plus a pointer and the images
      go in ONE ``user`` message placed right after the consecutive run of
      tool messages (inserting earlier would break the assistant tool_calls
      -> tool adjacency the API requires).
    """
    if not any(
        m.get("role") in ("user", "tool") and isinstance(m.get("content"), list)
        for m in messages
    ):
        return messages

    result: list[dict[str, Any]] = []
    pending: list[dict] = []
    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")
        if role != "tool" and pending:
            result.append({"role": "user", "content": [_TOOL_IMAGE_HEADER, *pending]})
            pending = []
        if role == "user" and isinstance(content, list):
            result.append({**msg, "content": _canonical_blocks_to_openai(content)})
        elif role == "tool" and isinstance(content, list):
            blocks = _canonical_blocks_to_openai(content)
            images = [b for b in blocks if b.get("type") == "image_url"]
            text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            if images:
                text = (text + "\n" if text else "") + "[image attached in the next message]"
                pending.extend(images)
            result.append({**msg, "content": text})
        else:
            result.append(msg)
    if pending:
        result.append({"role": "user", "content": [_TOOL_IMAGE_HEADER, *pending]})
    return result


def _strip_images_for_text_only(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace every ``image_url`` block with a text note (no-vision fallback)."""
    note = {"type": "text", "text": "[image omitted: this model does not accept images]"}
    out: list[dict[str, Any]] = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            m = {**m, "content": [
                note if isinstance(b, dict) and b.get("type") == "image_url" else b
                for b in c
            ]}
        out.append(m)
    return out


def _to_anthropic_messages(
    messages: list[dict[str, Any]],
) -> tuple[str | None, list[dict[str, Any]]]:
    """
    Convert OpenAI-style canonical messages to Anthropic wire format.

    Returns ``(system_text, messages)``. Anthropic's API requires the system
    prompt as a top-level ``system`` parameter — not inside the messages
    array. Claude/MiniMax silently accept the wrong shape, but stricter
    Anthropic-compatible endpoints (e.g. DeepSeek) reject it with 400.
    Multiple system messages are concatenated with double newlines.
    """
    result: list[dict[str, Any]] = []
    system_parts: list[str] = []
    i = 0

    while i < len(messages):
        msg = messages[i]
        role = msg["role"]

        if role == "system":
            content = msg.get("content", "")
            if content:
                system_parts.append(content)
            i += 1

        elif role == "user":
            content = msg.get("content")
            if isinstance(content, list):
                # Canonical list content (text + image blocks) → Anthropic
                # wire blocks via the shared converter.
                result.append({
                    "role": "user",
                    "content": _canonical_blocks_to_anthropic(content),
                })
            else:
                result.append({"role": "user", "content": content})
            i += 1

        elif role == "assistant":
            content_blocks: list[dict] = []
            # Preserve thinking blocks so reasoning models maintain their chain across turns
            for tb in msg.get("_thinking_blocks", []):
                content_blocks.append(tb)
            if msg.get("content"):
                content_blocks.append({"type": "text", "text": msg["content"]})
            for tc in msg.get("tool_calls", []):
                content_blocks.append({
                    "type": "tool_use",
                    "id": tc["id"],
                    "name": tc["function"]["name"],
                    "input": json.loads(tc["function"]["arguments"]),
                })
            result.append({
                "role": "assistant",
                "content": content_blocks or msg.get("content", ""),
            })
            i += 1

        elif role == "tool":
            tool_results: list[dict] = []
            while i < len(messages) and messages[i]["role"] == "tool":
                tr = messages[i]
                tr_content = tr["content"]
                # A tool (e.g. see_image) can return canonical list content
                # carrying an image block. Anthropic accepts a list of
                # text/image blocks as tool_result content — convert it the
                # same way as a user vision turn. Plain string content
                # (the common case) passes through untouched.
                if isinstance(tr_content, list):
                    tr_content = _canonical_blocks_to_anthropic(tr_content)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tr["tool_call_id"],
                    "content": tr_content,
                })
                i += 1
            result.append({"role": "user", "content": tool_results})

        else:
            i += 1

    system_text = "\n\n".join(system_parts) if system_parts else None
    return system_text, result
