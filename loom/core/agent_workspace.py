"""Loom Agent's own workspace — the single source of its location (#702 S1).

Two roots, not one:

* **Agent workspace** (this module): Loom Agent's identity, config,
  secrets, circadian life, schedules, outputs and local skills. It does not
  depend on where Loom was launched, so every entry point (CLI, Discord
  daemon, a future Orca bot) finds the same self.
* **Session workspace** (``LoomSession.workspace``): the project the session
  works on — the launch cwd. File tools resolve relative paths there.

Location: ``$LOOM_WORKSPACE`` when set, else ``~/.loom/workspace``. It is a
subdirectory rather than ``~/.loom`` itself so the databases and OAuth
tokens kept in ``~/.loom`` stay outside the area a later slice will let
Loom Agent's shell work in freely. The override is an environment variable,
not a ``loom.toml`` key, because ``loom.toml`` lives inside the workspace.

Harness code that needs the path calls :func:`agent_workspace` at use time
(never caches it at import) so tests and a changed environment are honoured.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_VAR = "LOOM_WORKSPACE"


def agent_workspace() -> Path:
    """Absolute path of Loom Agent's workspace (may not exist yet)."""
    raw = os.environ.get(ENV_VAR, "").strip()
    base = Path(raw).expanduser() if raw else Path.home() / ".loom" / "workspace"
    return base.resolve()


def repo_root() -> Path:
    """The Loom source checkout this package runs from."""
    return Path(__file__).resolve().parents[2]


def workspace_path(rel: str | Path) -> Path:
    """*rel* inside the agent workspace; an absolute *rel* is returned as is."""
    p = Path(rel)
    return p if p.is_absolute() else agent_workspace() / p


def skill_roots() -> list[Path]:
    """Skill directories in priority order; the first holding a name wins.

    1. ``<agent workspace>/skills`` — Loom Agent's own skills
    2. ``<repo>/skills``             — skills shipped (tracked) with Loom
    3. ``~/.loom/skills``            — user-level skills shared across agents
    """
    return list(dict.fromkeys(root for _, root in _labelled_skill_roots()))


def _labelled_skill_roots() -> list[tuple[str, Path]]:
    return [
        ("workspace", (agent_workspace() / "skills").resolve()),
        ("repo", (repo_root() / "skills").resolve()),
        ("user", (Path.home() / ".loom" / "skills").resolve()),
    ]


def skill_trust_key(path: Path) -> str | None:
    """A location-independent name for a file under a skill root, e.g.
    ``workspace:pet-cat/checks.py``; None outside every root.

    Skill trust records are keyed by this (#702 S1) so they survive the
    workspace or the checkout moving, while a same-name copy in another
    root, or anywhere else, still gets a record of its own (#700).
    """
    resolved = path.resolve()
    for label, root in _labelled_skill_roots():
        if resolved.is_relative_to(root):
            return f"{label}:{resolved.relative_to(root).as_posix()}"
    return None
