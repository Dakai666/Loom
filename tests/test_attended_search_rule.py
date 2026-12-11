"""
Contract: plain public search by rule when Loom Agent's operator is present.

A web search the operator's trusted intent stands behind used to go to the
review model (category ``public_search``); a model that reads a vague intent
("try it again") conservatively abstained and DK confirmed every search by
hand. In 自理 mode, with the operator present and a non-empty trusted
intent, an ordinary public search is now allowed by rule, with no review and
no daily-budget spend.

Everything ahead of the allow stays: no query, a secret-looking query and
the hard boundary still refuse; with no trusted intent nothing is approved;
safe mode and unattended origins (chime / autonomy) keep the review path.
"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.usefixtures("absent_home")

from loom.core.harness.mode import PermissionMode
from loom.core.harness.permissions import ToolCapability
from loom.extensibility.mcp_client import make_mcp_effect_scope_resolver

from tests.test_approval_classifier_690_s6 import (  # noqa: F401  (fixtures)
    FakeModel,
    _no_network,
    ledger,
)
from tests.test_permission_mode_704 import _decisions, _env
from tests.test_single_decision_704_s3 import _call, _register, _skipped

QUERY = {"query": "iOS 27.3 beta 最新消息"}
TRY_AGAIN = "我都改好了！其實剛剛某一次 web_search 有 timeout，你可以再試試~"


async def _review_events(ledger) -> list[dict]:
    rows = await ledger.execute_sql(
        "SELECT payload FROM events WHERE event_type='approval_review' ORDER BY rowid")
    return [json.loads(r[0]) for r in rows]


class TestAttendedSearchByRule:
    async def test_attended_self_with_intent_is_rule_allowed(self, tmp_path, ledger):
        env = _env(tmp_path, ledger, intent=TRY_AGAIN, model=FakeModel('{"verdict":"abstain"}'))
        r = await env.run("web_search", QUERY, origin="discord")
        assert r.success and env.confirm.await_count == 0
        assert env.model.requests == []
        last = (await _decisions(ledger))[-1]
        assert (last["decision_source"], last["reason_code"]) == ("rule", "public_search")

    async def test_no_review_event_is_recorded(self, tmp_path, ledger):
        env = _env(tmp_path, ledger, intent=TRY_AGAIN, model=FakeModel('{"verdict":"abstain"}'))
        await env.run("web_search", QUERY, origin="discord")
        assert await _review_events(ledger) == []

    async def test_declared_mcp_public_search_is_rule_allowed(self, tmp_path, ledger):
        env = _env(tmp_path, ledger, intent=TRY_AGAIN, model=FakeModel('{"verdict":"abstain"}'))
        _register(env, "minimax_coding__web_search",
                  resolver=make_mcp_effect_scope_resolver("minimax_coding", "public_search"),
                  caps=ToolCapability.NETWORK | ToolCapability.READ_PROBE)
        r = await _call(env, "minimax_coding__web_search", QUERY, origin="discord",
                        caps=ToolCapability.NETWORK | ToolCapability.READ_PROBE)
        assert r.success and env.confirm.await_count == 0
        assert env.model.requests == [] and await _review_events(ledger) == []


class TestRefusalsStayAhead:
    @pytest.mark.parametrize("query", [
        "my password hunter2 leaked?",
        "api_key sk-proj-abcdefghij",
        "cat /Users/someone/.ssh/id_rsa",
        "a" * 40,
        "",
    ])
    async def test_secret_looking_or_empty_query_is_not_allowed(self, tmp_path, ledger, query):
        env = _env(tmp_path, ledger, intent=TRY_AGAIN, model=FakeModel('{"verdict":"accept"}'))
        r = await env.run("web_search", {"query": query}, origin="discord")
        assert env.confirm.await_count == 1
        assert env.model.requests == [] and await _review_events(ledger) == []
        assert (await _decisions(ledger))[-1]["reason_code"] != "public_search"

    async def test_empty_intent_is_not_allowed(self, tmp_path, ledger):
        env = _env(tmp_path, ledger, intent="  ", model=FakeModel('{"verdict":"accept"}'))
        await env.run("web_search", QUERY, origin="discord")
        assert env.confirm.await_count == 1
        assert env.model.requests == []


class TestOtherPathsUnchanged:
    @pytest.mark.parametrize("origin", ["chime", "autonomy"])
    async def test_unattended_still_goes_to_review(self, tmp_path, ledger, origin):
        env = _env(tmp_path, ledger, intent="整理今天的公開新聞晨報。",
                   model=FakeModel('{"verdict":"abstain"}'))
        r = await env.run("web_search", QUERY, origin=origin)
        assert _skipped(r)
        assert len(env.model.requests) == 1
        assert env.model.packet()["runtime"]["known_effects"]["classification"] == "public_query"
        assert [e["phase"] for e in await _review_events(ledger)] == ["attempt", "result"]

    @pytest.mark.parametrize("mode", [PermissionMode.SAFE])
    async def test_safe_mode_still_goes_to_review(self, tmp_path, ledger, mode):
        env = _env(tmp_path, ledger, mode=mode, intent=TRY_AGAIN,
                   model=FakeModel('{"verdict":"abstain"}'))
        await env.run("web_search", QUERY, origin="discord")
        assert len(env.model.requests) == 1
        assert env.confirm.await_count == 1
