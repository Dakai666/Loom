"""
Rhythm table — the per-agent answer to "今天怎麼過".

doc/56 §3.3 draws a hard line: ``loom.toml`` is for cron / trigger *engine*
config, not for describing a day's life. So the daily phase anchors (when
``dawn`` fires, what ``shared_learning`` *means* to this agent) live in a
separate workspace-relative file — ``autonomy/circadian/rhythm.toml`` — that
each agent owns independently. 絲絲 in one workspace and 小晴 in another can
share the same circadian engine while their days look nothing alike.

The reader is tolerant by contract (issue #460 acceptance row 3): a missing
or malformed file logs a warning and returns ``[]`` so the dawn/close
lifecycle from PR1 keeps working. Anchors with bad time strings or duplicate
names are dropped individually, not whole-file rejected, so one typo never
silences the rest of the day.

An activity can recur (issue #526): ``time`` accepts a list, so one block
(``name = "pet"``, ``time = ["10:00", "19:00"]``) fires at every slot while
staying a single *identity* — one ``daily_weave`` section, one ``meaning``.
The loader expands such a block into one :class:`Anchor` per slot, giving each
a unique trigger name (``@HHMM`` suffix). Because recurrence has its own
expression, ``name`` is still required to be unique *across blocks* — a
duplicate block name remains a genuine error (keep-first).
"""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from loom.core.agent_workspace import workspace_path
from typing import Any

from loom.autonomy.permission_names import (
    configured_mcp_servers,
    warn_allowed_tool_drift,
    workspace_skill_names,
)
from loom.autonomy.skill_allows import SkillAllowsError, activity_permission_fields, activity_workspace

logger = logging.getLogger(__name__)

# Workspace-relative path. Per-agent isolation is by cwd (same convention as
# ``loom.toml`` itself), so a single hardcoded path is enough — different
# agents run in different workspaces and see different rhythm files.
DEFAULT_RHYTHM_PATH = Path("autonomy/circadian/rhythm.toml")


@dataclass(frozen=True)
class Anchor:
    """One time-anchored phase on the agent's day.

    ``meaning`` is markdown-flavoured text the cron handler injects verbatim
    into the ``<system_chime>`` body — *not* a bare phase enum (see doc/57 §
    "Phase chime prompt contract"). Keeping the life-semantics in data, not
    in code, is what lets per-agent rhythm tables stay independent.
    """

    time: str       # "HH:MM" local wall-clock in [autonomy.circadian].timezone
    name: str       # the activity's *identity* — the join key into daily_weave
    meaning: str    # markdown body the chime injects (the "why" of this phase)
    public: bool = True
    trigger_suffix: str = ""  # "@HHMM" disambiguator for multi-time activities

    # Skill-bound permissions (issue #525 / #708). Open slots retain tool
    # declarations, discard configured grants, and have no scope ceiling.
    # A skill-bound phase can do tool work
    # (research, write a draft, run the pet script) without re-asking DK every
    # day. _deliver_phase_chime forwards these onto the ChimeRequest;
    # bot._apply_chime_permissions pre-authorises them for the phase turn (and
    # revokes after). NOTE: ``trust_level`` is intentionally NOT an anchor field
    # — the chime path doesn't run the planner notify/HOLD gate that gives
    # ``trust_level`` meaning for schedules, so exposing it would be a false
    # affordance. Phase authorisation is allowed_tools + scope_grants only.
    allowed_tools: tuple[str, ...] = ()
    scope_grants: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    # Issue #584: this phase's chime carries the program menu — set it on the
    # phase where the next day's program gets chosen (evening_closure).
    program_menu: bool = False

    # #690 S4: this phase's chime carries the permission-name report (granted
    # tool names the registry doesn't have). Set it on the phase that opens
    # the day (dawn), where the tables can still be fixed before they run.
    permission_report: bool = False

    # The LLM tier this phase runs on ([cognition.tiers] in loom.toml). Every
    # phase chime sets the tier for its phase: this value, or the default tier
    # when ``None`` — so a deep phase's tier never leaks into the next one.
    model_tier: int | None = None

    # Compatibility only: legacy_reason is ignored for open slots.
    legacy_reason: str | None = None
    open_slot: bool = False
    """No skills in the rhythm entry: an ordinary turn for the agent's life."""

    @property
    def trigger_name(self) -> str:
        # ``name`` is the activity identity (one weave section per name), so it
        # is NOT unique when an activity recurs (issue #526: pet at 10:00 and
        # 19:00). The cron evaluator keys triggers by name, so each fire needs a
        # unique trigger — the loader appends a per-slot ``@HHMM`` suffix when an
        # activity has >1 time. Single-time activities keep the bare
        # ``circadian:phase_<name>`` form (backward-compatible).
        return f"circadian:phase_{self.name}{self.trigger_suffix}"


@dataclass(frozen=True)
class Program:
    """One entry of the agent's program menu (``[programs.<key>]``, #584).

    The menu is the agent's own — it writes and grows it. The engine only
    shows it where tomorrow gets chosen; the choice itself stays prose in
    ``daily_weave.md``. ``per_week`` is a suggestion the menu displays, never
    a quota anything enforces — an integer, or the agent's own words for a
    rhythm no integer states honestly ("隔週一次" for a travel day) (DK, 2026-09-17: soft by design). Other fields
    in the table (``morning_weight``…) are the agent's notes to itself and
    are not read here.
    """

    key: str
    label: str = ""
    personality: str = ""
    notes: str = ""
    per_week: int | str | None = None


def load_programs(path: Path | None = None) -> list[Program]:
    """Read ``[programs.*]`` from the rhythm table, in declaration order.

    Tolerant like :func:`load_rhythm`: a missing or broken file yields ``[]``
    (no menu layer), a non-table entry is skipped, a ``per_week`` that is
    neither an integer nor non-blank text is ignored.
    """
    p = path or workspace_path(DEFAULT_RHYTHM_PATH)
    if not p.exists():
        return []
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        logger.warning("[circadian] rhythm table at %s unreadable (%s); no program menu", p, exc)
        return []
    entries = raw.get("programs")
    if not isinstance(entries, dict):
        return []

    programs: list[Program] = []
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            logger.warning("[circadian] rhythm program %r is not a table; skipping", key)
            continue
        per_week = entry.get("per_week")
        if isinstance(per_week, str):
            per_week = per_week.strip() or None
        elif per_week is not None and (isinstance(per_week, bool) or not isinstance(per_week, int)):
            logger.warning(
                "[circadian] rhythm program %r has per_week %r; use an integer "
                "or text like \"隔週一次\" — ignored", key, per_week,
            )
            per_week = None
        programs.append(Program(
            key=str(key),
            label=str(entry.get("label", "")).strip(),
            personality=str(entry.get("personality", "")).strip(),
            notes=str(entry.get("notes", "")).strip(),
            per_week=per_week,
        ))
    return programs


def _validate_hhmm(value: str) -> bool:
    try:
        h_str, m_str = value.split(":")
        h, m = int(h_str), int(m_str)
    except (ValueError, AttributeError):
        return False
    return 0 <= h < 24 and 0 <= m < 60


def _parse_model_tier(entry: dict[str, Any], name: str) -> int | None:
    """``model_tier`` must be a positive int; anything else is dropped with a
    warning so the anchor still loads on the default tier."""
    raw = entry.get("model_tier")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        logger.warning(
            "[circadian] rhythm anchor %r has invalid model_tier %r (want a "
            "positive int); phase runs on the default tier", name, raw,
        )
        return None
    return raw


def load_rhythm(
    path: Path | None = None,
    *,
    workspace: Path | None = None,
    mcp_servers: Collection[str] | None = None,
) -> list[Anchor]:
    """Read the rhythm table, returning anchors in declaration order.

    Returns ``[]`` for any failure mode the engine should survive: file
    absent, unreadable bytes, invalid TOML, missing ``[[anchors]]`` array.
    Per-anchor errors (missing fields, bad time, duplicate name) are logged
    and the bad anchor skipped — the rest of the table still loads.

    Without skills an anchor is an open slot: tool declarations remain,
    scope_grants and legacy_reason are ignored. Skill-bound anchors keep their union/subset
    contract; schedules retain their separate non-skill compatibility path.

    ``time`` may be a scalar ``"HH:MM"`` or a list of them (issue #526). A
    list expands to one anchor per *valid, distinct* slot, all sharing name +
    meaning; invalid slots inside the list are dropped individually. When a
    block contributes >1 slot, each anchor's trigger name carries an ``@HHMM``
    suffix so the cron evaluator (which keys triggers by name) sees them as
    distinct fires instead of silently collapsing them onto the first.
    """
    p = path or workspace_path(DEFAULT_RHYTHM_PATH)
    if not p.exists():
        logger.info("[circadian] rhythm table not found at %s — engine runs with no phase anchors", p)
        return []
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        logger.warning("[circadian] rhythm table at %s unreadable (%s); no anchors registered", p, exc)
        return []

    anchors: list[Anchor] = []
    seen: set[str] = set()
    entries = raw.get("anchors")
    if not isinstance(entries, list):
        if entries is not None:
            logger.warning("[circadian] rhythm: 'anchors' must be a TOML array, got %s", type(entries).__name__)
        return []

    ws = activity_workspace(p, DEFAULT_RHYTHM_PATH, workspace)
    servers = configured_mcp_servers() if mcp_servers is None else frozenset(mcp_servers)
    skills = workspace_skill_names(ws)

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            logger.warning("[circadian] rhythm anchor #%d is not a table; skipping", idx)
            continue
        try:
            raw_time = entry["time"]
            name = str(entry["name"])
        except KeyError as exc:
            logger.warning("[circadian] rhythm anchor #%d missing required field %s; skipping", idx, exc)
            continue

        # ``time`` is a scalar or a list. Normalise to an ordered, de-duplicated
        # list of valid HH:MM slots; bad slots are dropped individually so one
        # typo in a list never silences the whole activity.
        raw_slots = raw_time if isinstance(raw_time, list) else [raw_time]
        slots: list[str] = []
        for raw_slot in raw_slots:
            slot = str(raw_slot)
            if not _validate_hhmm(slot):
                logger.warning("[circadian] rhythm anchor %r has invalid time %r; skipping that slot", name, slot)
                continue
            if slot not in slots:
                slots.append(slot)
        if not slots:
            logger.warning("[circadian] rhythm anchor %r has no valid time; skipping", name)
            continue
        if name in seen:
            logger.warning("[circadian] rhythm anchor name=%r duplicated; keeping first occurrence", name)
            continue

        meaning = str(entry.get("meaning", "")).strip()
        public = bool(entry.get("public", True))
        program_menu = bool(entry.get("program_menu", False))
        permission_report = bool(entry.get("permission_report", False))
        model_tier = _parse_model_tier(entry, name)
        # Permission fields parse through the shared autonomy helper (issue
        # #525) — same code path as schedules.toml — and belong to the activity
        # identity, so every expanded slot of a recurring activity shares them.
        source = f"rhythm anchor {name!r}"
        try:
            perms = activity_permission_fields(entry, source, ws, open_slot=True)
        except SkillAllowsError as exc:
            logger.error("[circadian] rhythm anchor %r rejected: %s", name, exc)
            continue
        warn_allowed_tool_drift(
            source, perms["allowed_tools"], mcp_servers=servers, skill_names=skills,
        )
        allowed_tools = tuple(perms["allowed_tools"])
        scope_grants = tuple(perms["scope_grants"])
        if "trust_level" in entry:
            logger.warning(
                "[circadian] rhythm anchor %r sets trust_level, which is ignored "
                "for phase anchors (the chime path has no planner gate); use "
                "allowed_tools / scope_grants instead", name,
            )
        legacy_reason = None  # compatibility input is deliberately ignored
        # Suffix the trigger only when the activity genuinely recurs: a single
        # surviving slot keeps the bare ``circadian:phase_<name>`` (backward
        # compatible), so the @HHMM form reflects reality, not declared intent.
        multi = len(slots) > 1
        for slot in slots:
            suffix = f"@{slot.replace(':', '')}" if multi else ""
            anchors.append(Anchor(
                time=slot, name=name, meaning=meaning, public=public,
                trigger_suffix=suffix,
                allowed_tools=allowed_tools, scope_grants=scope_grants,
                program_menu=program_menu, model_tier=model_tier,
                permission_report=permission_report,
                legacy_reason=legacy_reason,
                open_slot="skills" not in entry,
            ))
        seen.add(name)

    return anchors
