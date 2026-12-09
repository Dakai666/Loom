"""One-time move of Loom Agent's files out of the checkout (#702 S1, S1b).

``loom workspace migrate`` (dry run) prints the plan; ``--apply`` copies
everything it will move into a timestamped backup first, then moves each
item into the agent workspace. It never overwrites: if anything already
exists at a destination, it stops before touching any file. It refuses to
apply while Loom (a daemon or a ``loom chat``) is still running.

A move is a move: after ``--apply`` nothing it moved is left at the old
place, so nothing (recall over her journal, a daemon started from the
checkout) can read a second copy.

S1 moved what the harness reads by a fixed path (identity, config, keys).
S1b moves her life: ``autonomy/`` (schedules, rhythm, room, weave, journal,
dreams, proposals), the local skills (the ``skills/*`` git does not track),
her own personalities, ``news/``, ``outputs/``, ``diary/`` and ``reading/``.
Her life turns now run at home, so the relative paths in her schedules,
rhythm and skills keep working as written. The plan also lists the lines
that would not: absolute paths into the old checkout locations (``--apply``
rewrites them to home) and relative paths that only the checkout has
(listed for a human to look at).

``loom workspace verify`` checks the result (:func:`verify`).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

# Moved with any backup siblings (``Agent.md.bak-20261111``, ``loom.toml.bak``).
MOVE_FILES = ("SOUL.md", "Agent.md", "loom.toml", ".env")
MOVE_DIRS = ("_archive", "backups")
# S1b: her life. Whole directories.
LIFE_DIRS = ("news", "outputs", "diary", "reading")
# Directories whose untracked entries move one by one; the tracked
# ``*.example*`` templates (and, for skills, the shipped skills) stay.
AUTONOMY_DIRS = ("autonomy", "autonomy/circadian")
# Never moved, whatever the plan finds: code, databases, throwaway files.
NEVER = frozenset({"loom", "tests", "scripts", "mcp_servers", "dist", "tmp", "doc", "docs",
                   "examples", "assets", ".git", "venv", ".venv", "venv-tts"})
_DB = re.compile(r"\.(db|sqlite3?)(-wal|-shm)?$")
# Files whose references the plan checks (relative to the target).
REFERENCE_FILES = ("autonomy/schedules.toml", "autonomy/circadian/rhythm.toml",
                   "autonomy/circadian/room.toml")
_REL_TOKEN = re.compile(r"(?<![\w/.~$-])([A-Za-z0-9_][\w.-]*/[\w./-]*[\w-])")


@dataclass
class Rewrite:
    file: Path          # where the file will be after the move
    line: int
    old: str
    new: str | None     # None: a human must look


@dataclass
class MigrationPlan:
    source: Path
    target: Path
    moves: list[tuple[Path, Path]] = field(default_factory=list)
    conflicts: list[Path] = field(default_factory=list)
    rewrites: list[Rewrite] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def describe(self) -> str:
        lines = [f"from : {self.source}", f"to   : {self.target}"]
        if not self.moves:
            lines.append("nothing to move")
        for src, dst in self.moves:
            kind = "dir " if src.is_dir() and not src.is_symlink() else "file"
            lines.append(f"  move {kind} {src.relative_to(self.source)}")
        for c in self.conflicts:
            lines.append(f"  CONFLICT: {c} already exists — nothing will be moved")
        auto = [r for r in self.rewrites if r.new is not None]
        manual = [r for r in self.rewrites if r.new is None]
        if auto:
            lines.append("rewrite (absolute paths into the old checkout locations; backed up first):")
            for r in auto:
                lines.append(f"  {r.file.relative_to(self.target)}:{r.line}  {r.old}  →  {r.new}")
        if manual:
            lines.append("check by hand (relative paths a life turn at home will not find):")
            for r in manual:
                lines.append(f"  {r.file.relative_to(self.target)}:{r.line}  {r.old}")
        lines += [f"note: {n}" for n in self.notes]
        return "\n".join(lines)


def _tracked(source: Path, rel: str) -> set[str] | None:
    """Names directly under *rel* that git tracks, or None when *source* is
    not a git checkout (then nothing under it is moved: the plan cannot
    tell shipped files from hers)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(source), "ls-files", "-z", "--", rel],
            capture_output=True, check=True, timeout=30,
        ).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    prefix = rel.rstrip("/") + "/"
    return {p[len(prefix):].split("/", 1)[0] for p in out.split("\0") if p.startswith(prefix)}


def _candidates(source: Path) -> tuple[list[str], list[str]]:
    """Paths (relative to *source*) the plan moves, and notes."""
    notes: list[str] = []
    names: list[str] = []
    for name in MOVE_FILES:
        names.append(name)
        names += sorted(p.name for p in source.glob(f"{name}.bak*"))
    names += MOVE_DIRS
    for rel in AUTONOMY_DIRS:
        base = source / rel
        if not base.is_dir():
            continue
        tracked = _tracked(source, rel)
        for child in sorted(base.iterdir()):
            sub = f"{rel}/{child.name}"
            if (sub in AUTONOMY_DIRS or ".example" in child.name or child.name == "__pycache__"
                    or child.name.startswith(".")):  # .DS_Store and the like
                continue
            if tracked is not None and child.name in tracked and not child.is_dir():
                continue
            names.append(sub)
    for rel in ("skills", "personalities"):
        base = source / rel
        if not base.is_dir():
            continue
        tracked = _tracked(source, rel)
        if tracked is None:
            notes.append(f"{rel}/: not a git checkout, cannot tell shipped from local; left in place")
            continue
        for child in sorted(base.iterdir()):
            if child.name in tracked or child.name.startswith(".") or child.name == "__pycache__":
                continue
            names.append(f"{rel}/{child.name}")
    names += LIFE_DIRS
    out = [n for n in dict.fromkeys(names)
           if n.split("/", 1)[0] not in NEVER and not _DB.search(n)]
    return out, notes


def _references(plan: MigrationPlan, moved: set[str]) -> list[Rewrite]:
    """Lines in her schedules, rhythm, room and local SKILL.md files that a
    life turn at home would read wrongly after the move."""
    src_abs = str(plan.source)
    home_tilde = str(Path.home())
    src_tilde = "~/" + str(plan.source.relative_to(Path.home())) if plan.source.is_relative_to(
        Path.home()) else None
    found: list[Rewrite] = []
    files: list[tuple[Path, Path]] = []  # (read from, report as)
    for rel in REFERENCE_FILES:
        files.append((rel, plan.target / rel))
    for src, dst in plan.moves:
        r = src.relative_to(plan.source).as_posix()
        if r.startswith("skills/") and (src / "SKILL.md").is_file():
            files.append((f"{r}/SKILL.md", dst / "SKILL.md"))
    for rel, report_as in files:
        # Before --apply the file is still at the source (or already at
        # the target when it moved in S1 or by hand).
        path = plan.source / rel if (plan.source / rel).is_file() else plan.target / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for prefix in filter(None, (src_abs, src_tilde)):
                for m in re.finditer(re.escape(prefix) + r"/([\w./-]+)", line):
                    first = m.group(1).split("/", 1)[0]
                    sub = m.group(1)
                    if any(sub == mv or sub.startswith(mv + "/") for mv in moved):
                        new_root = str(plan.target) if prefix == src_abs else (
                            "~/" + str(plan.target.relative_to(home_tilde))
                            if plan.target.is_relative_to(home_tilde) else str(plan.target))
                        found.append(Rewrite(report_as, n, m.group(0), f"{new_root}/{sub}"))
                    elif first not in moved:
                        pass  # the checkout's own code; an absolute path still reaches it
            for m in _REL_TOKEN.finditer(line):
                token = m.group(1)
                first = token.split("/", 1)[0]
                if first in ("skills", ".", "..") or "://" in line[max(0, m.start() - 3):m.start()]:
                    continue  # skills/<name>/… resolves through the skill roots
                if any(token == mv or token.startswith(mv + "/") or mv.startswith(token + "/")
                       for mv in moved):
                    continue
                if (plan.source / first).exists() and not (plan.target / first).exists():
                    found.append(Rewrite(report_as, n, token, None))
    return found


def plan_migration(source: Path, target: Path) -> MigrationPlan:
    """What ``--apply`` would move from checkout *source* to *target*."""
    source, target = source.resolve(), target.expanduser().resolve()
    plan = MigrationPlan(source, target)
    names, plan.notes = _candidates(source)
    for name in names:
        src = source / name
        if not (src.exists() or src.is_symlink()):
            continue
        dst = target / name
        plan.moves.append((src, dst))
        if dst.exists() or dst.is_symlink():
            plan.conflicts.append(dst)
    moved = {src.relative_to(source).as_posix() for src, _ in plan.moves}
    # What moved in S1 or earlier runs: a reference to it is home now too.
    moved |= {n for n in names if (target / n).exists()}
    plan.rewrites = _references(plan, moved)
    return plan


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir() and not src.is_symlink():
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def running_loom() -> list[str]:
    """Command lines of running Loom processes (a daemon, ``loom chat``),
    other than this one and its parents."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True,
                             check=True, timeout=10, text=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows: dict[int, tuple[int, str]] = {}
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            rows[int(parts[0])] = (int(parts[1]), parts[2])
    mine: set[int] = set()
    pid = os.getpid()
    while pid in rows and pid not in mine:
        mine.add(pid)
        pid = rows[pid][0]
    pattern = re.compile(r"(?:^|[\s/])loom\s+(?:chat|discord|autonomy)\b"
                         r"|loom\.platform\.(?:cli\.main|discord)")
    return [cmd for p, (_, cmd) in sorted(rows.items())
            if p not in mine and pattern.search(cmd)]


def _skill_modules(skill_dir: Path) -> list[Path]:
    return sorted(p for p in skill_dir.glob("*.py") if p.is_file())


def apply_migration(plan: MigrationPlan, backup_root: Path) -> Path:
    """Back up every item, carry the local skills' trust, move, then rewrite
    the absolute references. Returns the backup directory.

    Raises ``FileExistsError`` (before touching anything) on a conflict.
    """
    from loom.core.harness.skill_checks import carry_trust

    if plan.conflicts:
        raise FileExistsError(", ".join(str(c) for c in plan.conflicts))
    backup = backup_root / f"workspace-migrate-{datetime.now():%Y%m%d-%H%M%S}"
    backup.mkdir(parents=True)
    for src, _ in plan.moves:
        _copy(src, backup / src.relative_to(plan.source))
    for rewrite in {r.file for r in plan.rewrites if r.new is not None}:
        rel = rewrite.relative_to(plan.target)
        if not (backup / rel).exists() and rewrite.is_file():
            _copy(rewrite, backup / rel)  # a file that moved before this run
    plan.target.mkdir(parents=True, exist_ok=True)
    for src, dst in plan.moves:
        if src.relative_to(plan.source).parts[0] == "skills" and src.is_dir():
            # #702 S1: trust records are keyed by location; DK's trust in
            # a skill's checks follows it home.
            for module in _skill_modules(src):
                carry_trust(module, dst / module.name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
    by_file: dict[Path, list[Rewrite]] = {}
    for r in plan.rewrites:
        if r.new is not None:
            by_file.setdefault(r.file, []).append(r)
    for path, rewrites in by_file.items():
        text = path.read_text(encoding="utf-8")
        for r in rewrites:
            text = text.replace(r.old, r.new)
        path.write_text(text, encoding="utf-8")
    return backup


# ---------------------------------------------------------------------------
# verify (``loom workspace verify``)
# ---------------------------------------------------------------------------

KEY_FILES = ("SOUL.md", "Agent.md", "loom.toml", ".env", "autonomy/schedules.toml",
             "autonomy/circadian/rhythm.toml", "autonomy/circadian/journal")
_DATE_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})(.*)\.md$")


@dataclass
class Check:
    level: str   # "ok" | "warn" | "fail"
    what: str


def verify(source: Path, target: Path, loom_home: Path | None = None) -> list[Check]:
    """The state after a move: key files at home, nothing left behind at
    the old place, the journal in one place with continuous unique dates,
    the pursuits and databases where they were, the identity files intact,
    and every local skill's checks still trusted."""
    from loom.core.harness.skill_checks import _compute_file_hash, _trust_record

    source, target = source.resolve(), target.expanduser().resolve()
    loom_home = loom_home or Path.home() / ".loom"
    checks: list[Check] = []
    for rel in KEY_FILES:
        p = target / rel
        checks.append(Check("ok" if p.exists() else "fail",
                            f"{'present' if p.exists() else 'missing'} at home: {rel}"))
    left = plan_migration(source, target)
    if left.moves:
        for src, _ in left.moves:
            checks.append(Check("fail", f"left at the old place: {src}"))
    else:
        checks.append(Check("ok", f"nothing left to move in {source}"))
    journal = target / "autonomy/circadian/journal"
    dates: list[date] = []
    if journal.is_dir():
        for p in sorted(journal.iterdir()):
            m = _DATE_FILE.match(p.name)
            if not m:
                continue
            if m.group(2):
                checks.append(Check("fail", f"journal: a second file for {m.group(1)}: {p.name}"))
                continue
            try:
                dates.append(date.fromisoformat(m.group(1)))
            except ValueError:
                checks.append(Check("warn", f"journal: not a date: {p.name}"))
        if dates:
            have = set(dates)
            gaps = [d for d in (min(dates) + timedelta(days=i)
                                for i in range((max(dates) - min(dates)).days + 1)) if d not in have]
            checks.append(Check("ok", f"journal: {len(dates)} day(s), {min(dates)} … {max(dates)}"))
            if gaps:
                shown = ", ".join(str(d) for d in gaps[:10]) + (" …" if len(gaps) > 10 else "")
                checks.append(Check("warn", f"journal: {len(gaps)} day(s) without an entry: {shown}"))
    old_journal = source / "autonomy/circadian/journal"
    if old_journal.exists():
        checks.append(Check("fail", f"journal still at the old place: {old_journal}"))
    for name, kind in (("pursuits", "dir"), ("memory.db", "file")):
        p = loom_home / name
        checks.append(Check("ok" if p.exists() else "fail",
                            f"{'present' if p.exists() else 'missing'}: {p}"))
    for name in ("SOUL.md", "Agent.md"):
        p = target / name
        example = source / f"{name}.example"
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # reported missing above
        if not text.strip():
            checks.append(Check("fail", f"{name} at home is empty"))
        elif example.is_file() and text == example.read_text(encoding="utf-8", errors="replace"):
            checks.append(Check("fail", f"{name} at home is the shipped template, not hers"))
        else:
            checks.append(Check("ok", f"{name} at home is hers"))
    skills = target / "skills"
    if skills.is_dir():
        for skill in sorted(d for d in skills.iterdir() if (d / "SKILL.md").is_file()):
            for module in _skill_modules(skill):
                record = _trust_record(module)
                if record is None:
                    continue  # never loaded as a check: nothing to keep
                ok = record.read_text().strip() == _compute_file_hash(module)
                checks.append(Check("ok" if ok else "fail",
                                    f"skill trust {'kept' if ok else 'BROKEN'}: "
                                    f"{skill.name}/{module.name}"))
    return checks
