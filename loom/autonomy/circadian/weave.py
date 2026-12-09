"""
Daily weave plan — today's specific items per phase (PR3, issue #461).

The rhythm table from PR2 ([[rhythm.py]]) answers *what phases exist and why*
— stable, edited rarely. The weave plan answers *what does this phase look
like today* — content, can change daily. doc/56 §6: "Daily Weave 是
Circadian Autonomy 的日程內容層 … 類似遊戲『美少女夢工廠』的 time block".

Composition at chime time (lifecycle._deliver_phase_chime):
    intent = anchor.meaning   ← rhythm.toml, the *why*
           + weave.section_for(anchor.name)   ← daily_weave.md, today's *what*

Phase name is the bridge: `anchor.name` must match a markdown H2 heading
verbatim. doc/57 §8 Q2: rolling file (not dated) — the agent rewrites it
nightly via the proposal tool (#462 PR4); for now any caller (user or
agent) just edits the file in place.

Tolerant by contract: missing file, unreadable bytes, no H2 sections, all
return an empty WeavePlan so phase chimes keep firing with `meaning` alone.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from loom.core.agent_workspace import workspace_path

logger = logging.getLogger(__name__)

DEFAULT_WEAVE_PATH = Path("autonomy/circadian/daily_weave.md")

# ATX H2: `## heading text` (two hashes, at least one space, then text).
# We intentionally do *not* support Setext (===/---) headings — the example
# template and proposal tool both write ATX, and Setext would muddy the
# regex without buying anything.
_H2_RE = re.compile(r"^##\s+(.+?)\s*$")


def describe_duplicates(duplicates: dict[str, int]) -> str:
    """Agent-facing explanation of a stacked weave file (issue #583).

    Shared by the revise tool's refusal and the dawn warning so both say the
    same thing: what repeated, why that happens, and how to repair it."""
    listed = "、".join(f"`{name}`×{n}" for name, n in duplicates.items())
    return (
        f"daily_weave.md 裡這些 H2 標題出現不只一次：{listed}。"
        "這份檔只放一天的織程——通常是把好幾天的內容疊在同一檔。"
        "把舊的日子移到 `autonomy/circadian/daily_weave/<date>.md`，"
        "讓每個標題只出現一次。"
    )


class DuplicateWeaveSectionsError(ValueError):
    """The weave file repeats an H2 heading, so no section map is trustworthy.

    Raised by :func:`load_weave_for_revision`: rewriting from a collapsed map
    is what destroyed seven stacked days on 2026-09-17 (issue #583)."""

    def __init__(self, duplicates: dict[str, int]) -> None:
        self.duplicates = dict(duplicates)
        super().__init__(describe_duplicates(self.duplicates))


@dataclass(frozen=True)
class WeavePlan:
    """Parsed daily weave: phase name → markdown body for that section.

    ``section_for`` is the only consumer-facing method; everything else is
    internal to the parser. Empty plan (missing file / no H2s) returns
    ``None`` for every lookup so the composition site can do a simple
    truthy-check.
    """

    sections: dict[str, str] = field(default_factory=dict)
    # Heading → occurrence count for every H2 that appears more than once.
    # Those names are withheld from ``sections`` (issue #583).
    duplicates: dict[str, int] = field(default_factory=dict)

    def section_for(self, phase_name: str) -> str | None:
        body = self.sections.get(phase_name)
        return body if body else None

    def global_sections(self, anchor_names: Iterable[str]) -> dict[str, str]:
        """Sections claimed by no phase — the day's *global* layer.

        ``section_for`` answers "what does this phase look like today". But
        the weave file in practice is written global-first: 今日 Program,
        長線事項 carry, 喵吉持續關注 — content about the whole day, not one
        phase. Under a per-phase-only delivery model those were parsed and
        then silently dropped, which is how issue #565's six-week blackout
        stayed invisible: the file was full and every chime was empty.

        Anything whose heading is not an anchor name is therefore global by
        definition, rather than a naming mistake to be corrected. File order
        is preserved (the agent wrote them in a deliberate sequence) and
        empty-bodied headings are dropped as placeholders.
        """
        claimed = set(str(a) for a in anchor_names)
        return {
            name: body
            for name, body in self.sections.items()
            if name not in claimed and body.strip()
        }


def load_weave_for_revision(
    path: Path | None = None,
) -> tuple[str, dict[str, str], int] | None:
    """Read the weave file for the revise tool: prelude + sections + mtime_ns.

    The revise tool (PR4 #462) needs three things load_weave() doesn't give:

    - **Prelude**: everything before the first H2 (typical: ``# 今日織程`` +
      ``date: ...`` + free-form blurb). Preserved verbatim so DK's hand-edits
      to the header survive a tool-driven rewrite.
    - **mtime_ns**: stamped onto the proposal artifact so apply-time can
      detect a concurrent hand-edit (mtime conflict guard). Nanosecond
      precision so two writes within the same wall-second still differ.
    - **Raw sections** as a dict (not the read-only ``WeavePlan`` wrapper)
      so the apply path can mutate it directly per the proposal's changes.

    Stable-snapshot contract (PR #481 review P1): stat-before, read,
    stat-after; if mtime drifted during the read we treat the whole
    snapshot as torn and return None. Without this guard, a hand-edit
    landing between ``read_text()`` and ``stat()`` would yield (stale
    content, fresh mtime) — the later guard would then pass and the
    tool would silently overwrite DK's edit.

    Returns ``None`` when the file doesn't exist, is unreadable, or
    changed mid-snapshot. Raises :class:`DuplicateWeaveSectionsError` when an
    H2 heading repeats — the section map would be lossy, and a rewrite from
    it deletes every other copy (issue #583). Fence-aware H2 boundary
    detection (same lesson as PR3 review).
    """
    p = path or workspace_path(DEFAULT_WEAVE_PATH)
    if not p.exists():
        return None
    try:
        mtime_before = p.stat().st_mtime_ns
        text = p.read_text(encoding="utf-8")
        mtime_after = p.stat().st_mtime_ns
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("[circadian] daily weave at %s unreadable (%s)", p, exc)
        return None
    if mtime_before != mtime_after:
        logger.warning(
            "[circadian] daily weave at %s changed during snapshot (mtime_ns %d → %d); "
            "treating as torn read", p, mtime_before, mtime_after,
        )
        return None
    mtime = mtime_after

    prelude_lines: list[str] = []
    rest_lines: list[str] = []
    in_fence = False
    in_prelude = True
    for line in text.splitlines():
        stripped = line.lstrip()
        is_fence = stripped.startswith("```") or stripped.startswith("~~~")
        if is_fence:
            in_fence = not in_fence
            (prelude_lines if in_prelude else rest_lines).append(line)
            continue
        if in_prelude and not in_fence and _H2_RE.match(line):
            in_prelude = False
        (prelude_lines if in_prelude else rest_lines).append(line)

    prelude = "\n".join(prelude_lines)
    if prelude and not prelude.endswith("\n"):
        prelude += "\n"
    sections, duplicates = _parse_h2_sections("\n".join(rest_lines))
    if duplicates:
        raise DuplicateWeaveSectionsError(duplicates)
    return prelude, sections, mtime


def load_weave(path: Path | None = None) -> WeavePlan:
    """Read and parse the rolling daily weave file.

    Returns an empty ``WeavePlan`` for every failure mode the engine must
    survive: file absent, OS read error, decode error, no H2s. The lifecycle
    chime composer treats empty-plan the same as missing-section so the
    chime body falls through to ``anchor.meaning`` alone.
    """
    p = path or workspace_path(DEFAULT_WEAVE_PATH)
    if not p.exists():
        logger.info(
            "[circadian] daily weave at %s not found — chimes use rhythm meaning only",
            p,
        )
        return WeavePlan()
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("[circadian] daily weave at %s unreadable (%s)", p, exc)
        return WeavePlan()
    sections, duplicates = _parse_h2_sections(text)
    if duplicates:
        logger.warning(
            "[circadian] daily weave at %s repeats H2 heading(s) %s; "
            "withheld from chimes",
            p, duplicates,
        )
    return WeavePlan(sections=sections, duplicates=duplicates)


def _parse_h2_sections(text: str) -> tuple[dict[str, str], dict[str, int]]:
    """Walk the markdown line-by-line, slicing it on H2 boundaries.

    Body is every line between this H2 and the next (or EOF), with leading
    and trailing whitespace stripped but inner content preserved verbatim —
    bullets, code fences, nested headings, blank lines all survive. The
    agent reads the chime body as markdown so faithful preservation matters.

    Fenced-code-block awareness (PR #480 review P2): a line like
    ``## not_a_phase`` *inside* a ``` ``` `` or ``~~~`` fence is content, not
    a section boundary. Without this guard a weave section that shows a
    markdown example would lose every line after the fake heading. The
    fence delimiter lines themselves remain part of the body.

    Duplicate H2 names (issue #583): returned as ``(sections, duplicates)``
    where a repeated name is dropped from ``sections`` and counted in
    ``duplicates``. There is no right copy to pick — whether the top or the
    bottom block is today's depends on how the days were stacked, and the old
    last-wins rule quietly served the oldest one for nine days.
    """
    occurrences: list[tuple[str, str]] = []
    current_name: str | None = None
    current_body: list[str] = []
    in_fence = False

    def _flush() -> None:
        nonlocal current_name
        if current_name is None:
            return
        occurrences.append((current_name, "\n".join(current_body).strip()))

    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            if current_name is not None:
                current_body.append(line)
            continue
        if not in_fence:
            m = _H2_RE.match(line)
            if m:
                _flush()
                current_name = m.group(1).strip()
                current_body.clear()
                continue
        if current_name is not None:
            current_body.append(line)
    _flush()

    counts: dict[str, int] = {}
    for name, _ in occurrences:
        counts[name] = counts.get(name, 0) + 1
    duplicates = {name: n for name, n in counts.items() if n > 1}
    sections = {
        name: body for name, body in occurrences if name not in duplicates
    }
    return sections, duplicates
