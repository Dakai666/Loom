"""Shared command catalog helpers for CLI, TUI, and Discord surfaces."""

from __future__ import annotations

from pathlib import Path


def discover_personality_names(personalities_dir: str | Path | None = None) -> list[str]:
    """Return available personality names from a directory of ``*.md`` files
    (default: the checkout's ``personalities/``, not the launch cwd)."""
    from loom.core.agent_workspace import repo_root

    root = Path(personalities_dir) if personalities_dir else repo_root() / "personalities"
    if not root.exists():
        return []
    return sorted({p.stem.lower() for p in root.glob("*.md") if p.is_file()})


def personality_slash_commands(
    personalities_dir: str | Path | None = None,
) -> list[str]:
    """Return slash-command completions for runtime personality switching."""
    return [
        "/personality",
        "/personality off",
        *[
            f"/personality {name}"
            for name in discover_personality_names(personalities_dir)
        ],
    ]


def personality_command_entries(
    personalities_dir: str | Path | None = None,
) -> list[tuple[str, str]]:
    """Return CLI completer entries for personality commands."""
    return [
        ("/personality", "show active persona + available list"),
        ("/personality off", "clear active persona"),
        *[
            (f"/personality {name}", f"switch persona -> {name}")
            for name in discover_personality_names(personalities_dir)
        ],
    ]
