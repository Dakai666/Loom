"""
Weave journal — the daily life-log artifact (PR5, issue #463).

Per doc/56 §10 the rule is: semantic memory holds *structural insights*, the
journal holds *the texture of the day*. Without a journal, every life fragment
the agent wants to keep ("10:00 餵了喵吉", "讀了一篇好玩的論文") would either
be lost or pushed into semantic memory and dilute it. With a journal those go
to a dated markdown file instead — agent-readable when curiosity calls for it,
but never recalled by the routine memory pipeline.

Shape (doc/57 §7 PR5):

    autonomy/circadian/journal/YYYY-MM-DD.md
        # 2026-05-28 Journal

        ## 14:30 · 有趣發現
        ⋯

        ## 21:00 · 明日想試
        ⋯

True append at file level (POSIX ``O_APPEND``) — never read-modify-write, so
no mtime guard needed and concurrent calls don't tear (within one
``write()``). Lazy file creation: the H1 header is written on the first call
of the day. Dated paths, not rolling, so yesterday's file freezes the moment
midnight rolls.

Soft phase gating: ``journal_append`` is always callable. The
evening_closure chime body steers the agent toward this tool for
non-structural memories; nothing here enforces phase. Same pattern as
weave_revise (PR4 #462) — the tool is honest about "use me here", the
lifecycle doesn't police it.

Trust = SAFE because the worst case is "a journal file accumulates a wrong
entry" — recoverable by hand-editing the file. No memory pollution
(structurally — this module never talks to MemoryGovernor), no overwrites of
DK's edits (append-only).
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from loom.core.agent_workspace import workspace_path
from zoneinfo import ZoneInfo

from loom.core.harness.middleware import ToolCall, ToolResult
from loom.core.harness.permissions import ToolCapability, TrustLevel
from loom.core.harness.registry import ToolDefinition

logger = logging.getLogger(__name__)

# Relative to Loom Agent's workspace (#702 S1b), not the launch cwd.
DEFAULT_JOURNAL_DIR = Path("autonomy/circadian/journal")

# Convergent-dream reports land in their OWN dated tree, parallel to journal/.
# #499 (real run): sharing the journal file drowned the day's life entries under
# the much larger consolidation report — the spec §8 "two phases, one file"
# decision was falsified under real volume.
DEFAULT_DREAMS_DIR = Path("autonomy/circadian/dreams")

# kind: stable English enum keys (tool args) → Chinese H2 labels (file output).
# Mirrors the four bullet list in doc/56 §10.3.
#   moment    — 生活片段     a piece of the day's texture
#   finding   — 有趣發現     something curious / interesting noticed today
#   keepsake  — 留念         something worth remembering, but not a structural insight
#   tomorrow  — 明日想試     a soft wish/note for tomorrow (commitment goes via weave_revise)
KIND_LABELS: dict[str, str] = {
    "moment": "生活片段",
    "finding": "有趣發現",
    "keepsake": "留念",
    "tomorrow": "明日想試",
}


# System-generated entry labels — NOT in KIND_LABELS so the agent-facing
# journal_append tool's life-texture enum stays clean (#488, spec §8).
CONSOLIDATION_LABEL = "夢境鞏固"
DISTILL_LABEL = "記憶蒸餾"


def journal_path_for(date_str: str, base: Path | None = None) -> Path:
    """Dated journal file for ``date_str`` (YYYY-MM-DD). One file per day."""
    return (base or workspace_path(DEFAULT_JOURNAL_DIR)) / f"{date_str}.md"


def dream_path_for(date_str: str, base: Path | None = None) -> Path:
    """Dated convergent-dream report file for ``date_str`` (YYYY-MM-DD).

    Parallel to ``journal_path_for`` but rooted at ``dreams/`` so the
    consolidation report never shares a file with the life journal (#499).
    """
    return (base or workspace_path(DEFAULT_DREAMS_DIR)) / f"{date_str}.md"


def _append_dated_entry(
    target_dir: Path, now: datetime, label: str, body: str,
    *, header_title: str = "Journal",
) -> Path:
    """Append one ``## HH:MM · {label}`` entry to today's dated file.

    Single-source of the atomic-append behaviour shared by the agent
    ``journal_append`` tool and system-generated reports. Lazy H1 header
    (``# {date} {header_title}``) on first write of the day; one ``write()``
    syscall so concurrent appends don't tear (POSIX O_APPEND atomic ≤
    PIPE_BUF). ``header_title`` distinguishes the life journal from the dream
    report file. Raises ``OSError`` on IO failure — callers decide how to
    surface it.
    """
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M")
    path = target_dir / f"{date_str}.md"

    chunk = ""
    if not path.exists():
        chunk += f"# {date_str} {header_title}\n\n"
    chunk += f"## {time_str} · {label}\n{body}\n\n"

    # S3: this is the sole bounded self-recording operation permitted during
    # external wakes. Walk/open each directory and the generated date leaf
    # with O_NOFOLLOW, so a symlink cannot redirect it to policy/other files.
    import os
    root = target_dir.absolute()
    # Both production writers use <workspace>/autonomy/circadian/{journal,
    # dreams}. Only that configured workspace is trusted: resolving the
    # complete target would silently follow a hostile link inside it.
    # Standalone custom directories are caller-configured bases, never tool
    # arguments; preserve the same boundary at their parent (or cwd).
    if root.parts[-3:] in (("autonomy", "circadian", "journal"), ("autonomy", "circadian", "dreams")):
        base = root.parents[2]
    else:
        cwd = Path.cwd().absolute()
        base = cwd if root.is_relative_to(cwd) else root.parent
    relative = root.relative_to(base)
    directory = os.open(base.resolve(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts:
            try:
                os.mkdir(part, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=directory)
        try:
            import stat
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("journal target must be a single-link regular file")
            with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as fh:
                fh.write(chunk)
        finally:
            os.close(fd)
    finally:
        os.close(directory)
    return path


def append_consolidation_report(
    report_body: str,
    *,
    timezone: str = "Asia/Taipei",
    dreams_dir: Path | None = None,
) -> Path:
    """Append a convergent-dream pass report to today's dream file (spec §8; #499).

    System-generated (written by the convergent-dream orchestrator, not the
    agent), so it uses the ``夢境鞏固`` label directly rather than a
    ``journal_append`` ``kind`` — keeping the agent tool's enum life-texture
    only. Lands in its OWN dated tree (``autonomy/circadian/dreams/``), parallel
    to the life journal: #499 real-run finding showed the report dwarfs and
    drowns the day's journal entries when they share a file. ``grep 夢境鞏固
    dreams/`` to review. Returns the path.
    """
    return _append_dream_report(CONSOLIDATION_LABEL, report_body, timezone, dreams_dir)


def append_distill_report(
    report_body: str,
    *,
    timezone: str = "Asia/Taipei",
    dreams_dir: Path | None = None,
) -> Path:
    """Append a distill-dream pass report (``記憶蒸餾``) to today's dream file.

    Same dated ``dreams/`` tree as the convergent dream's 夢境鞏固 reports
    (#613 E); ``grep 記憶蒸餾 dreams/`` to review. Returns the path.
    """
    return _append_dream_report(DISTILL_LABEL, report_body, timezone, dreams_dir)


def _append_dream_report(
    label: str, report_body: str, timezone: str, dreams_dir: Path | None,
) -> Path:
    """Shared writer for system dream reports in the dated ``dreams/`` tree."""
    target_dir = dreams_dir or workspace_path(DEFAULT_DREAMS_DIR)
    now = datetime.now(ZoneInfo(timezone))
    return _append_dated_entry(
        target_dir, now, label, report_body,
        header_title="Dream Consolidation",
    )


def make_journal_append_tool(
    *,
    timezone: str = "Asia/Taipei",
    journal_dir: Path | None = None,
) -> ToolDefinition:
    """Build the ``journal_append`` tool. Factory pattern matches
    ``make_weave_revise_tool`` so tests can redirect IO and so the date stamp
    follows engine timezone rather than wall-clock UTC.
    """
    target_dir = journal_dir or workspace_path(DEFAULT_JOURNAL_DIR)

    async def _journal_append(call: ToolCall) -> ToolResult:
        kind = str(call.args.get("kind", "")).strip()
        body = str(call.args.get("body", "")).strip()

        if kind not in KIND_LABELS:
            return ToolResult(
                call_id=call.id, tool_name=call.tool_name, success=False,
                error=(
                    f"'kind' must be one of {sorted(KIND_LABELS)}; got {kind!r}. "
                    "moment=生活片段, finding=有趣發現, keepsake=留念, "
                    "tomorrow=明日想試。"
                ),
            )
        if not body:
            return ToolResult(
                call_id=call.id, tool_name=call.tool_name, success=False,
                error="'body' is empty — journal entries must have content.",
            )

        now = datetime.now(ZoneInfo(timezone))
        time_str = now.strftime("%H:%M")
        label = KIND_LABELS[kind]

        try:
            path = _append_dated_entry(target_dir, now, label, body)
        except OSError:
            return ToolResult(
                call_id=call.id, tool_name=call.tool_name, success=False,
                error="journal directory or file is unavailable (links and special files are refused)",
            )

        return ToolResult(
            call_id=call.id, tool_name=call.tool_name, success=True,
            output=f"journal entry added → {path} [{time_str} · {label}]",
        )

    return ToolDefinition(
        name="journal_append",
        description=(
            "Append a dated entry to today's weave journal "
            "(autonomy/circadian/journal/YYYY-MM-DD.md). Use this for life "
            "fragments, curious findings, keepsakes worth remembering, and "
            "soft 'maybe try tomorrow' notes, kept as written. recall finds "
            "journal entries again when the journal is a document collection "
            "(it is in the default config). Commitments to actually change "
            "tomorrow's plan go to weave_revise. One file per day, "
            "append-only. Always callable; especially natural during "
            "evening_closure."
        ),
        trust_level=TrustLevel.SAFE,
        capabilities=ToolCapability.MUTATES,
        input_schema={
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": sorted(KIND_LABELS),
                    "description": (
                        "moment: a piece of today's texture. "
                        "finding: something curious noticed today. "
                        "keepsake: something worth keeping as written. "
                        "tomorrow: a soft note about what to try tomorrow "
                        "(commitments go via weave_revise instead)."
                    ),
                },
                "body": {
                    "type": "string",
                    "description": (
                        "Markdown body for the entry — bullets, blockquotes, "
                        "nested headings all preserved verbatim."
                    ),
                },
            },
            "required": ["kind", "body"],
        },
        executor=_journal_append,
        tags=["circadian", "journal", "write"],
        impact_scope="filesystem",
    )
