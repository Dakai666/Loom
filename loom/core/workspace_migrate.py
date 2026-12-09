"""One-time move of Loom Agent's files out of the checkout (#702 S1).

``loom workspace migrate`` (dry run) prints the plan; ``--apply`` copies
everything it will move into a timestamped backup first, then moves each
item into the agent workspace. It never overwrites: if anything already
exists at a destination, it stops before touching any file.

Only what the harness reads by a fixed path moves in this slice. Files an
activity reaches through session-workspace-relative tool paths, grants or
skill ``allows`` (``autonomy/``, local skills, ``news/``, ``outputs/``,
``diary/``, ``reading/``) stay until the slice that teaches approval the
agent workspace and decides run_bash's cwd.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# Moved with any backup siblings (``Agent.md.bak-20261111``, ``loom.toml.bak``).
MOVE_FILES = ("SOUL.md", "Agent.md", "loom.toml", ".env")
MOVE_DIRS = ("_archive", "backups")


@dataclass
class MigrationPlan:
    source: Path
    target: Path
    moves: list[tuple[Path, Path]] = field(default_factory=list)
    conflicts: list[Path] = field(default_factory=list)

    def describe(self) -> str:
        lines = [f"from : {self.source}", f"to   : {self.target}"]
        if not self.moves:
            lines.append("nothing to move")
        for src, dst in self.moves:
            kind = "dir " if src.is_dir() and not src.is_symlink() else "file"
            lines.append(f"  move {kind} {src.relative_to(self.source)}")
        for c in self.conflicts:
            lines.append(f"  CONFLICT: {c} already exists — nothing will be moved")
        return "\n".join(lines)


def plan_migration(source: Path, target: Path) -> MigrationPlan:
    """What ``--apply`` would move from checkout *source* to *target*."""
    source, target = source.resolve(), target.expanduser().resolve()
    plan = MigrationPlan(source, target)
    names: list[str] = []
    for name in MOVE_FILES:
        names.append(name)
        names += sorted(p.name for p in source.glob(f"{name}.bak*"))
    names += MOVE_DIRS
    for name in dict.fromkeys(names):
        src = source / name
        if not (src.exists() or src.is_symlink()):
            continue
        dst = target / name
        plan.moves.append((src, dst))
        if dst.exists() or dst.is_symlink():
            plan.conflicts.append(dst)
    return plan


def _copy(src: Path, dst: Path) -> None:
    if src.is_dir() and not src.is_symlink():
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def apply_migration(plan: MigrationPlan, backup_root: Path) -> Path:
    """Back up every item, then move it. Returns the backup directory.

    Raises ``FileExistsError`` (before touching anything) on a conflict.
    """
    if plan.conflicts:
        raise FileExistsError(", ".join(str(c) for c in plan.conflicts))
    backup = backup_root / f"workspace-migrate-{datetime.now():%Y%m%d-%H%M%S}"
    backup.mkdir(parents=True)
    for src, _ in plan.moves:
        _copy(src, backup / src.name)
    plan.target.mkdir(parents=True, exist_ok=True)
    for src, dst in plan.moves:
        shutil.move(str(src), str(dst))
    return backup
