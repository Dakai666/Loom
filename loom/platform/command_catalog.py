"""Shared command catalog helpers for CLI, TUI, and Discord surfaces."""

from __future__ import annotations

from pathlib import Path


def discover_personality_names(personalities_dir: str | Path | None = None) -> list[str]:
    """Return available personality names from a directory of ``*.md`` files
    (default: Loom Agent's ``<home>/personalities`` and the checkout's
    shipped presets, not the launch cwd; #702 S1b)."""
    from loom.core.agent_workspace import agent_workspace, repo_root

    roots = ([Path(personalities_dir)] if personalities_dir
             else [agent_workspace() / "personalities", repo_root() / "personalities"])
    return sorted({p.stem.lower() for root in roots if root.exists()
                   for p in root.glob("*.md") if p.is_file()})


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
