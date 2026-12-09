"""One readable reason when a guard stops or asks (#704 S6).

Whichever layer holds a call back (the permission mode's decision, a hard
guardrail, read before write, scope, the argument schema), DK and Loom
Agent see one line in one format::

    守門・<layer>：<reason>

A confirm puts the session's permission mode in front of it
(``[自理] 守門・權限模式：Luna abstained``), on CLI and Discord alike. A
stop (an error the model reads) starts with the same line, then says what
to do next.
"""

from __future__ import annotations

import os
import re
import shlex
import time
from dataclasses import dataclass
from typing import Any

from .mode import PermissionMode

GUARD_REASON_KEY = "guard_reason"

LAYERS = {
    "mode": "權限模式",
    "hard": "硬護欄",
    "read_before_write": "先讀後寫",
    "scope": "授權範圍",
    "schema": "參數格式",
}


@dataclass(frozen=True)
class GuardReason:
    layer: str  # a key of LAYERS
    reason: str

    def line(self, mode: PermissionMode | None = None) -> str:
        prefix = f"[{mode.label}] " if mode is not None else ""
        return f"{prefix}守門・{LAYERS[self.layer]}：{self.reason}"


def guard_error(layer: str, reason: str, guidance: str = "") -> str:
    """The error text of a stop: the reason line, then what to do."""
    line = GuardReason(layer, reason).line()
    return f"{line}\n{guidance}" if guidance else line


def _missing(diff: Any) -> str:
    missing = getattr(diff, "missing", None) or ()
    return ", ".join(f"{r.resource}:{r.action} → {r.selector}" for r in missing)


def _tokens(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _closest_selector(command: str, selectors: list[str]) -> str:
    """The granted selector whose argv shares the longest leading words with
    any segment of *command*; ties go to the one sharing more file names."""
    segments = [_tokens(seg) for seg in re.split(r"&&|\|\||[;|\n]", command)]
    segments = [seg for seg in segments if seg]
    base = {os.path.basename(t) for seg in segments for t in seg}

    def score(selector: str) -> tuple[int, int]:
        words = _tokens(selector)
        best = 0
        for seg in segments:
            n = 0
            while n < min(len(words), len(seg)) and words[n] == seg[n]:
                n += 1
            best = max(best, n)
        return best, len({os.path.basename(w) for w in words} & base)

    return max(selectors, key=score)


def _exec_hint(diff: Any, grants: Any, command: str) -> str:
    """no_grant / form_mismatch for a refused exec call, or "" when the
    missing part is not exec. Explanation only: it never widens anything."""
    if grants is None:  # the caller did not look at grants: say nothing
        return ""
    if not any(r.resource == "exec" for r in getattr(diff, "missing", None) or ()):
        return ""
    now = time.time()
    selectors = [
        g.selector for g in grants or ()
        if g.resource == "exec" and g.action == "execute"
        and (g.valid_until == 0 or g.valid_until > now)
        and g.selector not in ("workspace", "*")
    ]
    if not selectors:
        return "no_grant: this turn has no exec grant at all"
    closest = _closest_selector(command, selectors)
    return (f"form_mismatch: exec is granted, but not in this command form "
            f"(one plain command, no cd/&&/;/|; closest granted: `{closest}`)")


def ask_reason(note: str | None, verdict: Any, diff: Any, *,
               grants: Any = None, command: str = "") -> GuardReason:
    """Why a call goes to DK, or is skipped when nobody attends.

    *note* is what the decision point said (``hard: …``, a classifier
    reason, ``""`` when nothing could approve it, None when it was not
    consulted); *verdict* and *diff* are the scope check's."""
    from .approval import describe_note
    from .scope import PermissionVerdict

    note = note or ""
    if note.startswith("hard: "):
        return GuardReason("hard", note.removeprefix("hard: "))
    beyond = verdict == PermissionVerdict.EXPAND_SCOPE
    if note == "rule-refuse: scope_ceiling" or (beyond and not note):
        missing = _missing(diff)
        hint = _exec_hint(diff, grants, command)
        return GuardReason("scope", "beyond the declared scope" + (f" ({missing})" if missing else "")
                           + (f" [{hint}]" if hint else ""))
    if note:
        hint = _exec_hint(diff, grants, command)
        return GuardReason("mode", describe_note(note) + (f" [{hint}]" if hint else ""))
    hint = _exec_hint(diff, grants, command)
    return GuardReason("mode", "no rule or grant covers this call" + (f" [{hint}]" if hint else ""))


def _call_mode(call: Any) -> PermissionMode | None:
    try:
        return PermissionMode(call.metadata.get("permission_mode"))
    except ValueError:
        return None


def confirm_line(call: Any) -> str:
    """The reason line a confirm shows, with the mode in front."""
    reason = call.metadata.get(GUARD_REASON_KEY)
    if not isinstance(reason, GuardReason):
        reason = ask_reason(call.metadata.get("classifier_note"),
                            call.metadata.get("scope_verdict"), call.metadata.get("scope_diff"))
    return reason.line(_call_mode(call))
