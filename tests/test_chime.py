"""
Tests for scheduled chime delivery (issue #369).

Covers:
- ``ChimeRequest`` formatting and the ``<system_chime>`` wrapper
- ``CronTrigger`` mode/target validation
- ``SessionRegistry`` register / lookup / unregister
- ``AutonomyDaemon._execute_plan`` mode="chime" routing + fallback behaviour
- ``daemon.load_config`` parsing of chime schedules (incl. invalid targets)
- ``LoomDiscordBot.deliver_chime`` dedupe + dispatcher draining

The Discord-bot tests use a lightweight stand-in for the heavy
``discord.Client`` to avoid the cost (and IO) of constructing a real
bot. The flow we exercise — enqueue → dispatcher pop → invoke
``_run_chime_turn`` — is independent of Discord network code.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest


# ===========================================================================
# format_chime_content / ChimeRequest
# ===========================================================================


class TestChimeFormatting:
    def test_wrapper_includes_schedule_and_fired_at(self):
        from loom.autonomy.chime import ChimeRequest, format_chime_content

        req = ChimeRequest(
            schedule_name="morning_greeting",
            intent="向 Dakai 道早安",
            fired_at=datetime(2026, 5, 14, 1, 0, tzinfo=timezone.utc),
        )
        out = format_chime_content(req)

        assert out.startswith('<system_chime schedule="morning_greeting"')
        assert 'fired_at="2026-05-14T01:00:00+00:00"' in out
        assert "向 Dakai 道早安" in out
        assert out.endswith("</system_chime>")

    def test_intent_is_stripped(self):
        from loom.autonomy.chime import ChimeRequest, format_chime_content

        req = ChimeRequest(
            schedule_name="x",
            intent="\n\n  hello  \n\n",
            fired_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        assert "hello" in format_chime_content(req)
        # No leading/trailing whitespace bleeding into the body
        assert ">\nhello\n<" in format_chime_content(req)


# ===========================================================================
# CronTrigger — mode + target validation
# ===========================================================================


class TestCronTriggerModes:
    def test_default_mode_is_independent(self):
        from loom.autonomy.triggers import CronTrigger

        t = CronTrigger(name="x", intent="y", cron="0 9 * * *")
        assert t.mode == "independent"
        assert t.target == {}

    def test_chime_mode_keeps_target(self):
        from loom.autonomy.triggers import CronTrigger

        t = CronTrigger(
            name="x",
            intent="y",
            cron="0 9 * * *",
            mode="chime",
            target={"type": "discord_thread", "id": "123"},
        )
        assert t.mode == "chime"
        assert t.target["id"] == "123"

    def test_invalid_mode_raises(self):
        from loom.autonomy.triggers import CronTrigger

        with pytest.raises(ValueError):
            CronTrigger(name="x", intent="y", cron="0 9 * * *", mode="bogus")


# ===========================================================================
# SessionRegistry
# ===========================================================================


class TestSessionRegistry:
    def test_register_lookup_by_label(self):
        from loom.platform.session_registry import SessionRegistry

        reg = SessionRegistry()
        sess_a = object()
        sess_b = object()
        reg.register("a", sess_a, labels={"discord_thread": "111"})  # type: ignore[arg-type]
        reg.register("b", sess_b, labels={"discord_thread": "222"})  # type: ignore[arg-type]

        assert reg.find_by_label("discord_thread", "111") == [sess_a]
        assert reg.find_by_label("discord_thread", "222") == [sess_b]
        assert reg.find_by_label("discord_thread", "999") == []

    def test_unregister_removes_session(self):
        from loom.platform.session_registry import SessionRegistry

        reg = SessionRegistry()
        sess = object()
        reg.register("a", sess, labels={"discord_thread": "111"})  # type: ignore[arg-type]
        reg.unregister("a")
        assert reg.get("a") is None
        assert reg.find_by_label("discord_thread", "111") == []

    def test_re_register_overwrites_labels(self):
        from loom.platform.session_registry import SessionRegistry

        reg = SessionRegistry()
        sess = object()
        reg.register("a", sess, labels={"discord_thread": "111"})  # type: ignore[arg-type]
        reg.register("a", sess, labels={"discord_thread": "222"})  # type: ignore[arg-type]
        assert reg.find_by_label("discord_thread", "111") == []
        assert reg.find_by_label("discord_thread", "222") == [sess]


# ===========================================================================
# AutonomyDaemon._execute_plan — chime routing
# ===========================================================================


def _make_daemon(*, chime_delivery=None, session=None):
    from loom.autonomy.daemon import AutonomyDaemon
    from loom.notify.confirm import ConfirmFlow
    from loom.notify.router import NotificationRouter

    router = NotificationRouter()
    flow = ConfirmFlow(send_fn=lambda n: None)
    return AutonomyDaemon(
        notify_router=router,
        confirm_flow=flow,
        loom_session=session,
        chime_delivery=chime_delivery,
    )


def _chime_plan(*, target=None, fallback=None):
    from loom.autonomy.planner import ActionDecision, PlannedAction
    from loom.core.harness.permissions import TrustLevel

    tgt = dict(target or {"type": "discord_thread", "id": "111"})
    if fallback is not None:
        tgt["fallback"] = fallback
    return PlannedAction(
        trigger_name="morning_greeting",
        intent="say hi",
        prompt="say hi",
        decision=ActionDecision.EXECUTE,
        trust_level=TrustLevel.SAFE,
        context={
            "mode": "chime",
            "target": tgt,
            "trigger_name": "morning_greeting",
            "intent": "say hi",
            "allowed_tools": [],
            "scope_grants": [],
            "attach_outputs": [],
            "notify_thread_id": 0,
            "trust_level": "safe",
        },
    )


class TestChimeExecution:
    @pytest.mark.asyncio
    async def test_chime_routes_to_delivery_callback(self):
        delivered: list = []

        async def deliver(req):
            delivered.append(req)
            return True

        daemon = _make_daemon(chime_delivery=deliver)
        await daemon._execute_plan(_chime_plan())

        assert len(delivered) == 1
        assert delivered[0].schedule_name == "morning_greeting"
        assert delivered[0].target["id"] == "111"

    @pytest.mark.asyncio
    async def test_chime_with_no_callback_skips(self):
        # No delivery callback wired + no session ⇒ nothing happens (no crash).
        daemon = _make_daemon(chime_delivery=None, session=None)
        await daemon._execute_plan(_chime_plan(fallback="skip"))
        # If we reach here without exception, the skip branch worked.

    @pytest.mark.asyncio
    async def test_chime_miss_falls_back_to_independent(self):
        async def deliver(req):
            return False  # target session not found

        ran_independent = asyncio.Event()

        async def fake_stream(prompt, **_):
            ran_independent.set()
            if False:
                yield  # pragma: no cover — generator marker

        session = MagicMock()
        session.stream_turn = fake_stream
        session.perm.declare = MagicMock()
        session.perm.withdraw = MagicMock()
        session.perm.revoke_matching = MagicMock()
        session.workspace = "/tmp"

        daemon = _make_daemon(chime_delivery=deliver, session=session)
        await daemon._execute_plan(_chime_plan(fallback="independent"))

        assert ran_independent.is_set()

    @pytest.mark.asyncio
    async def test_chime_miss_skips_when_fallback_is_skip(self):
        async def deliver(req):
            return False

        called = False

        async def fake_stream(prompt, **_):
            nonlocal called
            called = True
            if False:
                yield

        session = MagicMock()
        session.stream_turn = fake_stream

        daemon = _make_daemon(chime_delivery=deliver, session=session)
        await daemon._execute_plan(_chime_plan(fallback="skip"))

        assert called is False


# ===========================================================================
# daemon.load_config — chime schedule parsing
# ===========================================================================


class TestChimeConfigLoading:

    @pytest.fixture(autouse=True)
    def _registry_in_cwd(self, tmp_path, monkeypatch):
        # #702 S1: the registry sits in the session workspace (cwd), not
        # beside loom.toml, which moved to the agent workspace.
        monkeypatch.chdir(tmp_path)
    def _write(self, tmp_path, schedules_body):
        """loom.toml master switch + autonomy/schedules.toml registry (#444)."""
        cfg = tmp_path / "loom.toml"
        cfg.write_text("[autonomy]\nenabled = true\n", encoding="utf-8")
        (tmp_path / "autonomy").mkdir(exist_ok=True)
        (tmp_path / "autonomy" / "schedules.toml").write_text(
            schedules_body, encoding="utf-8"
        )
        return cfg

    def test_loads_chime_schedule(self, tmp_path):
        cfg = self._write(tmp_path, """
[[schedules]]
name = "morning_greeting"
cron = "0 1 * * *"
intent = "say hi"
trust_level = "safe"
mode = "chime"

  [schedules.target]
  type = "discord_thread"
  id = "12345"
""")

        daemon = _make_daemon()
        n = daemon.load_config(cfg)
        assert n == 1

        triggers = list(daemon._evaluator._triggers.values())
        assert triggers[0].mode == "chime"
        assert triggers[0].target == {
            "type": "discord_thread",
            "id": "12345",
            "fallback": "skip",
        }

    def test_chime_without_target_id_is_skipped(self, tmp_path):
        cfg = self._write(tmp_path, """
[[schedules]]
name = "broken"
cron = "0 1 * * *"
intent = "x"
mode = "chime"

  [schedules.target]
  type = "discord_thread"
""")

        daemon = _make_daemon()
        # Missing id ⇒ schedule is dropped with a warning, not a crash.
        n = daemon.load_config(cfg)
        assert n == 0

    def test_chime_wrong_target_type_is_skipped(self, tmp_path):
        cfg = self._write(tmp_path, """
[[schedules]]
name = "broken"
cron = "0 1 * * *"
intent = "x"
mode = "chime"

  [schedules.target]
  type = "cli"
  id = "whatever"
""")

        daemon = _make_daemon()
        n = daemon.load_config(cfg)
        assert n == 0

    def test_integer_target_id_is_coerced_to_string(self, tmp_path):
        cfg = self._write(tmp_path, """
[[schedules]]
name = "g"
cron = "0 1 * * *"
intent = "x"
mode = "chime"

  [schedules.target]
  type = "discord_thread"
  id = 99999
""")

        daemon = _make_daemon()
        daemon.load_config(cfg)
        trig = next(iter(daemon._evaluator._triggers.values()))
        # Label lookup compares to str(thread_id) so the parsed value must be a str.
        assert trig.target["id"] == "99999"


# ===========================================================================
# LoomDiscordBot.deliver_chime — dedupe + dispatch
#
# We bypass __init__ to avoid constructing a real discord.Client. The chime
# dispatch path only touches: _sessions, _running_turns, _chime_pending,
# _chime_dispatcher, _client.get_channel, and session.stream_turn.
# ===========================================================================


def _make_bot_stub():
    """Build a minimal LoomDiscordBot without going through __init__."""
    from loom.platform.discord.bot import LoomDiscordBot

    bot = LoomDiscordBot.__new__(LoomDiscordBot)
    bot._sessions = {}
    bot._running_turns = {}
    bot._chime_pending = {}
    bot._chime_dispatcher = {}
    bot._client = MagicMock()
    bot._client.get_channel = MagicMock(return_value=None)
    return bot


class TestDeliverChime:
    @pytest.mark.asyncio
    async def test_rejects_non_discord_thread_target(self):
        from loom.autonomy.chime import ChimeRequest

        bot = _make_bot_stub()
        req = ChimeRequest(
            schedule_name="x",
            intent="y",
            fired_at=datetime.now(timezone.utc),
            target={"type": "cli", "id": "1"},
        )
        assert await bot.deliver_chime(req) is False

    @pytest.mark.asyncio
    async def test_rejects_when_session_not_loaded(self):
        from loom.autonomy.chime import ChimeRequest

        bot = _make_bot_stub()
        req = ChimeRequest(
            schedule_name="x",
            intent="y",
            fired_at=datetime.now(timezone.utc),
            target={"type": "discord_thread", "id": "404"},
        )
        assert await bot.deliver_chime(req) is False

    @pytest.mark.asyncio
    async def test_latest_wins_dedupe(self):
        from loom.autonomy.chime import ChimeRequest

        bot = _make_bot_stub()
        # Pretend a session exists for this thread but stop the dispatcher
        # from actually executing by replacing the runner.
        bot._sessions[111] = MagicMock()
        bot._run_chime_turn = AsyncMock(return_value=None)

        async def deliver(intent):
            return await bot.deliver_chime(
                ChimeRequest(
                    schedule_name="morning",
                    intent=intent,
                    fired_at=datetime.now(timezone.utc),
                    target={"type": "discord_thread", "id": "111"},
                )
            )

        # Fire three chimes for the same schedule before the dispatcher
        # has a chance to drain (no yields between them).
        results = await asyncio.gather(deliver("v1"), deliver("v2"), deliver("v3"))
        assert all(results)

        # Wait for dispatcher to drain.
        await asyncio.sleep(0)
        for _ in range(10):
            if not bot._chime_dispatcher and not bot._chime_pending:
                break
            await asyncio.sleep(0)

        # All three enqueues collapsed onto a single dispatch — last intent wins.
        assert bot._run_chime_turn.await_count == 1
        delivered_req = bot._run_chime_turn.await_args.args[1]
        assert delivered_req.intent == "v3"


# ===========================================================================
# Dispatcher edge cases — regressions from PR #373 review
# ===========================================================================


class TestChimeDispatcherEdgeCases:
    @pytest.mark.asyncio
    async def test_chime_survives_user_turn_cancellation(self):
        """A cancelled in-flight user turn must not silently drop a queued chime.

        Repro of PR #373 review finding #2: ``except Exception`` did not
        catch ``asyncio.CancelledError`` (Py3.8+ inherits BaseException),
        so the dispatcher exited after popping the request.
        """
        from loom.autonomy.chime import ChimeRequest

        bot = _make_bot_stub()
        bot._sessions[111] = MagicMock()
        bot._run_chime_turn = AsyncMock(return_value=None)

        # Stand in for an in-flight user turn that we'll cancel before
        # the chime dispatcher gets to await it.
        async def fake_user_turn():
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                raise
        user_task = asyncio.ensure_future(fake_user_turn())
        bot._running_turns[111] = user_task

        # Deliver the chime — dispatcher picks the name, then awaits user_task.
        assert await bot.deliver_chime(
            ChimeRequest(
                schedule_name="morning",
                intent="hello",
                fired_at=datetime.now(timezone.utc),
                target={"type": "discord_thread", "id": "111"},
            )
        )

        # Give the dispatcher a turn to reach the await.
        await asyncio.sleep(0)
        # Now cancel the user turn — this is what `_handle_message`'s
        # cancel-and-replace path does when a new user message arrives.
        user_task.cancel()
        try:
            await user_task
        except asyncio.CancelledError:
            pass

        # Dispatcher should still drain.
        for _ in range(20):
            if bot._run_chime_turn.await_count >= 1:
                break
            await asyncio.sleep(0)

        assert bot._run_chime_turn.await_count == 1, (
            "chime was silently dropped when the user turn was cancelled"
        )
        assert bot._chime_pending.get(111) is None

    @pytest.mark.asyncio
    async def test_latest_wins_through_user_turn_wait(self):
        """A same-name chime arriving while the dispatcher is waiting on
        an in-flight user turn must still collapse onto the original slot.

        Repro of PR #373 review finding #3: the original code popped the
        request before waiting, so a late same-name chime created a fresh
        entry that ran on the next loop iteration — both delivered.
        """
        from loom.autonomy.chime import ChimeRequest

        bot = _make_bot_stub()
        bot._sessions[111] = MagicMock()
        bot._run_chime_turn = AsyncMock(return_value=None)

        # Long in-flight user turn we control.
        user_done = asyncio.Event()

        async def fake_user_turn():
            await user_done.wait()
        user_task = asyncio.ensure_future(fake_user_turn())
        bot._running_turns[111] = user_task

        # First chime ("old") — gets queued, dispatcher reaches the wait.
        assert await bot.deliver_chime(
            ChimeRequest(
                schedule_name="morning",
                intent="old",
                fired_at=datetime.now(timezone.utc),
                target={"type": "discord_thread", "id": "111"},
            )
        )
        await asyncio.sleep(0)  # let dispatcher reach `await existing`

        # Second chime ("new") for the same schedule — must overwrite.
        assert await bot.deliver_chime(
            ChimeRequest(
                schedule_name="morning",
                intent="new",
                fired_at=datetime.now(timezone.utc),
                target={"type": "discord_thread", "id": "111"},
            )
        )

        # Release the user turn so the dispatcher proceeds.
        user_done.set()
        await user_task
        for _ in range(20):
            if bot._run_chime_turn.await_count >= 1 and not bot._chime_pending:
                break
            await asyncio.sleep(0)

        assert bot._run_chime_turn.await_count == 1, (
            "same-name chime arriving during user-turn wait was not deduped"
        )
        delivered_req = bot._run_chime_turn.await_args.args[1]
        assert delivered_req.intent == "new"


# ===========================================================================
# Chime permission scoping (PR #373 review finding #1)
# ===========================================================================


def _make_chime_session_stub(authorized_list, granted_list, revoked_list, revoke_matching_list):
    """A session whose perm is a real PermissionContext, with declarations,
    grants and withdrawals recorded (#704 S3: allowed_tools is a
    declaration for the chime's own unattended calls, not a name grant)."""
    from loom.core.harness.permissions import PermissionContext
    session = MagicMock()
    perm = PermissionContext(session_id="chime-test")
    real_declare, real_withdraw = perm.declare, perm.withdraw
    real_grant, real_revoke_matching = perm.grant, perm.revoke_matching

    def _declare(source, tools, **kw):
        authorized_list.extend(tools)
        real_declare(source, tools, **kw)

    def _withdraw(source):
        revoked_list.extend(sorted(perm.boundaries[source].tools) if source in perm.boundaries else [])
        real_withdraw(source)

    def _grant(g):
        granted_list.append(g)
        real_grant(g)

    def _revoke_matching(pred):
        revoke_matching_list.append(pred)
        return real_revoke_matching(pred)

    perm.declare, perm.withdraw = _declare, _withdraw
    perm.grant, perm.revoke_matching = _grant, _revoke_matching
    session.perm = perm
    return session


def _patch_channel_and_stream(bot, session, stream_impl=None):
    """Wire up the minimum surface _run_chime_turn touches: a channel with
    typing() / send(), and a session.stream_turn that yields nothing by
    default."""

    class _TypingCM:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False

    channel = MagicMock()
    channel.typing = MagicMock(return_value=_TypingCM())
    channel.send = AsyncMock(return_value=MagicMock())
    bot._client.get_channel = MagicMock(return_value=channel)

    if stream_impl is None:
        async def _empty(content, *, origin, **_kw):
            if False:
                yield  # pragma: no cover
        session.stream_turn = _empty
    else:
        session.stream_turn = stream_impl
    return channel


class TestChimePermissions:
    @pytest.mark.asyncio
    async def test_chime_applies_and_revokes_schedule_grants(self):
        """allowed_tools / scope_grants on the schedule must be pre-authorized
        before the chime turn and revoked after — same invariant as
        ``AutonomyDaemon._run_agent`` for independent runs."""
        from loom.autonomy.chime import ChimeRequest

        bot = _make_bot_stub()
        authorized: list[str] = []
        revoked: list[str] = []
        granted: list = []
        revoke_matching_calls: list = []
        session = _make_chime_session_stub(authorized, granted, revoked, revoke_matching_calls)
        bot._sessions[111] = session

        applied_during_turn: dict[str, list[str]] = {}

        async def stream_capture(content, *, origin, **_kw):
            applied_during_turn["authorized"] = list(authorized)
            applied_during_turn["unattended"] = session.perm.declared_by("memorize", attended=False)
            applied_during_turn["attended"] = session.perm.declared_by("memorize", attended=True)
            applied_during_turn["granted_count"] = len(granted)
            applied_during_turn["origin"] = origin
            if False:
                yield  # pragma: no cover — generator marker
        _patch_channel_and_stream(bot, session, stream_impl=stream_capture)

        req = ChimeRequest(
            schedule_name="morning",
            intent="hi",
            fired_at=datetime.now(timezone.utc),
            target={"type": "discord_thread", "id": "111"},
            input_trust="local",  # explicit operator schedule boundary
            allowed_tools=("write_file", "memorize"),
            scope_grants=(
                {"resource": "path", "action": "write", "selector": "news/*"},
            ),
        )
        assert await bot.deliver_chime(req)

        for _ in range(50):
            if not bot._chime_dispatcher and not bot._chime_pending:
                break
            await asyncio.sleep(0)

        # Declared during the turn for the chime's own calls only, withdrawn after.
        assert applied_during_turn["authorized"] == ["write_file", "memorize"]
        assert applied_during_turn["unattended"] == "autonomy:morning"
        assert applied_during_turn["attended"] is None
        assert session.perm.boundaries == {}
        assert applied_during_turn["granted_count"] == 1
        assert applied_during_turn["origin"] == "chime"
        assert sorted(revoked) == ["memorize", "write_file"]
        assert len(revoke_matching_calls) == 1

        # The scope_grants ScopeGrant should carry an autonomy:<schedule> source
        # so revoke_matching's predicate can target it.
        assert granted[0].source == "autonomy:morning"
        assert revoke_matching_calls[0](granted[0]) is True

    @pytest.mark.asyncio
    async def test_grants_revoked_before_replacement_user_turn_starts(self):
        """PR #373 re-review: simulate Discord's cancel-and-replace path.

        While the chime is mid-stream_turn, a new user message arrives, the
        chime task is cancelled, and a replacement user turn would normally
        start on the next event-loop tick. The replacement must NOT see
        chime grants on session.perm — they have to be revoked first.
        """
        from loom.autonomy.chime import ChimeRequest

        bot = _make_bot_stub()
        authorized: list[str] = []
        revoked: list[str] = []
        granted: list = []
        revoke_matching_calls: list = []
        session = _make_chime_session_stub(authorized, granted, revoked, revoke_matching_calls)
        bot._sessions[111] = session

        chime_started = asyncio.Event()

        async def slow_stream(content, *, origin, **_kw):
            chime_started.set()
            # Park forever so we can cancel the chime task in mid-flight.
            await asyncio.sleep(60)
            if False:
                yield  # pragma: no cover
        _patch_channel_and_stream(bot, session, stream_impl=slow_stream)

        req = ChimeRequest(
            schedule_name="morning",
            intent="hi",
            fired_at=datetime.now(timezone.utc),
            target={"type": "discord_thread", "id": "111"},
            input_trust="local",  # explicit operator schedule boundary
            allowed_tools=("write_file",),
            scope_grants=(
                {"resource": "path", "action": "write", "selector": "news/*"},
            ),
        )
        assert await bot.deliver_chime(req)

        # Wait until the chime is mid-stream and grants are live.
        await chime_started.wait()
        assert session.perm.declared_by("write_file", attended=False) == "autonomy:morning"

        # Cancel the chime task (this is what on_message's cancel-and-replace
        # path does). The chime task's own finally must revoke before any
        # replacement user-driven work starts.
        chime_task = bot._running_turns.get(111)
        assert chime_task is not None
        chime_task.cancel()

        # Yield until the task is done — chime task's finally runs as part
        # of cancellation cleanup.
        for _ in range(50):
            if chime_task.done():
                break
            await asyncio.sleep(0)

        # By the time the cancelled chime task is done, the schedule grants
        # are no longer on session.perm — a replacement user turn scheduled
        # next would start with a clean slate.
        assert sorted(revoked) == ["write_file"], (
            f"withdraw must run as part of cancelled chime's cleanup; "
            f"observed revoked={revoked}"
        )
        assert session.perm.boundaries == {}
        assert len(revoke_matching_calls) == 1


def _make_tier_session_stub(default_tier=1, sticky=None):
    """Session mock backed by a real TierManager, wired the way the Discord
    /tier command and request_model_tier tool touch it.

    Stub-only: the session's tier methods are shadowed by instance attributes
    bound to the real TierManager — fine for a MagicMock, not a pattern for
    a real LoomSession."""
    from loom.core.tier_manager import TierManager

    session = _make_chime_session_stub([], [], [], [])
    tm = TierManager(
        base_model_getter=lambda: "base-model",
        tier_models={1: "minimax-m2.7", 2: "deepseek-flash"},
        default_tier=default_tier,
        reminder_after_turns=10,
    )
    if sticky is not None:
        tm.set_sticky(sticky, reason="prior phase", source="circadian")
    session._tier = tm
    session._tier_models = tm.tier_models
    session._active_tier = tm.active_tier
    session._active_model = tm.active_model
    session._set_sticky_tier = (
        lambda t, *, reason, source: tm.set_sticky(t, reason=reason, source=source)
    )
    session._lifecycle_events = asyncio.Queue()
    session._clear_manual_model_override = tm.clear_manual_override
    return session


class TestChimeModelTier:
    """Circadian phase chimes set the LLM tier for the phase: the anchor's
    ``model_tier``, or the default tier when the anchor declares none. The
    tier stays after the chime turn — it belongs to the phase, not the turn —
    until the next phase chime resets it."""

    async def _run(self, session, req):
        bot = _make_bot_stub()
        bot._sessions[111] = session
        seen: dict = {}

        async def stream_capture(content, *, origin, **_kw):
            seen["tier"] = session._active_tier()
            seen["model"] = session._active_model()
            if False:
                yield  # pragma: no cover
        channel = _patch_channel_and_stream(bot, session, stream_impl=stream_capture)
        assert await bot.deliver_chime(req)
        for _ in range(50):
            if not bot._chime_dispatcher and not bot._chime_pending:
                break
            await asyncio.sleep(0)
        return seen, channel

    def _req(self, **kw):
        from loom.autonomy.chime import ChimeRequest
        return ChimeRequest(
            schedule_name="circadian:phase_x",
            intent="hi",
            fired_at=datetime.now(timezone.utc),
            target={"type": "discord_thread", "id": "111"},
            **kw,
        )

    async def test_phase_tier_applies_before_turn_and_persists_after(self):
        session = _make_tier_session_stub()
        seen, channel = await self._run(
            session, self._req(model_tier=2, resets_tier=True),
        )
        assert seen == {"tier": 2, "model": "deepseek-flash"}
        # Phase-scoped: still tier 2 after the chime turn ends.
        assert session._active_tier() == 2
        ev = session._lifecycle_events.get_nowait()
        assert (ev.from_tier, ev.to_tier, ev.source) == (1, 2, "circadian")
        # The switch is visible to DK in the chime marker line.
        marker = channel.send.await_args_list[0].args[0]
        assert "Tier 2" in marker and "deepseek-flash" in marker

    async def test_phase_without_tier_resets_previous_phase_tier(self):
        session = _make_tier_session_stub(sticky=2)
        seen, _ = await self._run(
            session, self._req(model_tier=None, resets_tier=True),
        )
        assert seen["tier"] == 1
        assert session._tier.sticky_tier is None
        ev = session._lifecycle_events.get_nowait()
        assert (ev.from_tier, ev.to_tier) == (2, 1)

    async def test_plain_schedule_chime_leaves_tier_alone(self):
        # schedules.toml chimes don't carry phase semantics — no reset.
        session = _make_tier_session_stub(sticky=2)
        seen, channel = await self._run(session, self._req())
        assert seen["tier"] == 2
        assert session._lifecycle_events.empty()
        assert "Tier" not in channel.send.await_args_list[0].args[0]

    async def test_unconfigured_tier_falls_back_to_default(self):
        session = _make_tier_session_stub(sticky=2)
        seen, _ = await self._run(
            session, self._req(model_tier=3, resets_tier=True),
        )
        assert seen["tier"] == 1
        ev = session._lifecycle_events.get_nowait()
        assert "unconfigured tier 3" in ev.reason

    async def test_explicit_default_tier_is_silent(self):
        # model_tier = default_tier behaves exactly like omitting it.
        session = _make_tier_session_stub()
        seen, channel = await self._run(
            session, self._req(model_tier=1, resets_tier=True),
        )
        assert seen["tier"] == 1
        assert session._lifecycle_events.empty()
        assert "Tier" not in channel.send.await_args_list[0].args[0]

    @pytest.mark.parametrize("sticky", [None, 2])
    async def test_phase_chime_clears_manual_model_override(self, sticky):
        # The tier belongs to the phase: a mid-phase /model selection is
        # cleared by the next phase chime regardless of the previous phase's
        # tier (set_sticky alone only clears it when the tier moves).
        session = _make_tier_session_stub(sticky=sticky)
        session._tier.mark_manual_override()
        assert session._active_model() == "base-model"
        seen, channel = await self._run(
            session, self._req(model_tier=None, resets_tier=True),
        )
        assert seen == {"tier": 1, "model": "minimax-m2.7"}
        assert session._tier.manual_override is False
        assert "minimax-m2.7" in channel.send.await_args_list[0].args[0]

    async def test_plain_schedule_chime_keeps_manual_model_override(self):
        session = _make_tier_session_stub()
        session._tier.mark_manual_override()
        seen, _ = await self._run(session, self._req())
        assert seen["model"] == "base-model"

    async def test_same_tier_is_silent(self):
        session = _make_tier_session_stub()
        _, channel = await self._run(
            session, self._req(model_tier=None, resets_tier=True),
        )
        assert session._lifecycle_events.empty()
        assert "Tier" not in channel.send.await_args_list[0].args[0]
