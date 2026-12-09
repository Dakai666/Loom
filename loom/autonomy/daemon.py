"""
Autonomy Daemon — loads triggers from loom.toml, runs the evaluator
in a background loop, and executes PlannedActions.

This is the bridge between the declarative config and the live runtime.

Usage (from CLI):
    loom autonomy start   # foreground
    loom autonomy status  # show registered triggers
"""

from __future__ import annotations

import asyncio
import hashlib
import json as _json
import logging
from datetime import datetime, UTC
from pathlib import Path

logger = logging.getLogger(__name__)

from typing import Any, Awaitable, Callable

from loom.autonomy.chime import ChimeRequest
from loom.autonomy.evaluator import MissedSpan, TriggerEvaluator
from loom.autonomy.fire_record import COMPLETED, FireLog, FireOutcome, RunResult
from loom.autonomy.permission_fields import parse_permission_fields
from loom.autonomy.permission_names import (
    NameCheck, classify_permission_names, collect_permission_uses, format_report,
)
from loom.autonomy.history import TriggerHistory
from loom.autonomy.maintenance import (
    DEFAULT_CHECK_INTERVAL_SECONDS, ConvergentDreamLoop, MaintenanceLoop,
)
from loom.autonomy.planner import ActionPlanner, PlannedAction, ActionDecision
from loom.autonomy.triggers import CronTrigger, EventTrigger, ConditionTrigger
from loom.autonomy.schedules import DEFAULT_SCHEDULES_PATH, load_schedules
from loom.core.events import ToolEnd, TurnDropped
from loom.core.infra import AbortController, wait_aborted
from loom.notify.confirm import ConfirmFlow
from loom.notify.router import NotificationRouter
from loom.notify.types import Notification, NotificationType


ChimeDelivery = Callable[[ChimeRequest], Awaitable[bool]]
"""Platform-supplied callback that delivers a chime to its target session.
Returns True if the chime was accepted (target found & queued), False if the
caller should fall back per ``target['fallback']``."""


# ---------------------------------------------------------------------------
# Issue #91: tamper detection. Since #444 the agent-writable mutation surface
# is the schedule registry (autonomy/schedules.toml), not the loom.toml
# [autonomy] section — so that's what we fingerprint.
# ---------------------------------------------------------------------------

_CONFIG_HASH_PATH = Path.home() / ".loom" / "schedules.hash"


def _plan_fired_at(plan: PlannedAction) -> datetime | None:
    """When the plan's trigger fired, as stamped by the evaluator (#690 S3b).

    None for a plan built outside the evaluator, which knows no fire time.
    """
    ts = plan.context.get("fired_at")
    return datetime.fromtimestamp(ts, UTC) if ts is not None else None


def _hash_schedule_registry(sched_cfg: dict) -> str:
    """Deterministic SHA-256 of the loaded schedule registry."""
    canonical = _json.dumps(sched_cfg, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


# trust_level / allowed_tools / scope_grants parsing lives in the shared
# ``permission_fields`` helper (issue #525) so schedules and circadian rhythm
# anchors validate their permissions through one code path.


def _registry_path() -> Path:
    """``autonomy/schedules.toml`` in the session workspace (the launch cwd),
    beside rhythm.toml and room.toml (#702 S1 keeps autonomy/ there)."""
    return (Path.cwd() / DEFAULT_SCHEDULES_PATH).resolve()


def _resolve_attachments(
    workspace: Path,
    patterns: list[str],
    since: datetime,
) -> list[Path]:
    """Expand ``attach_outputs`` globs relative to *workspace* and return
    regular files whose mtime is at or after *since*.

    The mtime filter is intentional: it excludes stale files from previous
    runs that happen to sit in the matched paths.  Patterns that escape
    the workspace (absolute paths or ``..``) are ignored so a malformed
    config can't attach arbitrary files from disk.
    """
    if not patterns:
        return []

    cutoff = since.timestamp()
    results: list[Path] = []
    seen: set[Path] = set()

    for pat in patterns:
        if not pat or Path(pat).is_absolute() or ".." in Path(pat).parts:
            logger.debug("[autonomy] attach_outputs: rejected unsafe pattern %r", pat)
            continue
        try:
            matches = list(workspace.glob(pat))
        except (OSError, ValueError) as exc:
            logger.debug("[autonomy] attach_outputs: glob %r failed: %s", pat, exc)
            continue
        if not matches:
            logger.debug("[autonomy] attach_outputs: pattern %r matched nothing", pat)
            continue
        for p in matches:
            try:
                if not p.is_file():
                    logger.debug("[autonomy] attach_outputs: skipped non-file %s", p)
                    continue
                if p.stat().st_mtime < cutoff:
                    logger.debug("[autonomy] attach_outputs: skipped stale %s", p)
                    continue
            except OSError as exc:
                logger.debug("[autonomy] attach_outputs: stat failed for %s: %s", p, exc)
                continue
            resolved = p.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            results.append(p)

    return results


def _check_config_integrity(sched_cfg: dict) -> bool:
    """
    Compare current schedule-registry hash against stored hash.
    Returns True if first load or match; False if mismatch.
    """
    current_hash = _hash_schedule_registry(sched_cfg)
    try:
        if _CONFIG_HASH_PATH.exists():
            stored = _CONFIG_HASH_PATH.read_text().strip()
            if stored != current_hash:
                logger.warning(
                    "[autonomy] SCHEDULE REGISTRY CHANGE DETECTED — hash mismatch. "
                    "Stored=%s, Current=%s. Review autonomy/schedules.toml for tampering.",
                    stored[:12], current_hash[:12],
                )
                # Update hash after warning — the log entry is the audit trail.
                # Without this, every restart repeats the same warning forever.
                _CONFIG_HASH_PATH.write_text(current_hash)
                return False
        # First load or match — record/update
        _CONFIG_HASH_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CONFIG_HASH_PATH.write_text(current_hash)
        return True
    except Exception as exc:
        logger.warning("[autonomy] config integrity check failed: %s", exc)
        return True  # fail-open


def _positive_int_cfg(cfg: dict, key: str, default: int) -> int:
    """Read a positive int from a config section; warn and fall back otherwise.

    Runs on the loop-start path, which ``run()`` doesn't guard — a typo must
    not take down every daemon loop, and a non-positive cap would either crash
    self_review after paid diff-inventory calls or silently disable merges.
    """
    raw = cfg.get(key, default)
    try:
        if isinstance(raw, bool):
            raise ValueError
        value = int(raw)
        if value < 1 or value != raw:
            raise ValueError
    except (TypeError, ValueError):
        logger.warning(
            "[autonomy] %s=%r is not a positive integer — using default %d",
            key, raw, default,
        )
        return default
    return value


_DISTILL_THEME_KEY = "distill_dream.last_theme"


def _positive_float_cfg(
    cfg: dict, key: str, default: float, *, below: float | None = None,
) -> float:
    """Like :func:`_positive_int_cfg` for a float in (0, ``below``)."""
    raw = cfg.get(key, default)
    ok = (not isinstance(raw, bool) and isinstance(raw, (int, float))
          and raw > 0 and (below is None or raw < below))
    if not ok:
        bound = f"(0, {below})" if below is not None else "> 0"
        logger.warning(
            "[autonomy] %s=%r is not a number in %s — using default %s",
            key, raw, bound, default,
        )
        return default
    return float(raw)


class AutonomyDaemon:
    """
    Manages the full autonomy lifecycle:
      - Loads triggers from config
      - Runs TriggerEvaluator in the background
      - Routes PlannedActions → Confirm / Execute
    """

    def __init__(
        self,
        notify_router: NotificationRouter,
        confirm_flow: ConfirmFlow,
        loom_session=None,   # LoomSession for executing prompts
        chime_delivery: ChimeDelivery | None = None,
    ) -> None:
        self._notify = notify_router
        self._failover_notices: set[asyncio.Task] = set()
        self._confirm = confirm_flow
        self._session = loom_session
        self._abort = AbortController()
        self._chime_delivery = chime_delivery
        # Trigger name → deterministic async handler. When a fired trigger has
        # a direct handler it bypasses the LLM ActionPlanner entirely — used by
        # circadian lifecycle (dawn spawn / nightly close), where the action is
        # a fixed bookkeeping step, not a planned agent run (doc/57 §7 PR 1).
        self._direct_handlers: dict[str, Callable[..., Awaitable[RunResult | None]]] = {}
        # Trigger name → what to do when its cron minute passed unevaluated
        # (#690 S5a): circadian anchors write ``missed`` to phase_log.
        self._missed_handlers: dict[str, Callable[[str], None]] = {}
        # Loop name → consecutive unexpected ends, for restart backoff.
        self._loop_failures: dict[str, int] = {}
        # #690 S4: loom.toml path from load_config, and the last
        # permission-name report (one line; "" when every name registers).
        self._config_path: Path | None = None
        self.permission_names_line = ""

        # #690 S5a: the session's memory DB holds trigger_history (restart
        # dedup) and its ledger takes the fire records. Taken from the
        # session so no construction site can forget to pass them; a daemon
        # without a session (``autonomy status``) never runs triggers.
        db = getattr(loom_session, "_db", None)
        emitter = getattr(loom_session, "_ledger_emitter", None)
        if loom_session is not None and db is None:
            logger.warning(
                "[autonomy] session has no memory DB (not started yet?) — "
                "trigger_history is off, so a restart can re-fire a cron "
                "in the same minute",
            )
        self._fire_log = FireLog(emitter)
        # Issue #147 Phase C.2: pull semantic via the facade. ``_memory``
        # may be unset on test doubles or pre-start sessions — fall back
        # gracefully so autonomy continues to plan without context.
        _mem = getattr(loom_session, "_memory", None) if loom_session else None
        self._planner = ActionPlanner(
            semantic_memory=_mem.semantic if _mem is not None else None,
        )
        self._evaluator = TriggerEvaluator(
            on_fire=self._planner.handle,
            history=TriggerHistory(db) if db is not None else None,
            ledger_emitter=emitter,
            on_missed=self._on_cron_missed,
        )
        # Intercept planned actions
        self._planner_handle_orig = self._planner.handle
        self._evaluator._on_fire = self._on_trigger_fire

    def register_direct_handler(
        self,
        name: str,
        handler: Callable[..., Awaitable[RunResult | None]],
        *,
        on_missed: Callable[[str], None] | None = None,
    ) -> None:
        """Route fires of trigger ``name`` to ``handler`` instead of the planner.

        The handler is invoked as ``await handler(trigger, context)`` and may
        return a :class:`RunResult` for the fire record (None reads as
        completed). ``on_missed(reason)`` runs when the trigger's cron minute
        passed unevaluated. Used for deterministic triggers (circadian
        dawn/close/anchors) that must not be subject to the planner's
        EXECUTE/SKIP/NOTIFY decision."""
        self._direct_handlers[name] = handler
        if on_missed is not None:
            self._missed_handlers[name] = on_missed

    def unregister_direct_handler(self, name: str) -> None:
        """Drop the direct handler for trigger ``name`` (no-op if absent).

        Symmetric with :meth:`register_direct_handler`. Used when a trigger is
        torn down for good — e.g. circadian's dawn reload retires a rhythm
        anchor that disappeared from the table — so the handler map doesn't
        accumulate dead entries across renames."""
        self._direct_handlers.pop(name, None)
        self._missed_handlers.pop(name, None)

    async def _on_cron_missed(self, trigger, span: MissedSpan) -> None:
        reason = "evaluator_gap"
        logger.warning(
            "[autonomy] trigger=%s was due %d time(s) from %s to %s but the "
            "evaluator never ran those minutes",
            trigger.name, span.count, span.first.isoformat(), span.last.isoformat(),
        )
        await self._fire_log.record(
            source=trigger.kind.value, name=trigger.name, fired_at=span.first,
            result=RunResult(FireOutcome.MISSED, reason),
            missed_through=span.last, missed_count=span.count,
        )
        on_missed = self._missed_handlers.get(trigger.name)
        if on_missed is not None:
            on_missed(reason)

    async def _on_trigger_fire(self, trigger, context):
        """Run one trigger's reaction in its own task and contain its failure.

        The evaluator awaits this inline, so anything escaping here ends
        ``run_forever`` — every schedule — silently.  A reaction runs in a
        child task (inheriting this context, so correlation scopes carry
        over): if the child is cancelled while this task is not, the cancel
        came from inside the reaction — e.g. an anyio cancel scope leaking
        out of an MCP teardown during nightly close — and is logged, not
        propagated.  A cancel aimed at the evaluator (shutdown) still is.
        """
        fired_at = (
            datetime.fromtimestamp(context["fired_at"], UTC)
            if context.get("fired_at") is not None else datetime.now(UTC)
        )
        started_at = datetime.now(UTC)
        reaction = asyncio.create_task(
            self._react(trigger, context), name=f"trigger:{trigger.name}"
        )
        try:
            result = await reaction
            result = result or COMPLETED
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise  # shutdown: the fire root stays without a record
            logger.error(
                "[autonomy] reaction to trigger=%s was cancelled from inside "
                "(not a shutdown); evaluator continues",
                trigger.name,
            )
            result = RunResult(FireOutcome.CANCELLED)
        except Exception as exc:
            logger.exception(
                "[autonomy] reaction to trigger=%s raised; evaluator continues",
                trigger.name,
            )
            result = RunResult(FireOutcome.FAILED, type(exc).__name__)
        await self._fire_log.record(
            source=trigger.kind.value, name=trigger.name, fired_at=fired_at,
            started_at=started_at, ended_at=datetime.now(UTC), result=result,
        )

    async def _react(self, trigger, context) -> RunResult | None:
        handler = self._direct_handlers.get(trigger.name)
        if handler is not None:
            return await handler(trigger, context)
        plan = await self._planner.handle(trigger, context)
        return await self._execute_plan(plan)

    async def _execute_plan(self, plan: PlannedAction) -> RunResult:
        if plan.decision == ActionDecision.SKIP:
            return RunResult(FireOutcome.SKIPPED, "planner_skip")

        if plan.decision == ActionDecision.EXECUTE:
            # Chime mode: wake an existing session via the platform-supplied
            # delivery callback. Fall back to independent execution only when
            # explicitly requested (target.fallback == "independent").
            if plan.context.get("mode") == "chime":
                accepted = await self._deliver_chime(plan)
                if accepted:
                    return RunResult(FireOutcome.DELIVERED)
                fallback = plan.context.get("target", {}).get("fallback", "skip")
                if fallback != "independent":
                    logger.info(
                        "[autonomy] chime trigger=%s — no target session and "
                        "fallback=%s, skipping",
                        plan.trigger_name, fallback,
                    )
                    return RunResult(FireOutcome.MISSED, "no_target_session")
                logger.info(
                    "[autonomy] chime trigger=%s — falling back to independent",
                    plan.trigger_name,
                )
            return await self._run_agent(plan)

        # NOTIFY or HOLD — send confirmation request
        notif = Notification(
            type=NotificationType.CONFIRM,
            title=f"Loom autonomy: {plan.trigger_name}",
            body=plan.intent,
            trigger_name=plan.trigger_name,
            timeout_seconds=60 if plan.decision == ActionDecision.NOTIFY else 300,
            thread_id=plan.context.get("notify_thread_id", 0),
        )

        result = await self._confirm.ask(notif)

        from loom.notify.types import ConfirmResult
        if result == ConfirmResult.APPROVED:
            return await self._run_agent(plan)
        if result == ConfirmResult.TIMEOUT and plan.decision == ActionDecision.NOTIFY:
            # Guarded timeout → skip (do not downgrade to execute automatically)
            await self._notify.send(Notification(
                type=NotificationType.INFO,
                title=f"Autonomy: {plan.trigger_name} skipped",
                body="No response within timeout — action was skipped.",
                trigger_name=plan.trigger_name,
            ))
        return RunResult(FireOutcome.SKIPPED, f"confirm_{result.value}")

    async def deliver_chime(self, req: ChimeRequest) -> bool:
        """Route an already-built chime to the platform delivery callback.

        Public surface for deterministic direct handlers (circadian phase
        anchors, future event-driven wakes) that bypass the planner. The
        planner's chime path delegates here via ``_deliver_chime`` so all
        chime traffic shares one error-handling + None-callback path.
        """
        if self._chime_delivery is None:
            logger.warning(
                "[autonomy] chime %r dropped — no delivery callback wired "
                "(daemon constructed without chime_delivery)",
                req.schedule_name,
            )
            return False
        try:
            return bool(await self._chime_delivery(req))
        except Exception:
            logger.exception(
                "[autonomy] chime delivery raised for %r", req.schedule_name
            )
            return False

    async def _deliver_chime(self, plan: PlannedAction) -> bool:
        """Route a chime-mode plan to the platform delivery callback.
        Returns True on accept, False if no callback or target missed."""
        target = plan.context.get("target") or {}
        if not target:
            logger.warning(
                "[autonomy] chime trigger=%s has no target — cannot route",
                plan.trigger_name,
            )
            return False
        req = ChimeRequest(
            schedule_name=plan.trigger_name,
            intent=plan.prompt,
            fired_at=_plan_fired_at(plan) or datetime.now(UTC),
            target=dict(target),
            trust_level=plan.context.get("trust_level"),
            allowed_tools=tuple(plan.context.get("allowed_tools", [])),
            scope_grants=tuple(plan.context.get("scope_grants", [])),
            input_trust="local",  # operator schedule, never inferred from its text
        )
        return await self.deliver_chime(req)

    async def _run_agent(self, plan: PlannedAction) -> RunResult:
        if self._session is None:
            return RunResult(FireOutcome.SKIPPED, "no_session")

        logger.info("[autonomy] trigger=%s — starting agent run", plan.trigger_name)

        # The schedule's program boundary: its allowed_tools as a
        # declaration for its own unattended calls (#704 S3), its scope
        # grants as ceilings. Both are withdrawn after the run so triggers
        # don't accumulate cross-schedule permissions.
        from loom.core.harness.scope import ScopeGrant
        _boundary = f"autonomy:{plan.trigger_name}"
        _added_tools: list[str] = list(plan.context.get("allowed_tools", []))
        if _added_tools:
            self._session.perm.declare(_boundary, _added_tools, unattended_only=True)
            from loom.autonomy.permission_fields import report_exec_without_grant
            from loom.core.harness.permissions import ToolCapability
            _reg = getattr(self._session, "registry", None)
            report_exec_without_grant(
                _boundary, _added_tools, plan.context.get("scope_grants", []),
                is_exec=lambda n: bool(_reg is not None and getattr(
                    _reg.get(n), "capabilities", ToolCapability.NONE) & ToolCapability.EXEC))
        _added_grant_count = 0
        for g in plan.context.get("scope_grants", []):
            self._session.perm.grant(ScopeGrant(
                resource=g["resource"],
                action=g["action"],
                selector=g.get("selector", "*"),
                constraints=g.get("constraints", {}),
                source=f"autonomy:{plan.trigger_name}",
            ))
            _added_grant_count += 1

        # Record turn start before stream_turn so attachment resolution
        # can filter by mtime — files written during this turn only.
        turn_start = datetime.now(UTC)
        result = COMPLETED

        # Collect text output from stream_turn with origin="autonomy".
        # BlastRadiusMiddleware will auto-deny any tool call that isn't
        # covered by existing scope grants (no human to prompt).
        try:
            output_chunks: list[str] = []
            drops: list[TurnDropped] = []
            failed_tools: dict[str, int] = {}
            async for event in self._session.stream_turn(
                plan.prompt,
                abort_signal=self._abort.signal,
                origin="autonomy",
                fired_at=_plan_fired_at(plan),
            ):
                # Collect streaming text without importing platform event types
                if hasattr(event, "text") and isinstance(event.text, str):
                    output_chunks.append(event.text)
                # A dropped turn (e.g. #654 repeat_call_limit) must not read
                # as "completed" — nobody is watching an unattended turn.
                # sensitive_image_stripped is a self-heal, not a failure.
                if isinstance(event, TurnDropped) and event.stop_reason != "sensitive_image_stripped":
                    drops.append(event)
                # #728: a skill script that exited 1 ends in a clean turn;
                # the model's reply alone cannot tell the record it failed.
                # An unattended skip has its own notice (#668 S1).
                if isinstance(event, ToolEnd) and not event.success and not event.unattended_skip:
                    failed_tools[event.name] = failed_tools.get(event.name, 0) + 1
                # ActionStateChange / ActionRolledBack events are silently
                # consumed — daemon doesn't need lifecycle visualization.

            thread_id = plan.context.get("notify_thread_id", 0)
            response = "".join(output_chunks).strip()
            if drops:
                summary = "; ".join(
                    f"{d.stop_reason}"
                    + (f" — {d.provider_error_detail[:300]}" if d.provider_error_detail else "")
                    for d in drops
                )
                logger.warning(
                    "[autonomy] trigger=%s — turn dropped (%d chars): %s",
                    plan.trigger_name, len(response), summary,
                )
                result = RunResult(FireOutcome.FAILED, "turn_dropped")
                await self._notify.send(Notification(
                    type=NotificationType.ALERT,
                    title=f"Autonomy turn dropped: {plan.trigger_name}",
                    body=summary[:1000],
                    trigger_name=plan.trigger_name,
                    thread_id=plan.context.get("notify_thread_id", 0),
                ))
            elif failed_tools:
                reason = "tool_failed:" + ",".join(
                    name if n == 1 else f"{name}×{n}" for name, n in failed_tools.items()
                )
                logger.warning(
                    "[autonomy] trigger=%s — partial (%d chars): %s",
                    plan.trigger_name, len(response), reason,
                )
                result = RunResult(FireOutcome.PARTIAL, reason)
            else:
                logger.info("[autonomy] trigger=%s — completed (%d chars)", plan.trigger_name, len(response))

            attachments = _resolve_attachments(
                self._session.workspace,
                plan.context.get("attach_outputs", []),
                turn_start,
            )
            if attachments:
                logger.info(
                    "[autonomy] trigger=%s — attaching %d file(s): %s",
                    plan.trigger_name,
                    len(attachments),
                    [p.name for p in attachments],
                )

            if response or attachments:
                if response:
                    body = response[:1000]
                elif attachments:
                    body = f"📎 {len(attachments)} attachment(s)"
                else:
                    body = ""
                await self._notify.send(Notification(
                    type=NotificationType.REPORT,
                    title=f"Autonomy result: {plan.trigger_name}",
                    body=body,
                    trigger_name=plan.trigger_name,
                    thread_id=thread_id,
                    attachments=attachments,
                ))
        except Exception as exc:
            logger.error("[autonomy] trigger=%s — error: %s", plan.trigger_name, exc, exc_info=True)
            result = RunResult(FireOutcome.FAILED, type(exc).__name__)
            await self._notify.send(Notification(
                type=NotificationType.ALERT,
                title=f"Autonomy error: {plan.trigger_name}",
                body=str(exc),
                trigger_name=plan.trigger_name,
                thread_id=plan.context.get("notify_thread_id", 0),
            ))
        finally:
            # Revoke temporary grants so schedules don't leak permissions.
            if _added_tools:
                self._session.perm.withdraw(_boundary)
            if _added_grant_count:
                _src = f"autonomy:{plan.trigger_name}"
                self._session.perm.revoke_matching(lambda g: g.source == _src)
        return result

    # ------------------------------------------------------------------
    # Config loading
    # ------------------------------------------------------------------

    def load_config(self, config_path: str | Path) -> int:
        """
        Load autonomy triggers. The master switch (``[autonomy] enabled``) is
        read from *config_path* (loom.toml); the schedule registry itself lives
        in the sibling ``autonomy/schedules.toml`` (issue #444 — isolating the
        agent-writable mutation surface from system config).

        Returns the number of triggers registered.
        """
        import tomllib

        path = Path(config_path)
        self._config_path = path
        if not path.exists():
            return 0

        with open(path, "rb") as f:
            config = tomllib.load(f)

        autonomy_cfg = config.get("autonomy", {})
        if not autonomy_cfg.get("enabled", False):
            return 0

        # Hard cut (#444): the schedule registry moved out of loom.toml. Inline
        # [[autonomy.schedules]] / [[autonomy.triggers]] are no longer honoured —
        # warn so a stale loom.toml doesn't look like it's still driving autonomy.
        if autonomy_cfg.get("schedules") or autonomy_cfg.get("triggers"):
            logger.warning(
                "[autonomy] inline [[autonomy.schedules]]/[[autonomy.triggers]] in %s "
                "are ignored since #444 — run `python -m loom.autonomy.migrate_schedules %s` "
                "to move them into autonomy/schedules.toml",
                path, path,
            )

        # loom.toml lives in the agent workspace now (#702 S1), but the
        # registry stays in the session workspace with the rest of
        # autonomy/ (rhythm, room, journal) until the slice that moves them
        # together, so resolve it the way load_rhythm/load_room do.
        sched_path = _registry_path()
        mcp_servers = {
            s["name"].strip()
            for s in config.get("mcp", {}).get("servers", [])
            if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"].strip()
        }
        sched_cfg = load_schedules(sched_path, mcp_servers=mcp_servers)

        # Issue #91: tamper detection on the registry (fail-open — logs only).
        if not _check_config_integrity(sched_cfg):
            logger.warning(
                "[autonomy] Proceeding despite schedule registry change. "
                "Review autonomy/schedules.toml and restart to update the stored hash."
            )

        # Per-entry tolerance: the loader guarantees well-typed tables, but a
        # *semantically* bad entry (invalid cron -> ValueError, missing required
        # key -> KeyError) must not abort the whole load. Mirror the schedule
        # loader's contract — log the bad entry and keep registering siblings.
        count = 0
        for idx, sched in enumerate(sched_cfg.get("schedules", [])):
            name = sched.get("name", f"<schedules[{idx}]>")
            try:
                mode = sched.get("mode", "independent")
                target = dict(sched.get("target", {}))
                if mode == "chime":
                    _t_type = target.get("type")
                    if _t_type != "discord_thread":
                        logger.warning(
                            "[autonomy] schedule %r mode=chime requires "
                            "target.type='discord_thread' (got %r); skipping",
                            name, _t_type,
                        )
                        continue
                    if "id" not in target:
                        logger.warning(
                            "[autonomy] schedule %r mode=chime missing target.id; "
                            "skipping", name,
                        )
                        continue
                    # Normalise id to string for label matching
                    target["id"] = str(target["id"])
                    target.setdefault("fallback", "skip")
                perms = parse_permission_fields(sched, name)
                trigger = CronTrigger(
                    name=sched["name"],
                    intent=sched["intent"],
                    cron=sched.get("cron", "0 9 * * 1-5"),
                    timezone=sched.get("timezone", "UTC"),
                    trust_level=perms["trust_level"] or "guarded",
                    notify=sched.get("notify", True),
                    notify_thread_id=sched.get("notify_thread", 0),
                    allowed_tools=perms["allowed_tools"],
                    scope_grants=perms["scope_grants"],
                    attach_outputs=sched.get("attach_outputs", []),
                    mode=mode,
                    target=target,
                )
            except (KeyError, ValueError) as exc:
                logger.warning(
                    "[autonomy] schedule %r is malformed (%s); skipping", name, exc
                )
                continue
            self._evaluator.register(trigger)
            count += 1

        for idx, evt in enumerate(sched_cfg.get("triggers", [])):
            name = evt.get("name", f"<triggers[{idx}]>")
            try:
                perms = parse_permission_fields(evt, name)
                trigger = EventTrigger(
                    name=evt["name"],
                    intent=evt["intent"],
                    event_name=evt.get("event", evt["name"]),
                    trust_level=perms["trust_level"] or "guarded",
                    notify=evt.get("notify", True),
                    notify_thread_id=evt.get("notify_thread", 0),
                    allowed_tools=perms["allowed_tools"],
                    scope_grants=perms["scope_grants"],
                    attach_outputs=evt.get("attach_outputs", []),
                )
            except (KeyError, ValueError) as exc:
                logger.warning(
                    "[autonomy] event trigger %r is malformed (%s); skipping", name, exc
                )
                continue
            self._evaluator.register(trigger)
            count += 1

        return count

    # Names listed in the chime line; the log line keeps them all.
    _PERMISSION_REPORT_LIMIT = 8

    def check_permission_names(self) -> list[NameCheck]:
        """Compare every granted tool name with the session's registry (#690 S4).

        Reports only: nothing granted is changed. Called at startup once MCP
        has loaded, and again by the circadian dawn reload. Never raises: a
        failure is logged and leaves the previous report in place, so the
        check can't stop the daemon from starting or break the dawn handler.

        The report reads the tables **on disk**; the daemon runs the triggers
        **already loaded**. After a table is edited and before it is reloaded
        (schedules: restart; rhythm: next dawn), the two can differ — the
        report then describes the edited file, not the grants in effect.
        Paths match the loaders that use them: schedules.toml beside
        loom.toml, rhythm.toml / room.toml relative to the working directory,
        as circadian reads them.
        """
        try:
            return self._check_permission_names()
        except Exception:  # noqa: BLE001 — a report must never take the daemon down
            logger.exception("[autonomy] permission name check failed; keeping the last report")
            return []

    def _check_permission_names(self) -> list[NameCheck]:
        import tomllib

        from loom.autonomy.circadian.rhythm import load_rhythm
        from loom.autonomy.circadian.room import load_room

        if self._session is None or self._config_path is None:
            return []
        try:
            with open(self._config_path, "rb") as f:
                mcp_servers = tomllib.load(f).get("mcp", {}).get("servers", [])
        except (OSError, tomllib.TOMLDecodeError):
            mcp_servers = []
        mcp_configured = {
            s["name"].strip()
            for s in mcp_servers
            if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"].strip()
        }
        uses = collect_permission_uses(
            load_schedules(_registry_path(), mcp_servers=mcp_configured),
            load_rhythm(mcp_servers=mcp_configured),
            load_room().furniture,
        )
        session = self._session
        checks = classify_permission_names(
            uses,
            registered={t.name for t in session.registry.list()},
            mcp_configured=mcp_configured,
            # A client whose connection has died stays in _mcp_clients; only
            # live ones count, so its tools read "not connected" (off).
            mcp_connected=(
                {c._cfg.name for c in session._mcp_clients if c.is_connected}
                if getattr(session, "_mcp_loaded", False) else None
            ),
        )
        self.permission_names_line = format_report(checks, self._PERMISSION_REPORT_LIMIT)
        if self.permission_names_line:
            logger.warning("[autonomy] permission names: %s", format_report(checks))
        else:
            logger.info("[autonomy] permission names: all %d registered", len(checks))
        return checks

    # ------------------------------------------------------------------
    # Runtime
    # ------------------------------------------------------------------

    # Restart backoff for a loop that ended without stop(). The first pause is
    # short, so a restarted evaluator is normally back inside the same cron
    # minute; each consecutive failure doubles it up to the cap, so a loop
    # that fails forever logs every few minutes rather than every few seconds.
    # A loop that ran at least the cap before ending starts over at the base.
    _LOOP_RESTART_DELAY_S = 5.0
    _LOOP_RESTART_MAX_DELAY_S = 300.0

    async def start(self, poll_interval: float = 60.0) -> None:
        """Run the evaluator and memory loops (blocking) until stop() is called.

        Supervised: a loop that ends while the daemon has not been stopped —
        it raised, or was cancelled from inside — is logged and restarted
        after its own backoff. Callers (the Discord platform) run this
        fire-and-forget, so a loop that simply ended used to take every
        schedule down with no trace.
        """
        # Quota fallback: tell the operator once per incident — the fallback
        # model is pay-per-use, and an overnight run would otherwise switch
        # silently.
        from loom.core.cognition.router import add_failover_listener
        add_failover_listener(self._on_quota_failover)
        # Issue #281 P3: memory maintenance sweep, dream and consolidation
        # loops run alongside the trigger evaluator on the daemon's abort
        # signal so shutdown is single-source. Each ``_maybe_start_*`` returns
        # None when its config disables it or no session/db is wired.
        loop_factories: dict[str, Callable[[], asyncio.Future | None]] = {
            "evaluator": lambda: asyncio.create_task(
                self._evaluator.run_forever(poll_interval=poll_interval)
            ),
            "memory maintenance": self._maybe_start_maintenance,
            "dream": self._maybe_start_dream_loop,
            "consolidation": self._maybe_start_consolidation_loop,
        }
        clock = asyncio.get_running_loop().time
        abort_task = asyncio.ensure_future(wait_aborted(self._abort.signal))
        running: dict[asyncio.Future, tuple[str, float]] = {}
        # Loop name → when to restart it. Each loop waits out its own
        # backoff, so one loop's long pause never delays another's restart.
        restart_at: dict[str, float] = {}
        for name, start_loop in loop_factories.items():
            task = start_loop()
            if task is not None:
                running[task] = (name, clock())

        try:
            while True:
                timeout = (
                    max(0.0, min(restart_at.values()) - clock()) if restart_at else None
                )
                done, _ = await asyncio.wait(
                    {abort_task, *running},
                    timeout=timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if abort_task in done:
                    return
                for task in done:
                    name, started = running.pop(task)
                    delay = self._next_restart_delay(name, ran_for=clock() - started)
                    self._log_loop_end(name, task, delay)
                    restart_at[name] = clock() + delay
                for name, due in list(restart_at.items()):
                    if due <= clock():
                        del restart_at[name]
                        task = loop_factories[name]()
                        if task is not None:
                            running[task] = (name, clock())
        finally:
            for t in (*running, abort_task):
                t.cancel()
            for t in (*running, abort_task):
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass

    def _next_restart_delay(self, name: str, *, ran_for: float) -> float:
        """Backoff before restarting loop *name*, which ran *ran_for* seconds."""
        if ran_for >= self._LOOP_RESTART_MAX_DELAY_S:
            self._loop_failures[name] = 0
        failures = self._loop_failures.get(name, 0)
        self._loop_failures[name] = failures + 1
        return min(
            self._LOOP_RESTART_DELAY_S * 2 ** failures, self._LOOP_RESTART_MAX_DELAY_S
        )

    def _log_loop_end(self, name: str, task: asyncio.Future, delay: float) -> None:
        if task.cancelled():
            logger.error(
                "[autonomy] %s loop was cancelled without stop(); restarting in %.0fs",
                name, delay,
            )
        elif task.exception() is not None:
            logger.error(
                "[autonomy] %s loop crashed; restarting in %.0fs",
                name, delay, exc_info=task.exception(),
            )
        else:
            logger.error(
                "[autonomy] %s loop returned without stop(); restarting in %.0fs",
                name, delay,
            )

    def _maybe_start_maintenance(self) -> asyncio.Task | None:
        """Read [memory.lifecycle] and launch MaintenanceLoop if enabled.
        Returns None when disabled or when no db is wired."""
        db = getattr(self._session, "_db", None) if self._session else None
        if db is None:
            return None
        try:
            from loom.core.config import load_loom_config  # local import: lazy
            _mem = load_loom_config().get("memory", {})
            cfg = _mem.get("lifecycle", {})
            gov_cfg = _mem.get("governance", {})
        except Exception as exc:
            logger.debug("[autonomy] lifecycle config load failed: %s", exc)
            return None
        if not cfg.get("enabled", True):
            return None
        loop = MaintenanceLoop(
            db=db,
            abort=self._abort,
            fire_log=self._fire_log,
            interval_hours=float(cfg.get("interval_hours", 24.0)),
            threshold=float(
                cfg.get("threshold", gov_cfg.get("semantic_decay_threshold", 0.1))
            ),
            min_gap_minutes=float(cfg.get("min_gap_minutes", 30.0)),
        )
        logger.info(
            "[autonomy] memory maintenance loop started "
            "(interval=%.1fh, throttle=%.1fmin)",
            loop._interval_seconds / 3600.0, loop._min_gap_minutes,
        )
        return asyncio.ensure_future(loop.run_forever())

    def _one_dream_at_a_time(self, fn: Callable[[], Awaitable[Any]]) -> Callable[[], Awaitable[Any]]:
        async def serialised() -> Any:
            # The convergent and distill loops both rewrite memory on the
            # session's one connection. One pass at a time.
            from loom.core.cognition.consolidation import memory_rewrite_lock
            async with memory_rewrite_lock():
                return await fn()
        return serialised

    def _maybe_start_dream_loop(self) -> asyncio.Task | None:
        """Read [memory.distill_dream] and launch the distill-dream loop (#613 E).

        Replaces the 12 h themed dream (#376), which only added memory: each
        pass now folds one topic neighbourhood per seed into a refined fact
        (docs/designs/57). Seeds follow the themed domain rotation; cadence
        is restart-safe (``distill_dream.last_run`` in ``memory_meta``). It
        writes only with ``execute = true``, after a fresh backup. (The free
        dream and the dream agent tools are retired, #639.)
        """
        session = self._session
        db = getattr(session, "_db", None) if session else None
        if session is None or db is None:
            return None
        memory = getattr(session, "_memory", None)
        if memory is None:
            return None
        try:
            from loom.core.config import load_loom_config  # local import: lazy
            mem_cfg = load_loom_config().get("memory", {})
        except Exception as exc:
            logger.debug("[autonomy] distill dream config load failed: %s", exc)
            return None
        from loom.core.cognition.distillation import (
            DEFAULT_MAX_NEIGHBOURHOODS, DISTILL_MIN_SIMILARITY,
        )
        from loom.core.memory.maintenance import distill_execute_enabled

        legacy = mem_cfg.get("dream")
        if legacy is not None:
            logger.warning(
                "[autonomy] [memory.dream] is retired — the themed dream was replaced "
                "by the distill dream; configure [memory.distill_dream] instead",
            )
        if "distill_dream" not in mem_cfg and isinstance(legacy, dict) \
                and legacy.get("enabled") is False:
            # Whoever switched the old dream off didn't opt into its successor.
            logger.warning("[autonomy] distill dream off: honouring [memory.dream] enabled = false")
            return None
        cfg = mem_cfg.get("distill_dream", {}) or {}
        if not cfg.get("enabled", True):
            return None
        execute = distill_execute_enabled({"memory": mem_cfg})
        interval_hours = _positive_float_cfg(cfg, "interval_hours", 12.0)
        max_nb = _positive_int_cfg(cfg, "max_neighbourhoods", DEFAULT_MAX_NEIGHBOURHOODS)
        corpus_limit = _positive_int_cfg(cfg, "corpus_limit", 15000)
        min_sim = _positive_float_cfg(cfg, "min_similarity", DISTILL_MIN_SIMILARITY, below=1.0)
        router = session.router
        model = session.model

        async def _distill_once() -> Any:
            from loom.autonomy.circadian.journal import append_distill_report
            from loom.core.cognition.consolidation import DREAM_LLM_MAX_TOKENS, dream_reply_text
            from loom.core.cognition.distillation import run_distill_dream
            from loom.core.cognition.distillation import mark_themed_domain, peek_themed_domain

            async def _llm_fn(messages: list[dict]) -> str:
                response = await router.chat(
                    model=model, messages=messages,
                    max_tokens=DREAM_LLM_MAX_TOKENS,
                )
                return dream_reply_text(response)

            # Rotation advanced only once the pass succeeded so a failure retries it.
            domain = await peek_themed_domain(db, _DISTILL_THEME_KEY)
            plan, report = await run_distill_dream(
                memory.semantic, _llm_fn, domain=domain,
                max_neighbourhoods=max_nb, corpus_limit=corpus_limit,
                min_similarity=min_sim, execute=execute,
            )
            await mark_themed_domain(db, _DISTILL_THEME_KEY, domain)
            try:
                append_distill_report(report)
            except Exception:
                # The pass may already have written memory: don't raise (the
                # loop would re-run it), and keep the report in the log.
                logger.exception("[distill-dream] journal append failed; report:\n%s", report)
            logger.info(
                "[distill-dream] pass=%s domain=%s mode=%s results=%s outcomes=%s",
                plan.pass_id, domain, plan.mode, plan.counts(), plan.outcome_counts(),
            )
            return plan

        loop = ConvergentDreamLoop(
            dream_fn=self._one_dream_at_a_time(_distill_once),
            db=db,
            abort=self._abort,
            interval_days=interval_hours / 24.0,
            meta_key="distill_dream.last_run",
            check_interval_seconds=min(DEFAULT_CHECK_INTERVAL_SECONDS, interval_hours * 3600.0 / 4),
            label="distill-dream",
            fire_log=self._fire_log,
        )
        logger.info(
            "[autonomy] distill dream loop started (interval=%.1fh, max_neighbourhoods=%d, "
            "min_similarity=%.2f, execute=%s)",
            interval_hours, max_nb, min_sim, execute,
        )
        return asyncio.ensure_future(loop.run_forever())

    def _maybe_start_consolidation_loop(self) -> asyncio.Task | None:
        """Read [memory.consolidation_dream] and launch ConvergentDreamLoop (#495).

        The weekly convergent (consolidation) dream. P4a ships read-only by default (``execute=false``):
        the schedule produces 夢境鞏固 reports without touching the DB so the
        autonomous report quality can be observed before ``execute=true`` (P4b)
        is ever set.
        """
        session = self._session
        db = getattr(session, "_db", None) if session else None
        if session is None or db is None:
            return None
        memory = getattr(session, "_memory", None)
        if memory is None:
            return None
        try:
            from loom.core.config import load_loom_config  # local import: lazy
            cfg = load_loom_config().get("memory", {}).get("consolidation_dream", {})
        except Exception as exc:
            logger.debug("[autonomy] consolidation config load failed: %s", exc)
            return None
        if not cfg.get("enabled", False):  # opt-in: absent section → off
            return None

        execute = bool(cfg.get("execute", False))  # P4a default: read-only
        # list_recent is newest-first, so corpus_limit caps coverage to the N
        # most-recent facts — older ones are never scanned. Set it >= the total
        # semantic entry count for full coverage. LLM cost stays bounded by
        # max_clusters / max_review_clusters regardless; only local embedding
        # work scales with this number (#524 review).
        from loom.core.cognition.consolidation import (
            DEFAULT_MAX_CLUSTERS, DEFAULT_MAX_REVIEW_CLUSTERS,
        )
        corpus_limit = _positive_int_cfg(cfg, "corpus_limit", 2000)
        # LLM cost knobs: each merge cluster costs one diff-inventory call plus
        # its share of self-review / synthesis; overflow defers to the next
        # pass. Previously hard-coded, so the backlog drained at 20/week (#612).
        max_clusters = _positive_int_cfg(cfg, "max_clusters", DEFAULT_MAX_CLUSTERS)
        max_review_clusters = _positive_int_cfg(
            cfg, "max_review_clusters", DEFAULT_MAX_REVIEW_CLUSTERS,
        )
        if max_clusters > max_review_clusters:
            # Clusters past the review cap pay for diff-inventory, then defer
            # and get re-planned (and re-paid) next pass.
            logger.warning(
                "[consolidation] max_clusters=%d > max_review_clusters=%d — "
                "the excess pays for diff-inventory every pass but is never "
                "reviewed; raise max_review_clusters to match",
                max_clusters, max_review_clusters,
            )
        router = session.router
        model = session.model

        async def _consolidate_once() -> Any:
            from loom.core.cognition.consolidation import (
                DREAM_LLM_MAX_TOKENS,
                dream_reply_text,
                run_convergent_pass,
            )
            from loom.autonomy.circadian.journal import append_consolidation_report

            async def _llm_fn(messages: list[dict]) -> str:
                response = await router.chat(
                    model=model, messages=messages,
                    max_tokens=DREAM_LLM_MAX_TOKENS,
                )
                return dream_reply_text(response)

            # #603 step B: never rewrite memory without a fresh snapshot —
            # run_convergent_pass downgrades to read-only (and says so in the
            # report) when the backup fails.
            plan, report, run_execute = await run_convergent_pass(
                memory.semantic, _llm_fn, db=db, execute=execute,
                corpus_limit=corpus_limit, max_clusters=max_clusters,
                max_review_clusters=max_review_clusters,
            )
            append_consolidation_report(report)
            logger.info(
                "[consolidation] pass=%s execute=%s clusters=%s deferred=%d",
                plan.pass_id, run_execute, plan.counts(), plan.deferred_to_next_pass,
            )

            return plan

        loop = ConvergentDreamLoop(
            dream_fn=self._one_dream_at_a_time(_consolidate_once),
            db=db,
            abort=self._abort,
            interval_days=float(cfg.get("interval_days", 7.0)),
            fire_log=self._fire_log,
        )
        logger.info(
            "[autonomy] convergent dream loop started "
            "(interval=%.1fd, corpus_limit=%d, max_clusters=%d, "
            "max_review_clusters=%d, execute=%s)",
            loop._interval_seconds / 86400.0, corpus_limit, max_clusters,
            max_review_clusters, execute,
        )
        return asyncio.ensure_future(loop.run_forever())

    def stop(self) -> None:
        """Signal the daemon to stop — aborts any in-flight stream_turn() and exits the loop."""
        from loom.core.cognition.router import remove_failover_listener
        remove_failover_listener(self._on_quota_failover)
        self._abort.abort()

    def _on_quota_failover(self, event: Any) -> None:
        if event.kind == "failover":
            minutes = max(1, round(event.cooldown_seconds / 60))
            title = "Quota exhausted — switched to fallback model"
            body = (f"{event.primary_model} hit its plan limit; serving {event.fallback_model} "
                    f"(pay-per-use) for ~{minutes} min, then retrying the primary.\n{event.detail}")
        else:
            title = "Primary model restored"
            body = f"{event.primary_model} is serving again; fallback {event.fallback_model} no longer used."
        try:
            task = asyncio.get_running_loop().create_task(self._notify.send(Notification(
                type=NotificationType.ALERT if event.kind == "failover" else NotificationType.INFO,
                title=title, body=body, trigger_name="quota_fallback",
            )))
        except RuntimeError:
            logger.warning("quota fallback notification skipped (no running loop): %s", title)
            return
        self._failover_notices.add(task)
        task.add_done_callback(self._failover_notices.discard)

    @property
    def evaluator(self) -> TriggerEvaluator:
        return self._evaluator

    def registered_triggers(self) -> list[dict]:
        return [
            {
                "name": t.name,
                "kind": t.kind.value,
                "intent": t.intent,
                "trust_level": t.trust_level,
                "enabled": t.enabled,
            }
            for t in self._evaluator.list()
        ]
