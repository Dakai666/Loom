"""#702 S1 — Loom Agent's workspace is separate from the code and the cwd.

Everything runs in a fake HOME, a fake Loom checkout and a fake launch cwd
that holds decoy SOUL.md / loom.toml / .env files a project might carry.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from click.testing import CliRunner

import loom.core.agent_workspace as aw
from loom.core.harness import skill_checks
from loom.core.harness.paths import resolve_workspace_path
from loom.core.harness.skill_checks import (
    SkillCheckManager, carry_trust,
)

CHECKS = "def guard(call):\n    return True\n"


def _sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _changes(skill_dir: Path) -> list:
    """Load the skill's check (it never blocks, #740); return logged changes."""
    changes: list = []
    assert callable(SkillCheckManager.resolve_callable(skill_dir, "checks.guard", changes.append))
    return changes


def _skill(root: Path, name: str, desc: str, checks: str | None = None) -> Path:
    d = root / "skills" / name
    d.mkdir(parents=True)
    front = f"---\nname: {name}\ndescription: {desc}\n"
    if checks is not None:
        front += "precondition_checks:\n  - ref: checks.guard\n"
        (d / "checks.py").write_text(checks, encoding="utf-8")
    (d / "SKILL.md").write_text(front + "---\nbody\n", encoding="utf-8")
    return d


@pytest.fixture
def world(tmp_path, monkeypatch):
    """HOME, the default agent workspace in it, a checkout, a project cwd."""
    home = tmp_path / "home"
    ws = home / ".loom" / "workspace"
    repo = tmp_path / "repo"
    project = tmp_path / "project"
    for d in (ws, repo, project):
        d.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("LOOM_WORKSPACE", raising=False)
    monkeypatch.setattr(aw, "repo_root", lambda: repo)
    monkeypatch.chdir(project)

    (ws / "SOUL.md").write_text("I am the workspace soul", encoding="utf-8")
    (ws / "Agent.md").write_text("workspace agent rules", encoding="utf-8")
    (ws / "loom.toml").write_text(
        '[identity]\nsoul = "SOUL.md"\nagent = "Agent.md"\n'
        '[timezone]\nuser = "Asia/Taipei"\n', encoding="utf-8")
    (ws / ".env").write_text("BRAVE_SEARCH_KEY=from-workspace\n", encoding="utf-8")
    # Decoys a target project may carry: none of them may be read.
    (project / "SOUL.md").write_text("PROJECT SOUL", encoding="utf-8")
    (project / "loom.toml").write_text('[identity]\nsoul = "SOUL.md"\n', encoding="utf-8")
    (project / ".env").write_text("BRAVE_SEARCH_KEY=from-project\n", encoding="utf-8")
    return home, ws, repo, project


def test_default_location_and_override(world, tmp_path, monkeypatch):
    home, ws, *_ = world
    assert aw.agent_workspace() == ws.resolve()
    monkeypatch.setenv("LOOM_WORKSPACE", str(tmp_path / "elsewhere"))
    assert aw.agent_workspace() == (tmp_path / "elsewhere").resolve()


def test_config_env_identity_come_from_workspace_not_cwd(world):
    from loom.core.cognition.prompt_stack import PromptStack
    from loom.core.config import load_loom_config
    from loom.core.session_support import _load_env
    from loom.core import timezone as tz

    cfg = load_loom_config()
    assert cfg["identity"]["agent"] == "Agent.md"
    assert _load_env()["BRAVE_SEARCH_KEY"] == "from-workspace"
    assert tz._load_timezone_config() == {"user": "Asia/Taipei"}
    text = PromptStack.from_config(cfg).load()
    assert "I am the workspace soul" in text and "workspace agent rules" in text
    assert "PROJECT SOUL" not in text


def test_personalities_resolve_in_checkout(world):
    from loom.core.cognition.prompt_stack import PromptStack

    _, ws, repo, _ = world
    (repo / "personalities").mkdir()
    (repo / "personalities" / "calm.md").write_text("calm lens", encoding="utf-8")
    stack = PromptStack.from_config(
        {"identity": {"personality": "personalities/calm.md"}})
    assert "calm lens" in stack.load()
    assert stack.available_personalities() == ["calm"]


def test_skill_roots_priority(world):
    home, ws, repo, project = world
    assert aw.skill_roots() == [
        (ws / "skills").resolve(), (repo / "skills").resolve(),
        (home / ".loom" / "skills").resolve(),
    ]


async def test_session_from_another_cwd_finds_self_and_skills(world, monkeypatch):
    """The real entry point: a LoomSession started in a project dir."""
    from loom.core import session as core_session
    from loom.core.session import LoomSession

    home, ws, repo, project = world
    _skill(ws, "mine", "her own skill")
    _skill(repo, "shipped", "tracked skill")
    _skill(repo, "mine", "SHADOWED repo copy")
    _skill(project, "projectskill", "a project's own skills dir is not hers")

    monkeypatch.setattr(core_session, "build_embedding_provider", lambda *a: None)
    router = MagicMock()
    router.get_provider.return_value.native_context_window.return_value = 128_000
    router.chat = AsyncMock()
    monkeypatch.setattr(core_session, "build_router", lambda *a, **k: router)
    session = LoomSession(model="gpt-test", db_path=str(home / "mem.db"))
    await session.start()
    try:
        assert session.workspace == project.resolve()
        system = session.messages[0]["content"]
        assert "I am the workspace soul" in system and "PROJECT SOUL" not in system
        assert str(ws.resolve()) in system  # she is told where her files are
        assert "her own skill" in system and "tracked skill" in system
        assert "SHADOWED" not in system and "a project's own" not in system
    finally:
        await session.stop()


def test_file_tools_reach_agent_workspace_by_absolute_path(world):
    _, ws, _, project = world
    target = ws / "Agent.md"
    assert resolve_workspace_path(str(target), project) == target.resolve()
    # Relative paths still mean the session workspace; elsewhere is rerouted.
    assert resolve_workspace_path("Agent.md", project) == (project / "Agent.md").resolve()
    assert resolve_workspace_path("/etc/passwd", project).is_relative_to(project.resolve())


# ---------------------------------------------------------------------------
# Skill trust records survive the workspace / checkout moving
# ---------------------------------------------------------------------------


def test_trust_survives_workspace_relocation(world, tmp_path, monkeypatch):
    _, ws, _, _ = world
    d = _skill(ws, "pet", "cat", CHECKS)
    SkillCheckManager.resolve_callable(d, "checks.guard")  # records trust
    moved = tmp_path / "new-home" / "workspace"
    moved.parent.mkdir()
    ws.rename(moved)
    monkeypatch.setenv("LOOM_WORKSPACE", str(moved))
    nd = moved / "skills" / "pet"
    assert _changes(nd) == []  # still trusted where it now lives
    (nd / "checks.py").write_text(CHECKS + "# tampered\n", encoding="utf-8")
    [change] = _changes(nd)  # the old record still applies: logged, not blocked
    assert change.old_hash == _sha(CHECKS)


def test_absolute_path_record_from_before_702_migrates(world):
    _, ws, _, _ = world
    d = _skill(ws, "pet", "cat", CHECKS)
    module = d / "checks.py"
    old = skill_checks._absolute_record_path(module)
    old.parent.mkdir(parents=True)
    old.write_text(skill_checks._compute_file_hash(module))
    module.write_text(CHECKS + "# changed\n", encoding="utf-8")
    [change] = _changes(d)  # the #700-era record is honoured
    assert change.old_hash == _sha(CHECKS)
    assert skill_checks._record_path(module).is_file()  # written at the new key
    assert _changes(d) == []


def test_same_name_in_other_root_keeps_own_record(world):
    _, ws, repo, _ = world
    a = _skill(ws, "pet", "cat", CHECKS)
    b = _skill(repo, "pet", "cat", CHECKS + "# other\n")
    SkillCheckManager.resolve_callable(a, "checks.guard")
    assert callable(SkillCheckManager.resolve_callable(b, "checks.guard"))
    assert skill_checks._record_path(a / "checks.py") != skill_checks._record_path(b / "checks.py")


def test_carry_trust_across_roots(world):
    _, ws, repo, _ = world
    src = _skill(repo, "pet", "cat", CHECKS)
    SkillCheckManager.resolve_callable(src, "checks.guard")
    dst = ws / "skills" / "pet"
    dst.parent.mkdir(parents=True)
    src.rename(dst)
    assert not skill_checks._record_path(dst / "checks.py").is_file()
    assert carry_trust(src / "checks.py", dst / "checks.py") is True
    assert carry_trust(repo / "skills/none/checks.py", dst / "x.py") is False
    assert _changes(dst) == []  # the carried record matches
    (dst / "checks.py").write_text(CHECKS + "# tampered\n", encoding="utf-8")
    [change] = _changes(dst)
    assert change.old_hash == _sha(CHECKS)


# ---------------------------------------------------------------------------
# loom workspace migrate
# ---------------------------------------------------------------------------


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("LOOM_WORKSPACE", raising=False)
    monkeypatch.setattr(aw, "repo_root", lambda: repo)
    import loom.core.workspace_migrate as wm
    monkeypatch.setattr(wm, "running_loom", lambda: [])  # the live Loom is not this test's
    for name in ("SOUL.md", "Agent.md", "Agent.md.bak-20261111", "loom.toml",
                 "loom.toml.bak", ".env"):
        (repo / name).write_text(f"content of {name}", encoding="utf-8")
    (repo / ".env").chmod(0o600)
    for d in ("_archive/old", "backups", "autonomy/circadian/journal",
              "skills/pet-cat", "news/current", "outputs"):
        (repo / d).mkdir(parents=True)
    (repo / "_archive/old/x.md").write_text("x", encoding="utf-8")
    (repo / "backups/loom.toml.20261101").write_text("b", encoding="utf-8")
    (repo / "autonomy/schedules.toml").write_text("s", encoding="utf-8")
    for d in ("loom/core", "tmp"):
        (repo / d).mkdir(parents=True)
    (repo / "loom/core/x.py").write_text("code", encoding="utf-8")
    (repo / "tmp/download.json").write_text("{}", encoding="utf-8")
    (repo / "memory.db").write_text("db", encoding="utf-8")
    return home, repo


# S1 identity/config/keys, then S1b her life (#702).
MOVED = ["SOUL.md", "Agent.md", "Agent.md.bak-20261111", "loom.toml", "loom.toml.bak",
         ".env", "_archive", "backups", "autonomy/schedules.toml",
         "autonomy/circadian/journal", "news", "outputs"]
# Code, throwaway downloads, databases; and skills/ when the checkout is
# not a git repository (shipped cannot be told from local).
STAYS = ["loom/core/x.py", "tmp/download.json", "memory.db", "skills/pet-cat"]


def _migrate(*args):
    from loom.platform.cli.main import cli

    return CliRunner().invoke(cli, ["workspace", "migrate", *args])


def test_migrate_dry_run_lists_and_touches_nothing(checkout):
    home, repo = checkout
    r = _migrate()
    assert r.exit_code == 0, r.output
    for name in MOVED:
        assert f" {name}" in r.output
        assert (repo / name).exists()
    for name in STAYS:
        assert f"move file {name}" not in r.output and f"move dir  {name}" not in r.output
    assert not (home / ".loom").exists()
    assert "dry run" in r.output


def test_migrate_apply_backs_up_then_moves(checkout):
    home, repo = checkout
    ws = home / ".loom" / "workspace"
    r = _migrate("--apply")
    assert r.exit_code == 0, r.output
    for name in MOVED:
        assert not (repo / name).exists()
        assert (ws / name).exists()
    for name in STAYS:
        assert (repo / name).exists()
    assert (ws / "SOUL.md").read_text() == "content of SOUL.md"
    assert (ws / "_archive/old/x.md").read_text() == "x"
    assert (ws / ".env").stat().st_mode & 0o777 == 0o600
    backups = list((home / ".loom" / "backups").glob("workspace-migrate-*"))
    assert len(backups) == 1
    assert sorted(p.name for p in backups[0].iterdir()) == sorted({n.split("/")[0] for n in MOVED})
    # Idempotent: a second run has nothing left to move.
    again = _migrate("--apply")
    assert again.exit_code == 0 and "nothing to move" in again.output


def test_migrate_refuses_to_overwrite(checkout):
    home, repo = checkout
    ws = home / ".loom" / "workspace"
    ws.mkdir(parents=True)
    (ws / "SOUL.md").write_text("already here", encoding="utf-8")
    r = _migrate("--apply")
    assert r.exit_code == 1
    assert "CONFLICT" in r.output
    assert (ws / "SOUL.md").read_text() == "already here"
    for name in MOVED:
        assert (repo / name).exists()  # nothing moved
    assert not (home / ".loom" / "backups").exists()


def test_after_migrate_loom_reads_moved_config(checkout, tmp_path, monkeypatch):
    from loom.core.config import load_loom_config

    home, repo = checkout
    (repo / "loom.toml").write_text('[identity]\nsoul = "SOUL.md"\n', encoding="utf-8")
    assert _migrate("--apply").exit_code == 0
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert load_loom_config() == {"identity": {"soul": "SOUL.md"}}


def test_workspace_path_command(checkout):
    from loom.platform.cli.main import cli

    home, _ = checkout
    r = CliRunner().invoke(cli, ["workspace", "path"])
    assert r.output.strip() == str((home / ".loom" / "workspace").resolve())


def test_sandbox_denies_reading_agent_env_from_any_cwd(world):
    from loom.core.security.sandbox_runtime import SandboxSettings

    _, ws, _, project = world
    deny = SandboxSettings(deny_read=[".env"]).to_srt_json(project)["filesystem"]["denyRead"]
    assert str(ws.resolve() / ".env") in deny
