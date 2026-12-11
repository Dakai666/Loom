"""Vision content on the OpenAI-compatible (chat-completions) path.

Regression: OpenCode Go answered 422 to a Discord message with an image
because ``_OpenAICompatibleBase`` sent Loom's canonical
``{"type": "image", "source": {...}}`` block raw. Rules under test:

* user-turn image blocks become ``image_url`` data-URL blocks;
* a ``tool`` message cannot carry an image: it is reduced to text and the
  image rides in one user message right after the tool-message run;
* a file that vanished degrades to the shared note instead of raising;
* plain-text conversations are sent byte-for-byte unchanged;
* a gateway/model that rejects images (400/422) is retried once as text.

Offline: ``openai.AsyncOpenAI`` is faked; temp files only.
"""

from __future__ import annotations

import base64
import copy
import struct
import zlib
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from loom.core.cognition import vision
from loom.core.cognition.providers import OpenCodeGoProvider, _to_openai_messages


def _png(tmp_path, name="a.png") -> str:
    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    raw = b"\x00\xff\x00\x00"
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def _canonical_image(path: str) -> dict[str, Any]:
    return vision.make_image_block(vision.load_vision_input(path))


def _data_url(path: str) -> str:
    with open(path, "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode()


def test_user_image_block_becomes_image_url(tmp_path):
    p = _png(tmp_path)
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "what is this?"}, _canonical_image(p),
    ]}]
    out = _to_openai_messages(msgs)
    assert out[0]["content"] == [
        {"type": "text", "text": "what is this?"},
        {"type": "image_url", "image_url": {"url": _data_url(p)}},
    ]


def test_tool_result_image_reduced_to_text_plus_following_user_image(tmp_path):
    p = _png(tmp_path)
    msgs = [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "see_image", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "x", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": [
            {"type": "text", "text": "Viewing a.png"}, _canonical_image(p),
        ]},
        {"role": "tool", "tool_call_id": "c2", "content": "plain"},
        {"role": "user", "content": "next"},
    ]
    out = _to_openai_messages(msgs)
    assert [m["role"] for m in out] == ["assistant", "tool", "tool", "user", "user"]
    assert isinstance(out[1]["content"], str) and "Viewing a.png" in out[1]["content"]
    assert out[2]["content"] == "plain"
    img_msg = out[3]
    assert any(b.get("type") == "image_url" and b["image_url"]["url"] == _data_url(p)
               for b in img_msg["content"])
    assert out[4]["content"] == "next"


def test_missing_file_degrades_to_note(tmp_path):
    p = _png(tmp_path)
    block = _canonical_image(p)
    import os
    os.remove(p)
    out = _to_openai_messages([{"role": "user", "content": [block]}])
    assert out[0]["content"][0]["type"] == "text"
    assert "image no longer available" in out[0]["content"][0]["text"]


def test_plain_text_conversation_unchanged():
    msgs = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "yo", "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "t", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c", "content": "ok"},
    ]
    before = copy.deepcopy(msgs)
    assert _to_openai_messages(msgs) == before
    assert msgs == before


# -- wire level ------------------------------------------------------------

class _Stream:
    def __init__(self):
        self._it = iter([SimpleNamespace(
            choices=[SimpleNamespace(
                delta=SimpleNamespace(content="ok", tool_calls=None, reasoning_content=None),
                finish_reason="stop")],
            usage=None)])
    def __aiter__(self): return self
    async def __anext__(self):
        try: return next(self._it)
        except StopIteration: raise StopAsyncIteration
    async def close(self): pass


class _Client:
    reject_images = False
    instances: list = []
    def __init__(self, **kw):
        self.requests: list[dict] = []
        type(self).instances.append(self)
    @property
    def chat(self):
        return SimpleNamespace(completions=SimpleNamespace(create=self._create))
    async def _create(self, **kw):
        self.requests.append(kw)
        if type(self).reject_images and "image_url" in repr(kw["messages"]):
            req = httpx.Request("POST", "https://x/chat/completions")
            raise openai.UnprocessableEntityError(
                "422", response=httpx.Response(422, request=req), body=None)
        return _Stream()


@pytest.fixture
def client(monkeypatch):
    _Client.reject_images = False
    _Client.instances = []
    monkeypatch.setattr(openai, "AsyncOpenAI", _Client)
    return _Client


async def _run(provider, messages):
    return [x async for x in provider.stream_chat(messages)]


async def test_wire_body_carries_image_url(client, tmp_path):
    p = _png(tmp_path)
    prov = OpenCodeGoProvider(api_key="k", model="opencode-go/deepseek-v4.1-flash")
    await _run(prov, [{"role": "user", "content": [
        {"type": "text", "text": "hi"}, _canonical_image(p)]}])
    sent = client.instances[0].requests[0]["messages"]
    assert sent[0]["content"][1]["type"] == "image_url"


async def test_image_rejection_retries_once_as_text(client, tmp_path):
    client.reject_images = True
    p = _png(tmp_path)
    prov = OpenCodeGoProvider(api_key="k", model="opencode-go/glm-5.3")
    out = await _run(prov, [{"role": "user", "content": [
        {"type": "text", "text": "hi"}, _canonical_image(p)]}])
    reqs = client.instances[0].requests
    assert len(reqs) == 2
    assert "image_url" not in repr(reqs[1]["messages"])
    assert "does not accept images" in repr(reqs[1]["messages"])
    assert out[-1][1].text == "ok"


async def test_plain_text_body_unchanged(client):
    prov = OpenCodeGoProvider(api_key="k")
    msgs = [{"role": "user", "content": "hi"}]
    await _run(prov, msgs)
    assert client.instances[0].requests[0]["messages"] == [{"role": "user", "content": "hi"}]
