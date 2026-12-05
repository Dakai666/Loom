"""#728: a schedule turn whose tool failed is not recorded as ``completed``.

12-05 morning_briefing: fetch_news.py exited 1 inside run_bash, the model
wrote a short reply, the turn ended cleanly, and the fire record read
``completed``. The daemon only knew the turn had ended.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from loom.autonomy.daemon import AutonomyDaemon
from loom.autonomy.fire_record import FireOutcome, RunResult
from loom.autonomy.planner import ActionDecision, PlannedAction
from loom.core.events import TextChunk, ToolEnd
from loom.core.harness.permissions import TrustLevel
from loom.notify.confirm import ConfirmFlow
from loom.notify.router import BaseNotifier, NotificationRouter


def _end(name: str, success: bool, *, skip: bool = False) -> ToolEnd:
    return ToolEnd(name=name, success=success, output="", duration_ms=1.0,
                   call_id=f"c_{name}", unattended_skip=skip)


def _daemon(tmp_path, events):
    async def stream(prompt, **_):
        for e in events:
            yield e

    session = MagicMock()
    session.stream_turn = stream
    session._memory = None
    session.workspace = tmp_path
    router = NotificationRouter()

    class _Sink(BaseNotifier):
        channel = "sink"

        async def send(self, n):
            pass

    router.register(_Sink())
    daemon = AutonomyDaemon(notify_router=router,
                            confirm_flow=ConfirmFlow(send_fn=lambda n: None),
                            loom_session=session)
    return daemon, None


def _plan() -> PlannedAction:
    return PlannedAction(trigger_name="morning_briefing", intent="news",
                         decision=ActionDecision.EXECUTE,
                         trust_level=TrustLevel.SAFE, context={}, prompt="go")


async def test_failed_tool_makes_the_fire_partial(tmp_path):
    daemon, _ = _daemon(tmp_path, [
        _end("load_skill", True),
        _end("run_bash", False),
        _end("unload_skill", True),
        TextChunk(text="晨報抓取失敗。"),
    ])
    result = await daemon._run_agent(_plan())
    assert result.outcome == FireOutcome.PARTIAL
    assert result.reason == "tool_failed:run_bash"


async def test_reason_counts_each_failed_tool(tmp_path):
    daemon, _ = _daemon(tmp_path, [
        _end("run_bash", False), _end("run_bash", False), _end("web_search", False),
    ])
    result = await daemon._run_agent(_plan())
    assert result.reason == "tool_failed:run_bash×2,web_search"


async def test_clean_turn_stays_completed(tmp_path):
    daemon, _ = _daemon(tmp_path, [
        _end("run_bash", True), TextChunk(text="ok"),
    ])
    result = await daemon._run_agent(_plan())
    assert result == RunResult(FireOutcome.COMPLETED)


async def test_unattended_skip_is_not_a_tool_failure(tmp_path):
    # A skip already reaches Discord through its own notice (#668 S1).
    daemon, _ = _daemon(tmp_path, [_end("write_file", False, skip=True)])
    result = await daemon._run_agent(_plan())
    assert result.outcome == FireOutcome.COMPLETED
