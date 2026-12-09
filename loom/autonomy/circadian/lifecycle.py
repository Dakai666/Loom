"""
Circadian lifecycle — the idempotent daily-session entry point and its wiring.

Everything that needs "make sure today's daily session exists" funnels through
``ensure_today_session`` (doc/57 §5.1): dawn cron, bot ``on_ready`` catch-up,
and (later) the state-drift watchdog. Calling it once or a thousand times has
the same effect — a per-process async lock plus a cross-process ``state_lock``
arbitrate so only one caller spawns.

This module is platform-agnostic. The Discord-specific work (creating a thread,
verifying it's alive, closing + stopping the session) lives behind the
``CircadianPlatform`` protocol, which the bot implements. Triggers, delivery,
and scheduling are all reused from the existing autonomy stack — circadian adds
no new runtime (doc/57 §1.1, §6).
"""

from __future__ import annotations

import asyncio
import functools
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loom.core.agent_workspace import workspace_path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from loom.autonomy.chime import ChimeRequest
from loom.autonomy.circadian.proposal import (
    APPLIED_SUBDIR,
    CONFLICTS_SUBDIR,
    PROPOSALS_DIR,
    WeaveProposal,
    load_proposals_for_date,
)
from loom.autonomy.circadian.rhythm import Anchor, load_programs, load_rhythm
from loom.autonomy.circadian.state import CircadianState, _today_str, state_lock
from loom.autonomy.circadian.weave import describe_duplicates, load_weave
from loom.autonomy.fire_record import COMPLETED, FireOutcome, RunResult
from loom.autonomy.triggers import CronTrigger

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CircadianConfig:
    """Parsed ``[autonomy.circadian]`` block. Behaviour only — the channel id
    comes from the ``DISCORD_CHANNEL_ID`` env var the bot already reads, not
    from here (doc/57 §2, .env-vs-toml convention)."""

    enabled: bool = False
    timezone: str = "Asia/Taipei"
    start: str = "08:00"
    sleep: str = "00:00"
    session_prefix: str = "daily-life"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "CircadianConfig":
        raw = raw or {}
        return cls(
            enabled=bool(raw.get("enabled", False)),
            timezone=str(raw.get("timezone", "Asia/Taipei")),
            start=str(raw.get("start", "08:00")),
            sleep=str(raw.get("sleep", "00:00")),
            session_prefix=str(raw.get("session_prefix", "daily-life")),
        )

    def thread_name(self, tz_date: str) -> str:
        return f"{self.session_prefix}-{tz_date}"


# ---------------------------------------------------------------------------
# Platform adapter
# ---------------------------------------------------------------------------

class CircadianPlatform(Protocol):
    """The platform-side hooks circadian needs. The Discord bot supplies these;
    the CLI can supply no-ops. Keeps the autonomy package free of any Discord
    import (Platform → Cognition → Harness one-way rule, doc/57 §3.3)."""

    def resolve_channel_id(self) -> int | None:
        """Channel the daily thread is opened in (from ``DISCORD_CHANNEL_ID`` /
        the bot's allowed channels). ``None`` ⇒ cannot spawn."""
        ...

    async def spawn_daily_thread(self, *, name: str, channel_id: int) -> tuple[int, str]:
        """Create the daily thread and start its session. Returns
        ``(thread_id, session_id)``. Raises on failure (caller logs + skips)."""
        ...

    async def verify_thread_alive(self, thread_id: int) -> bool:
        """True if the thread still exists on the platform (not deleted)."""
        ...

    async def ensure_session_loaded(self, thread_id: int) -> None:
        """Idempotently resume the in-memory session for an existing thread so
        chimes / user messages have somewhere to land (bot-restart case)."""
        ...

    async def close_daily_session(self, thread_id: int) -> None:
        """Close the thread's session, triggering ``session.stop()`` →
        memory finalization / compression. Must be safe to call once."""
        ...


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def _parse_hhmm(hhmm: str) -> int:
    h, m = (int(x) for x in hhmm.split(":"))
    return h * 60 + m


def is_in_active_hours(now_local: datetime, config: CircadianConfig) -> bool:
    """Whether ``now_local`` falls inside [start, sleep). ``sleep="00:00"`` means
    end-of-day (24:00); a sleep earlier than start wraps past midnight."""
    start = _parse_hhmm(config.start)
    sleep = _parse_hhmm(config.sleep) or 24 * 60  # 00:00 ⇒ 1440 (end of day)
    now_min = now_local.hour * 60 + now_local.minute
    if start < sleep:
        return start <= now_min < sleep
    return now_min >= start or now_min < sleep  # wraps midnight


def local_hhmm_to_utc_cron(hhmm: str, tz: str) -> str:
    """Convert a local ``HH:MM`` to a UTC 5-field cron the evaluator can match.

    The evaluator fires crons against ``datetime.now(UTC)`` (``CronTrigger``'s
    ``timezone`` field is not applied at match time), so we resolve the local
    wall-clock time to UTC here. Computed once at registration; timezones with
    DST could drift by an hour across a transition — acceptable for V1 since
    the default zone (Asia/Taipei) has no DST. The date-string comparison in
    ``CircadianState`` remains the source of truth for day boundaries (§5)."""
    minutes = _parse_hhmm(hhmm)
    local = datetime.now(ZoneInfo(tz)).replace(
        hour=minutes // 60, minute=minutes % 60, second=0, microsecond=0
    )
    utc = local.astimezone(timezone.utc)
    return f"{utc.minute} {utc.hour} * * *"


# ---------------------------------------------------------------------------
# In-process serialization
# ---------------------------------------------------------------------------

_inproc_lock: asyncio.Lock | None = None
_inproc_lock_loop: Any = None


def _get_inproc_lock() -> asyncio.Lock:
    """An ``asyncio.Lock`` bound to the running loop. Rebuilt if the loop
    changed (each pytest test gets a fresh loop) so we never acquire a lock
    bound to a closed loop. Pairs with the cross-process ``state_lock``: this
    one stops two coroutines in *this* process from both holding the blocking
    fcntl lock across an ``await`` (which would deadlock the single thread)."""
    global _inproc_lock, _inproc_lock_loop
    loop = asyncio.get_running_loop()
    if _inproc_lock is None or _inproc_lock_loop is not loop:
        _inproc_lock = asyncio.Lock()
        _inproc_lock_loop = loop
    return _inproc_lock


async def _emit(evaluator: Any, name: str, payload: dict[str, Any]) -> None:
    """Fire a circadian lifecycle event, swallowing subscriber failures.

    Always called *after* releasing the state lock so a subscriber's agent run
    can't stall the lifecycle (doc/57 §13.1)."""
    if evaluator is None:
        return
    try:
        await evaluator.emit(name, dict(payload))
    except Exception:  # noqa: BLE001 — a bad subscriber must not break the day
        logger.exception("[circadian] emit %s failed", name)


# ---------------------------------------------------------------------------
# Core lifecycle
# ---------------------------------------------------------------------------

async def ensure_today_session(
    now: datetime,
    platform: CircadianPlatform,
    config: CircadianConfig,
    *,
    evaluator: Any = None,
) -> CircadianState | None:
    """Guarantee today's daily session exists; return its state (or ``None`` if
    spawning was impossible / handled by another holder). Idempotent.

    Decision (doc/57 §5.1): if today's state is present and its thread is alive,
    resume the session and return. If it's yesterday's leftover, recover it
    first. Otherwise spawn a fresh thread + session and record state."""
    tz = config.timezone
    pending_emits: list[tuple[str, dict[str, Any]]] = []
    spawned: CircadianState | None = None

    async with _get_inproc_lock():
        with state_lock(blocking=False) as acquired:
            if not acquired:
                # Another process is mid-spawn; let it win (idempotent outcome).
                logger.info("[circadian] ensure: state lock held elsewhere — deferring")
                return CircadianState.load()

            state = CircadianState.load()
            if state is not None and state.is_for_today(tz):
                if await platform.verify_thread_alive(state.thread_id):
                    await platform.ensure_session_loaded(state.thread_id)
                    return state
                logger.warning(
                    "[circadian] today's thread %s no longer exists — rebuilding",
                    state.thread_id,
                )
                # Best-effort finalize the orphaned session before replacing it.
                # Without this the old thread's session stays loaded + registered
                # until shutdown, so a stale discord_thread chime target would
                # still pass deliver_chime() and the session would miss its
                # session.stop() memory finalization (PR #476 review P1).
                try:
                    await platform.close_daily_session(state.thread_id)
                except Exception:  # noqa: BLE001 — never block the rebuild
                    logger.exception(
                        "[circadian] closing orphaned session for thread %s failed",
                        state.thread_id,
                    )
            elif state is not None and not state.is_for_today(tz):
                closed = await _close_and_archive(state, platform, config)
                if closed is not None:
                    pending_emits.append(closed)

            channel_id = platform.resolve_channel_id()
            if channel_id is None:
                logger.warning(
                    "[circadian] no channel configured (DISCORD_CHANNEL_ID); "
                    "cannot spawn daily session"
                )
                return None

            name = config.thread_name(_today_str(tz))
            try:
                thread_id, session_id = await platform.spawn_daily_thread(
                    name=name, channel_id=channel_id
                )
            except Exception:  # noqa: BLE001 — spawn IO failed; leave no state
                logger.exception("[circadian] spawn_daily_thread failed for %s", name)
                return None

            spawned = CircadianState.new_for_today(
                thread_id=thread_id,
                session_id=session_id,
                channel_id=channel_id,
                now=now,
                tz=tz,
            )
            spawned.append_phase("dawn", "spawned")
            spawned.save_atomic()
            pending_emits.append(
                ("circadian:day_started", {
                    "date": spawned.date,
                    "thread_id": spawned.thread_id,
                    "session_id": spawned.session_id,
                })
            )

    for evt_name, payload in pending_emits:
        await _emit(evaluator, evt_name, payload)
    return spawned


async def close_today(
    platform: CircadianPlatform,
    config: CircadianConfig,
    *,
    evaluator: Any = None,
) -> None:
    """Nightly close: stop today's session (→ memory finalization), stamp
    ``closed_at``, and archive the state. No-op when there's no live state.

    The heavy ``session.stop()`` runs *outside* the state lock so a long
    compaction can't block a racing reader; only the small archive write is
    serialized."""
    state = CircadianState.load()
    if state is None:
        logger.info("[circadian] nightly close: no live state to close")
        return
    if state.closed_at is not None:
        logger.info("[circadian] nightly close: %s already closed", state.date)
        return

    await platform.close_daily_session(state.thread_id)
    closed_at = datetime.now(ZoneInfo(config.timezone)).isoformat()

    async with _get_inproc_lock():
        with state_lock() as acquired:
            if not acquired:  # pragma: no cover — blocking lock yields True
                return
            fresh = CircadianState.load() or state
            fresh.closed_at = closed_at
            fresh.append_phase("nightly_close", "closed")
            fresh.archive_and_reset()

    await _emit(evaluator, "circadian:day_closed", {
        "date": state.date,
        "thread_id": state.thread_id,
        "closed_at": closed_at,
    })


async def recover_on_startup(
    platform: CircadianPlatform,
    config: CircadianConfig,
    *,
    evaluator: Any = None,
) -> None:
    """Reconcile leftover state when the daemon (re)starts (doc/57 §5, rows 2–4).

    - same-day, thread alive → resume the session (bot may have lost it)
    - yesterday, not yet closed → force-close + archive (the missed nightly)
    - yesterday, already closed → just archive away the stale record

    Never spawns today — that's the dawn cron's job (or the bot ``on_ready``
    catch-up if the daemon came up after dawn)."""
    state = CircadianState.load()
    if state is None:
        return

    if state.is_for_today(config.timezone):
        if await platform.verify_thread_alive(state.thread_id):
            await platform.ensure_session_loaded(state.thread_id)
            logger.info("[circadian] startup: resumed today's session %s", state.session_id)
        else:
            logger.warning(
                "[circadian] startup: today's thread %s gone; dawn/on_ready will rebuild",
                state.thread_id,
            )
        return

    logger.info("[circadian] startup: reconciling stale state from %s", state.date)
    closed = await _close_and_archive(state, platform, config)
    if closed is not None:
        await _emit(evaluator, *closed)


async def _close_and_archive(
    state: CircadianState,
    platform: CircadianPlatform,
    config: CircadianConfig,
) -> tuple[str, dict[str, Any]] | None:
    """Close (if still open) and archive a stale day's state. Returns the
    ``circadian:day_closed`` emit tuple when this call performed the close, else
    ``None``. Shared by startup recovery and the defensive cross-day path in
    ``ensure_today_session``."""
    emit: tuple[str, dict[str, Any]] | None = None
    if state.closed_at is None:
        try:
            await platform.close_daily_session(state.thread_id)
        except Exception:  # noqa: BLE001 — best effort; still archive the record
            logger.exception(
                "[circadian] recovery close failed for thread %s", state.thread_id
            )
        state.closed_at = datetime.now(ZoneInfo(config.timezone)).isoformat()
        emit = ("circadian:day_closed", {
            "date": state.date,
            "thread_id": state.thread_id,
            "closed_at": state.closed_at,
        })
    state.archive_and_reset()
    return emit


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

_DAWN_INTENT = (
    "Circadian dawn: ensure today's daily-life session exists. Deterministic "
    "spawn — not an agent run."
)
_CLOSE_INTENT = (
    "Circadian nightly close: stop today's daily-life session and trigger "
    "memory finalization. Deterministic — not an agent run."
)


def register_triggers(daemon: Any, platform: CircadianPlatform, config: CircadianConfig) -> None:
    """Register the dawn-spawn and nightly-close cron triggers with deterministic
    direct handlers (bypassing the LLM planner). Idempotent registration: the
    evaluator keys triggers by name, so re-registering overwrites cleanly."""
    evaluator = daemon.evaluator
    dawn_cron = local_hhmm_to_utc_cron(config.start, config.timezone)
    close_cron = local_hhmm_to_utc_cron(config.sleep, config.timezone)

    async def _dawn_handler(_trigger: Any, _context: dict[str, Any]) -> RunResult:
        # Re-read the rhythm table at the top of each day so edits made since
        # the daemon started take effect today without a restart (issue #477).
        # The Discord daemon is long-lived; without this, a changed rhythm.toml
        # would never be picked up. Runs before spawning today's session so the
        # day opens with the current anchor set.
        reload_rhythm_anchors(daemon, config)
        # #690 S4: re-check granted tool names against the registry, so the
        # dawn chime reports today's tables rather than yesterday's.
        daemon.check_permission_names()
        before = CircadianState.load()
        today = await ensure_today_session(
            datetime.now(timezone.utc), platform, config, evaluator=evaluator
        )
        # #690 S5a / #656: "spawned" means a session was created, never that
        # a chime went out — the dawn anchor records its own delivery.
        if today is None:
            return RunResult(FireOutcome.MISSED, "no_session")
        if before is None or before.session_id != today.session_id:
            return RunResult(FireOutcome.SPAWNED)
        return COMPLETED

    async def _close_handler(_trigger: Any, _context: dict[str, Any]) -> None:
        await close_today(platform, config, evaluator=evaluator)

    evaluator.register(CronTrigger(
        name="circadian:dawn_spawn", intent=_DAWN_INTENT,
        cron=dawn_cron, timezone=config.timezone, notify=False,
    ))
    daemon.register_direct_handler("circadian:dawn_spawn", _dawn_handler)

    evaluator.register(CronTrigger(
        name="circadian:nightly_close", intent=_CLOSE_INTENT,
        cron=close_cron, timezone=config.timezone, notify=False,
    ))
    daemon.register_direct_handler("circadian:nightly_close", _close_handler)

    logger.info(
        "[circadian] registered dawn=%s close=%s (%s) for channel resolution at spawn",
        dawn_cron, close_cron, config.timezone,
    )


def _make_phase_handler(
    daemon: Any,
    config: CircadianConfig,
    anchor: Anchor,
    peer_names: tuple[str, ...] = (),
):
    """Build the cron handler for one rhythm anchor.

    Bound as a default arg so closing over the loop variable in
    ``register_rhythm_anchors`` doesn't collapse all handlers onto the last
    anchor (the classic Python late-binding trap).
    """

    async def _phase_handler(_trigger: Any, _context: dict[str, Any]) -> RunResult:
        return await _deliver_phase_chime(daemon, config, anchor, peer_names)

    return _phase_handler


async def _deliver_phase_chime(
    daemon: Any,
    config: CircadianConfig,
    anchor: Anchor,
    peer_names: tuple[str, ...] = (),
) -> RunResult:
    """Fire one phase chime: build the request, route via the daemon's chime
    callback, append the outcome to ``phase_log``, and return it for the
    daemon's fire record.

    Body composition (PR3 #461 adds the second layer):
      - ``anchor.meaning`` (rhythm.toml, stable) — *why* this phase exists
      - ``daily_weave.md`` section matching ``anchor.name`` — today's *what*

    Both are markdown; the agent sees them concatenated under a 「今日織程」
    sub-heading so it can tell the difference between scaffolding and today's
    specifics. Missing weave file or missing section is normal — chimes fall
    through to ``meaning`` alone so a fresh install with no weave plan still
    works (PR2 acceptance preserved).

    When the bot can't deliver (no live thread, ``deliver_chime`` returns
    False) we log ``missed`` with a reason, so phase_log tells "never reached
    the agent" apart from "delivered" (#656). ``delivered`` means the target
    session accepted the chime into its queue.
    """
    intent = _compose_chime_intent(
        anchor, config, peer_names, permission_names=daemon.permission_names_line,
    )
    req = ChimeRequest(
        schedule_name=anchor.trigger_name,
        intent=intent,
        fired_at=datetime.now(timezone.utc),
        target={"type": "circadian_today", "fallback": "skip"},
        # Forward the anchor's declared permissions onto the chime (issue #525),
        # exactly as the schedule path does in AutonomyDaemon. This is the wire
        # that was missing: without it the fields parse into the Anchor but
        # never reach bot._apply_chime_permissions, so every daily session
        # re-asks DK for the same routine-safe phase action. trust_level is not
        # forwarded — the chime path has no planner gate to honour it (#525).
        allowed_tools=anchor.allowed_tools,
        scope_grants=anchor.scope_grants,
        open_slot=anchor.open_slot,
        input_trust="local",  # operator-defined rhythm, not today's weave text
        # Each phase sets its own tier (the anchor's, or the default) so a
        # deep phase's tier doesn't carry into the phases after it.
        model_tier=anchor.model_tier,
        resets_tier=True,
        program_intent=anchor.meaning.strip() or f"Circadian phase: {anchor.name}",
    )
    delivered = await daemon.deliver_chime(req)
    result = (
        RunResult(FireOutcome.DELIVERED) if delivered
        else RunResult(FireOutcome.MISSED, "no_today_session")
    )
    _record_phase_outcome(anchor.name, result.outcome.value, result.reason, config.timezone)

    # Issue #472: when dawn fires and last night's weave_revise actually
    # applied, the revised plan starts driving behaviour *today* — that is the
    # moment the change takes effect, so we emit the lifecycle event here.
    # NB: the shipped weave_revise (PR4 #462) proposes-and-applies atomically
    # in evening_closure — there is no separate dawn "confirm" step the
    # original issue assumed, and therefore no distinct evening "proposed"
    # state to emit. This single dawn-detected event is the honest "weave
    # changed and is now in effect" signal. Subscribers wire in via
    # [[autonomy.triggers]] on circadian:weave_applied; no internal subscriber
    # lands here by design (issue #472 "不做").
    if anchor.name == "dawn":
        applied = _yesterday_applied_proposals(config.timezone)
        if applied:
            # One event per dawn: the latest revision is the plan in effect.
            # If that one can't be read, stay quiet rather than announce the
            # superseded plan before it (#586); the chime names the artifact.
            artifact, latest = applied[-1]
            if latest is None:
                logger.warning(
                    "[circadian] weave_applied not emitted: latest revision "
                    "%s is unreadable", artifact,
                )
                return result
            await _emit(daemon.evaluator, "circadian:weave_applied", {
                "date": _today_str(config.timezone),
                "applied_from": latest.date,
                "rationale": latest.rationale,
            })
    return result


def _compose_chime_intent(
    anchor: Anchor,
    config: CircadianConfig,
    peer_names: tuple[str, ...] = (),
    permission_names: str = "",
) -> str:
    """Stitch rhythm meaning + today's weave section into the chime body.

    Layers (composed in order, each optional):
      1. ``anchor.meaning`` — rhythm.toml, the *why* of this phase (PR2)
      2. ``**今日織程**\\n{section}`` — daily_weave.md, today's *what* (PR3)
      3. ``**⚠️ daily_weave 標題重複**`` — dawn-only (#583). Repeated H2
         headings are withheld from every layer; this names them once.
      4. ``**昨夜你改了什麼**\\n…`` — yesterday's weave_revise summary,
         dawn-anchor only (PR4 #462). Lets DK find out about overnight
         self-revisions without a confirm round-trip. A parked-conflict
         layer may follow it.
      5. ``**今日織程（全局）**`` — dawn-only (#565). Sections claimed by no
         phase.
      6. ``**課表菜單**`` — anchors flagged ``program_menu`` (#584). The
         agent's own ``[programs.*]``, shown where tomorrow is chosen.
      7. ``**⚠️ 授權名稱對不上**`` — anchors flagged ``permission_report``
         (#690 S4). Granted tool names that are unknown, off or still
         pending, from the daemon's last registry check. Absent when every
         name registers.

    When every layer is empty we fall back to a generic intent so the chime
    is never an empty string (agents handle that poorly). Each sub-heading
    is the contract that tells the agent which layer it's reading.
    """
    meaning = anchor.meaning.strip()
    weave = load_weave()
    section = weave.section_for(anchor.name)

    parts: list[str] = []
    if meaning:
        parts.append(meaning)
    if section:
        parts.append(f"**今日織程**\n{section}")

    if anchor.name == "dawn":
        # Issue #583: repeated headings are withheld from every layer (there
        # is no right copy to pick). Say so once, at dawn, where the agent can
        # still repair the file before the day runs on a partial weave.
        if weave.duplicates:
            parts.append(
                "**⚠️ daily_weave 標題重複**\n"
                f"{describe_duplicates(weave.duplicates)}\n"
                "這些段落今天沒有送進 chime；需要內容就直接讀檔。"
            )
        revision_report = _yesterday_revision_report(config.timezone)
        if revision_report:
            parts.append(revision_report)
        # Issue #565: sections claimed by no phase are the day's *global*
        # layer — 今日 Program, 長線事項 carry, 喵吉持續關注. The weave file
        # has been written global-first since 2026-07-16, and a per-phase-only
        # delivery model dropped every one of them: a full file producing
        # empty chimes for six weeks.
        #
        # Dawn-only, deliberately. The other phases fire on environmental
        # cues and what the agent needs there is "how do I walk *this*
        # stretch"; the day's shape is already established by the dawn
        # intent. A phase_curiosity chime at 11:00 re-reading the full
        # 長線事項 is interference, not context.
        globals_ = weave.global_sections(peer_names)
        if globals_:
            body = "\n\n".join(
                f"## {name}\n{text}" for name, text in globals_.items()
            )
            parts.append(f"**今日織程（全局）**\n{body}")

    if anchor.program_menu:
        menu = _program_menu_layer(config.timezone)
        if menu:
            parts.append(menu)

    if anchor.permission_report and permission_names:
        parts.append(
            "**⚠️ 授權名稱對不上**\n"
            f"{permission_names}\n"
            "只是回報：授權沒有被更動。unknown 是沒有這個工具，off 是工具存在但目前沒註冊，"
            "pending 是 MCP 還沒載入完。"
        )

    if not parts:
        return f"Circadian phase: {anchor.name}"
    return "\n\n".join(parts)


def _is_sunday(tz: str) -> bool:
    return datetime.now(ZoneInfo(tz)).weekday() == 6


def _program_menu_layer(tz: str) -> str | None:
    """The 課表菜單 chime layer (issue #584).

    Its job is only that choosing stays *visible*: 38 sampled days before
    this had 33 default and never once maintenance / deep / intense, while
    the only prompt said "program 預設是 default". It lists the agent's own
    menu and says where a choice goes. It does not choose, count or block —
    DK's call (2026-09-17): soft quota, the menu is the agent's to think
    about. Sunday adds a look at the coming week, which is all that remains
    of doc/56 §13 Q5's weekly planning.
    """
    programs = load_programs()
    if not programs:
        return None

    lines = []
    for prog in programs:
        head = f"- `{prog.key}`" + (f" {prog.label}" if prog.label else "")
        if prog.personality:
            head += f" — {prog.personality}"
        if isinstance(prog.per_week, str):
            head += f"（建議：{prog.per_week}）"
        elif prog.per_week is not None:
            head += f"（建議每週 {prog.per_week} 次）"
        lines.append(head)
        if prog.notes:
            lines.append(f"  {prog.notes}")

    guidance = (
        "明天想走哪一個？寫進 daily_weave 的 Program 段就算數。"
        "default 不是預設答案；建議次數只是參考，不會擋。"
        "菜單是你的——想加新課表就直接改 rhythm.toml。"
    )
    if _is_sunday(tz):
        guidance += "\n今天週日：順便想想下週想怎麼排。"
    return "**課表菜單**\n" + "\n".join(lines) + "\n\n" + guidance


def _yesterday_str(tz: str) -> str:
    return (datetime.now(ZoneInfo(tz)) - timedelta(days=1)).strftime("%Y-%m-%d")


def _yesterday_applied_proposals(
    tz: str,
) -> list[tuple[Path, WeaveProposal | None]]:
    """Yesterday's proposals that applied cleanly (landed under
    ``proposals/applied/``, not parked under ``conflicts/``), oldest first.

    Shared by the dawn chime「昨夜你改了什麼」layer and the
    ``circadian:weave_applied`` emit (#472) so both read the same artifacts.
    A list since #583: the tool may run more than once a day (a morning fix
    plus the evening plan). Empty when no clean revision happened; an
    unreadable artifact is kept as ``None`` (#586)."""
    applied_dir = workspace_path(PROPOSALS_DIR) / APPLIED_SUBDIR
    return load_proposals_for_date(_yesterday_str(tz), applied_dir, tz)


def _format_proposal(proposal: Any, rationale_label: str) -> str:
    summary = "\n".join(f"- {line}" for line in proposal.summary_lines())
    return f"{summary}\n\n_{rationale_label}_：{proposal.rationale}"


def _format_unreadable(artifact: Path) -> str:
    return f"- ⚠️ 讀不回來：{artifact}（壞在哪看 daemon log）"


def _yesterday_revision_report(tz: str) -> str | None:
    """Look up yesterday's weave_revise artifacts and turn them into the
    「昨夜你改了什麼」 chime layer.

    Two possible artifact dirs, each holding ``{yesterday}-{HHMMSS}.toml``
    (or the pre-#583 ``{yesterday}-evening.toml``):
      - ``proposals/applied/`` — revise succeeded
      - ``proposals/conflicts/`` — DK hand-edit won the mtime race; proposal
        was parked, daily_weave.md untouched

    Returns ``None`` when neither has anything (no revision yesterday).
    Both layers can appear together since #583 made several artifacts per day
    reachable: an applied morning fix must not hide an evening revise that
    DK's hand-edit parked (PR #585 review P2). The applied layer nudges the
    agent to brief DK; the conflicts layer names each parked artifact so DK
    can decide what to do.
    """
    layers: list[str] = []

    applied = _yesterday_applied_proposals(tz)
    if applied:
        blocks = "\n\n".join(
            (_format_proposal(p, "理由") if p else _format_unreadable(artifact))
            for artifact, p in applied
        )
        layers.append(
            "**昨夜你改了什麼**\n"
            f"{blocks}\n"
            "\n→ 開場時跟 DK 簡述一下你昨夜對明天織程的調整。"
        )

    parked = load_proposals_for_date(
        _yesterday_str(tz), workspace_path(PROPOSALS_DIR) / CONFLICTS_SUBDIR, tz,
    )
    if parked:
        blocks = "\n\n".join(
            (f"{_format_proposal(p, '當時的理由')}\n_park 在_：{artifact}"
             if p else _format_unreadable(artifact))
            for artifact, p in parked
        )
        layers.append(
            "**昨夜的調整被擋下了（DK 半夜手改過 daily_weave.md）**\n"
            f"{blocks}\n"
            "\n→ 告訴 DK 這件事，問他要不要重 propose 或直接跳過。"
        )

    return "\n\n".join(layers) or None


def _record_phase_outcome(
    phase: str, outcome: str, reason: str | None, tz: str
) -> None:
    """Append one phase fire to today's ``phase_log`` under the state lock.

    Best-effort: if there's no live state, or it's not for today, or another
    writer holds the lock, we drop the record rather than block the cron.
    The lifecycle ``ensure_today_session`` / ``close_today`` paths are the
    authoritative writers; this is a sidecar audit trail.
    """
    with state_lock(blocking=False) as acquired:
        if not acquired:
            logger.debug("[circadian] phase_log skip for %s — state lock held", phase)
            return
        state = CircadianState.load()
        if state is None or not state.is_for_today(tz):
            return
        state.append_phase(phase, outcome, reason)
        try:
            state.save_atomic()
        except OSError:
            logger.exception("[circadian] phase_log save failed for %s", phase)


def register_rhythm_anchors(
    daemon: Any, config: CircadianConfig, anchors: list[Anchor]
) -> int:
    """Register one CronTrigger + direct handler per rhythm anchor.

    Idempotent: re-registering overwrites by trigger name (the evaluator
    keys triggers by name). Anchor times are local wall-clock in
    ``config.timezone`` — converted to UTC cron the same way the dawn/close
    triggers in :func:`register_triggers` are, so a single timezone source
    of truth governs them all. Returns the number of anchors wired.
    """
    evaluator = daemon.evaluator
    # The phase roster is captured here rather than re-read at chime time:
    # a handler must classify weave sections against the anchors it was
    # actually registered with. Re-reading rhythm.toml per chime would let a
    # missing or mid-edit table silently reclassify every phase-scoped
    # section as global (issue #565).
    peer_names = tuple(a.name for a in anchors)
    for anchor in anchors:
        cron = local_hhmm_to_utc_cron(anchor.time, config.timezone)
        evaluator.register(CronTrigger(
            name=anchor.trigger_name,
            intent=f"Circadian phase '{anchor.name}' — read from rhythm table",
            cron=cron,
            timezone=config.timezone,
            notify=False,
        ))
        daemon.register_direct_handler(
            anchor.trigger_name,
            _make_phase_handler(daemon, config, anchor, peer_names),
            on_missed=functools.partial(
                _record_phase_outcome, anchor.name, FireOutcome.MISSED.value,
                tz=config.timezone,
            ),
        )
    if anchors:
        logger.info(
            "[circadian] registered %d phase anchor(s) from rhythm table: %s",
            len(anchors),
            ", ".join(f"{a.name}@{a.time}" for a in anchors),
        )
        # Registration holds both halves of the weave split, so it is where
        # we can say how today's file will actually be delivered (issue
        # #565). Descriptive, not a warning: an all-global file is the
        # normal shape, and it now has somewhere to land.
        weave = load_weave()
        globals_ = weave.global_sections(a.name for a in anchors)
        if weave.sections:
            logger.info(
                "[circadian] daily weave: %d phase-scoped section(s), "
                "%d global section(s) delivered at dawn (%s)",
                len(weave.sections) - len(globals_),
                len(globals_),
                ", ".join(globals_) or "none",
            )
    return len(anchors)


# Prefix shared by every rhythm-anchor trigger (rhythm.py ``Anchor.trigger_name``
# builds ``circadian:phase_<name>``). The dawn/close lifecycle triggers use
# ``circadian:dawn_spawn`` / ``circadian:nightly_close`` and so are never matched
# — letting reload reconcile anchors without touching the day's bookends.
_PHASE_ANCHOR_PREFIX = "circadian:phase_"


def reload_rhythm_anchors(daemon: Any, config: CircadianConfig) -> int:
    """Re-read the rhythm table and reconcile the registered phase anchors.

    Called at each dawn (issue #477) so edits to ``rhythm.toml`` take effect
    the next day without restarting the daemon — the Discord daemon is a
    long-lived process that would otherwise never pick up a changed table.

    This is reconciliation, not a blind re-register: an anchor *removed* from
    the table has its ``CronTrigger`` and direct handler torn down, so a deleted
    phase stops firing instead of lingering as an orphan trigger. New or changed
    anchors are (re)registered idempotently by :func:`register_rhythm_anchors`.
    Only ``circadian:phase_*`` triggers are reconciled; the dawn/close triggers
    are left untouched. A missing/malformed table yields zero anchors, which
    simply retires every phase anchor — same tolerant contract as PR2.

    Returns the number of anchors registered after reconciliation.
    """
    anchors = load_rhythm()
    desired = {a.trigger_name for a in anchors}
    stale = [
        t.name
        for t in daemon.evaluator.list()
        if t.name.startswith(_PHASE_ANCHOR_PREFIX) and t.name not in desired
    ]
    for name in stale:
        daemon.evaluator.unregister(name)
        daemon.unregister_direct_handler(name)
        logger.info("[circadian] rhythm reload — retired anchor no longer in table: %s", name)
    return register_rhythm_anchors(daemon, config, anchors)


async def setup_circadian(
    daemon: Any, platform: CircadianPlatform, config: CircadianConfig
) -> bool:
    """One-shot wiring called from the bot+daemon assembly point *after the
    Discord client is ready* (so adapter calls reach a live connection).

    Startup steps (doc/57 §5, §9 restart-verification block; PR2 #460 adds
    step 2 — rhythm-driven phase anchors):

    1. Register the dawn/close cron triggers.
    2. Read the per-agent rhythm table and register one cron anchor per phase
       (zero ``loom.toml`` schedule entries; the table is the source of truth
       for "what does today look like"). A missing/malformed table logs a
       warning and leaves circadian to dawn + close only — the lifecycle
       still runs.
    2b. Register the room tick when ``autonomy/circadian/room.toml`` exists
       (furniture signals → wakes; spec outputs/doc/circadian_room).
    3. Recover leftover state (resume same-day, force-close stale yesterday).
    4. Catch-up spawn: if we came up during active hours, run the idempotent
       ``ensure_today_session`` so a daemon/bot that started after dawn still
       joins today's rhythm. ``ensure`` resumes when today's session is already
       alive, so this never double-spawns. Outside active hours we don't spawn —
       the dawn cron owns that.

    Returns False (no-op) when circadian is disabled."""
    if not config.enabled:
        return False
    register_triggers(daemon, platform, config)
    anchors = load_rhythm()
    register_rhythm_anchors(daemon, config, anchors)
    # The room (furniture-driven wakes) is optional: no room.toml ⇒ no tick.
    # Imported here because room.py imports this module at load time. A
    # broken room must never cost the day its recovery / catch-up spawn.
    from loom.autonomy.circadian import room
    try:
        room.register_room(daemon, config)
    except Exception:  # noqa: BLE001
        logger.exception("[circadian] room registration failed; continuing without it")
    await recover_on_startup(platform, config, evaluator=daemon.evaluator)
    if is_in_active_hours(datetime.now(ZoneInfo(config.timezone)), config):
        logger.info("[circadian] startup is within active hours — ensuring today's session")
        await ensure_today_session(
            datetime.now(timezone.utc), platform, config, evaluator=daemon.evaluator
        )
    return True
