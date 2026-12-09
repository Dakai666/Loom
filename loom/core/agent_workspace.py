"""Loom Agent's own workspace, her home — the single source of its location (#702 S1, S1b).

Two roots, not one:

* **Agent workspace** (this module): Loom Agent's identity, config,
  secrets, circadian life, schedules, outputs and local skills. It does not
  depend on where Loom was launched, so every entry point (CLI, Discord
  daemon, a future Orca bot) finds the same self.
* **Session workspace** (``LoomSession.workspace``): the project the session
  works on — the launch cwd.

A turn's relative paths resolve at its base (:func:`turn_base`, #702 S1b):
home for Loom Agent's life turns (chime, autonomy), the session workspace
for every other turn.

Location: ``$LOOM_WORKSPACE`` when set, else ``~/.loom/workspace``. It is a
subdirectory rather than ``~/.loom`` itself so the databases and OAuth
tokens kept in ``~/.loom`` stay outside home, where Loom Agent's shell
works freely (``approval.home_shell``). The override is an environment variable,
not a ``loom.toml`` key, because ``loom.toml`` lives inside the workspace.

Harness code that needs the path calls :func:`agent_workspace` at use time
(never caches it at import) so tests and a changed environment are honoured.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path, PurePosixPath

ENV_VAR = "LOOM_WORKSPACE"

# Turns of Loom Agent's own life: rhythm anchors and room wakes (``chime``)
# and schedules (``autonomy``). They run at home (#702 S1b).
LIFE_ORIGINS = frozenset({"chime", "autonomy"})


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


def turn_base(origin: str | None, session_workspace: Path) -> Path:
    """Where a turn's relative paths resolve and its shell runs (#702 S1b).

    Loom Agent's life turns (:data:`LIFE_ORIGINS`) run at home, where her
    schedules, rhythm, journal, news and local skills live. Every other turn
    (a conversation, a subagent) works in the session workspace, the
    project it was launched in. A home that does not exist yet (a fresh
    install, a test) leaves the session workspace in place.
    """
    if origin in LIFE_ORIGINS:
        home = agent_workspace()
        if home.is_dir():
            return home
    return session_workspace


def find_skill(name: str) -> Path | None:
    """The directory of skill *name*: the first skill root holding it."""
    if not name or "/" in name or name in (".", ".."):
        return None
    for root in skill_roots():
        if (root / name / "SKILL.md").is_file():
            return root / name
    return None


def skill_script(token: str, cwd: Path) -> Path | None:
    """Where ``skills/<name>/<rest>`` really is, when *cwd* has no such skill.

    ``skills/<name>/…`` is a skill file's location-independent name (the
    same idea as :func:`skill_trust_key`): a schedule or a SKILL.md says
    ``python3 skills/pet-cat/pet.py status`` whichever root the skill lives
    in. Returns None when the token is not such a name, when *cwd* has that
    skill itself, or when no root holds it.
    """
    rel = PurePosixPath(token[2:] if token.startswith("./") else token)
    if len(rel.parts) < 3 or rel.parts[0] != "skills" or ".." in rel.parts:
        return None
    if (cwd / "skills" / rel.parts[1]).exists():
        return None
    found = find_skill(rel.parts[1])
    if found is None:
        return None
    return found.joinpath(*rel.parts[2:])


def resolve_skill_argv(argv: list[str] | tuple[str, ...], cwd: Path) -> list[str]:
    """*argv* with its script (``argv[0]``, or ``argv[1]`` after
    ``python``/``python3``) resolved through the skill roots
    (:func:`skill_script`). Only the script position: the guard and the
    grant judged the same words, and no other argument changes meaning."""
    out = list(argv)
    at = 1 if out[:1] in (["python"], ["python3"]) else 0
    if len(out) > at and (target := skill_script(out[at], cwd)) is not None:
        out[at] = str(target)
    return out


def resolve_skill_command(command: str, cwd: Path) -> str:
    """:func:`resolve_skill_argv` for one plain shell command; anything
    else (chains, redirections, expansions) is returned unchanged."""
    from loom.core.harness.scope import simple_argv

    argv = simple_argv(command)
    if argv is None:
        return command
    resolved = resolve_skill_argv(argv, cwd)
    return command if resolved == list(argv) else shlex.join(resolved)
