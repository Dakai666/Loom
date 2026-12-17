"""#702 S1b — Loom Agent's life runs at home.

Contract, in DK's words: "in her own home she may use bash freely; touching
code or anything outside it is stopped." Her life turns (chime, autonomy)
run at home; her schedules, rhythm, room, journal and local skills are read
from home whatever the launch cwd; ``loom workspace migrate`` moves (never
copies) her life there and carries DK's trust in her skills' checks.

Everything runs in temporary directories: a home (``LOOM_WORKSPACE``) beside
a session workspace that stands for the Loom checkout or a project.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

import loom.core.agent_workspace as aw
from loom.core.harness import skill_checks
from loom.core.harness.middleware import ToolCall
from loom.core.harness.permissions import ToolCapability, TrustLevel
from loom.core.harness.skill_checks import SkillCheckManager
from tests.test_approval_classifier_690_s6 import Env, _no_network, _skipped, ledger  # noqa: F401

CHECKS = "def guard(call):\n    return True\n"


@pytest.fixture
def home(home_dir):
    """Her home with the files her daily life touches."""
    for d in ("autonomy/circadian/journal", "news/current", "outputs/self_check", "notes",
              "skills/pet-cat", "diary"):
        (home_dir / d).mkdir(parents=True)
    (home_dir / "SOUL.md").write_text("I am Loom", encoding="utf-8")
    (home_dir / "loom.toml").write_text("[identity]\n", encoding="utf-8")
    (home_dir / ".env").write_text("OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz\n")
    (home_dir / "autonomy/schedules.toml").write_text("[[schedules]]\n", encoding="utf-8")
    (home_dir / "autonomy/circadian/journal/2026-12-08.md").write_text("# day\n")
    (home_dir / "notes/today.md").write_text("今天下雨。\n", encoding="utf-8")
    pet = home_dir / "skills/pet-cat"
    (pet / "SKILL.md").write_text(
        "---\nname: pet-cat\ndescription: cat\nprecondition_checks:\n  - ref: checks.guard\n"
        "allows:\n  exec:\n    - python3 skills/pet-cat/pet.py status\n---\nbody\n",
        encoding="utf-8")
    (pet / "checks.py").write_text(CHECKS, encoding="utf-8")
    (pet / "pet.py").write_text("import sys\nprint('meow', *sys.argv[1:])\n", encoding="utf-8")
    return home_dir


@pytest.fixture
def loom_dir(tmp_path, monkeypatch):
    """A fake ``~/.loom`` with the databases and tokens next to her home."""
    d = tmp_path / "dot-loom"
    d.mkdir()
    (d / "memory.db").write_text("db")
    (d / "chatgpt-auth.json").write_text("{}")
    return d


# ---------------------------------------------------------------------------
# Home shell: allowed unattended
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    "mkdir -p news/current/2026-12-09",
    "echo 喵吉睡了 > notes/cat.md",
    "echo more >> notes/today.md",
    "cp notes/today.md diary/2026-12-09.md",
    "mv notes/today.md notes/yesterday.md",
    "rm notes/today.md",
    "touch outputs/self_check/marker.md",
    "cat notes/today.md | tee notes/copy.md",
    "mkdir -p notes/x && echo hi > notes/x/a.md",
])
async def test_home_bash_runs_unattended(home, tmp_path, ledger, command):
    env = Env(tmp_path, ledger)
    r = await env.run("run_bash", {"command": command}, origin="chime")
    assert r.success, r.error
    assert len(env.ran) == 1 and env.model.requests == [] and env.confirm.await_count == 0


async def test_home_bash_by_absolute_path_from_a_project_turn(home, tmp_path, ledger):
    """An attended turn in a project reaches home by absolute path."""
    env = Env(tmp_path, ledger)
    r = await env.run("run_bash", {"command": f"echo hi > {home}/notes/from-project.md"},
                      origin="chime")
    assert r.success, r.error


# ---------------------------------------------------------------------------
# Still stopped: code, ~/.loom, outside, what guards her
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    # The session workspace stands for the checkout: code is not home.
    "rm {ws}/loom.py",
    "echo x > {ws}/loom.py",
    "cd {ws} && rm loom.py",
    "cp notes/today.md {ws}/notes.md",
    # ~/.loom databases and tokens sit beside home, not in it.
    "cp {dot}/memory.db notes/",
    "echo x > {dot}/chatgpt-auth.json",
    "rm {dot}/memory.db",
    "cat {dot}/memory.db",
    # Elsewhere.
    "echo x > /tmp/loom-702-s1b.txt",
    "rm -rf ..",
])
async def test_outside_home_follows_the_existing_rules(home, loom_dir, tmp_path, ledger, command):
    env = Env(tmp_path, ledger)
    (env.ws / "loom.py").write_text("code")
    r = await env.run("run_bash", {"command": command.format(ws=env.ws, dot=loom_dir)},
                      origin="chime")
    assert _skipped(r, env), r.error
    assert (env.ws / "loom.py").read_text() == "code"
    assert (loom_dir / "memory.db").read_text() == "db"


@pytest.mark.parametrize("command", [
    "echo x > loom.toml",              # policy
    "echo x > autonomy/schedules.toml",
    "rm autonomy/schedules.toml",
    "mv autonomy autonomy-old",        # a directory holding policy
    "echo x > SOUL.md",                # control
    "rm SOUL.md",
    "echo x > skills/pet-cat/checks.py",   # a skill's guard
    "echo x > skills/pet-cat/pet.py",      # a skill's code (exec grants run it)
    "rm -r skills/pet-cat",
    "cp notes/today.md skills/pet-cat/SKILL.md",
    "rm -rf .",                         # home itself
    "python3 notes/run.py",             # code she could have written herself
    "sh notes/run.sh",
    "ln -s /etc notes/etc",
])
async def test_what_guards_her_is_not_home_bash(home, tmp_path, ledger, command):
    env = Env(tmp_path, ledger)
    (home / "notes/run.py").write_text("print(1)")
    (home / "notes/run.sh").write_text("echo 1")
    r = await env.run("run_bash", {"command": command}, origin="chime")
    assert _skipped(r, env), r.error
    assert (home / "loom.toml").read_text() == "[identity]\n"
    assert (home / "skills/pet-cat/checks.py").read_text() == CHECKS


@pytest.mark.parametrize("command", [
    "cat .env",
    "cp .env notes/env.md",
    "mv .env notes/x",
    "head -1 .env",
    "grep -r KEY .",
    "cat notes/*",       # a glob that could match .env-like content elsewhere
])
async def test_home_env_stays_unreadable(home, tmp_path, ledger, command):
    env = Env(tmp_path, ledger)
    (home / "notes/leak.md").write_text("OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz\n")
    r = await env.run("run_bash", {"command": command}, origin="chime")
    assert _skipped(r, env), r.error


def test_sandbox_denies_home_env_and_lets_her_write_home(home):
    from loom.core.security.sandbox_runtime import SandboxSettings

    fs = SandboxSettings(allow_write=["."], deny_read=[".env"]).to_srt_json(
        workspace=Path("/repo"))["filesystem"]
    assert str(home / ".env") in fs["denyRead"]
    assert str(home) in fs["allowWrite"]


# ---------------------------------------------------------------------------
# Life turns run at home; conversations in the session workspace
# ---------------------------------------------------------------------------


def _tool(name, ws):
    from loom.platform.cli.tools import make_filesystem_tools, make_run_bash_tool

    if name == "run_bash":
        return make_run_bash_tool(ws)
    return next(t for t in make_filesystem_tools(ws) if t.name == name)


def _call(tool, args, origin):
    return ToolCall(tool_name=tool.name, args=args, trust_level=TrustLevel.GUARDED,
                    capabilities=tool.capabilities, session_id="t", origin=origin)


@pytest.mark.parametrize("origin,at_home", [("chime", True), ("autonomy", True),
                                            ("discord", False), ("interactive", False),
                                            ("subagent", False)])
async def test_turn_base_by_origin(home, tmp_path, monkeypatch, origin, at_home):
    ws = tmp_path / "project"
    ws.mkdir()
    monkeypatch.chdir(ws)
    bash = _tool("run_bash", ws)
    r = await bash.executor(_call(bash, {"command": "pwd"}, origin))
    assert Path(r.output.strip()).resolve() == (home if at_home else ws.resolve())
    write = _tool("write_file", ws)
    assert (await write.executor(_call(write, {"path": "out/x.md", "content": "x"}, origin))).success
    assert (home / "out/x.md").exists() is at_home
    assert (ws / "out/x.md").exists() is not at_home
    read = _tool("read_file", ws)
    r = await read.executor(_call(read, {"path": "notes/today.md"}, origin))
    assert r.success is at_home


async def test_life_turn_still_reaches_the_project_by_absolute_path(home, tmp_path):
    ws = tmp_path / "project"
    ws.mkdir()
    (ws / "README.md").write_text("project readme")
    read = _tool("read_file", ws)
    r = await read.executor(_call(read, {"path": str(ws / "README.md")}, "chime"))
    assert r.success and r.output == "project readme"


async def test_moved_skill_runs_from_a_conversation_in_the_checkout(home, tmp_path, monkeypatch):
    """`python3 skills/pet-cat/pet.py` names the skill wherever it lives:
    DK chatting in Discord (cwd = the checkout) still reaches 喵吉 at home."""
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    bash = _tool("run_bash", repo)
    r = await bash.executor(_call(bash, {"command": "python3 skills/pet-cat/pet.py status"},
                                  "discord"))
    assert r.success and r.output.strip() == "meow status"


def test_skill_paths_resolve_only_in_the_script_position(home, tmp_path):
    cwd = tmp_path / "repo"
    cwd.mkdir()
    pet = str(home / "skills/pet-cat/pet.py")
    assert aw.resolve_skill_command("python3 skills/pet-cat/pet.py status", cwd) == \
        f"python3 {pet} status"
    # Other words, chains and unknown skills are left as written.
    for command in ("cat skills/pet-cat/pet.py", "python3 skills/pet-cat/pet.py status && ls",
                    "python3 skills/none/x.py", "python3 x.py skills/pet-cat/pet.py"):
        assert aw.resolve_skill_command(command, cwd) == command
    # A skill the cwd has itself is not redirected.
    (cwd / "skills/pet-cat").mkdir(parents=True)
    assert aw.resolve_skill_command("python3 skills/pet-cat/pet.py status", cwd) == \
        "python3 skills/pet-cat/pet.py status"


# ---------------------------------------------------------------------------
# Personal content: journal, weave and rhythm at home only
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["autonomy/circadian/journal/2026-12-09.md",
                                  "autonomy/circadian/daily_weave.md",
                                  "autonomy/circadian/rhythm.toml"])
async def test_personal_content_at_home_needs_no_model(home, tmp_path, ledger, path):
    env = Env(tmp_path, ledger)
    r = await env.run("write_file", {"path": path, "content": "x"}, origin="chime")
    assert r.success, r.error and env.model.requests == []


@pytest.mark.parametrize("path", ["autonomy/circadian/journal/2026-12-09.md",
                                  "autonomy/circadian/rhythm.toml"])
async def test_same_names_in_the_project_are_not_personal(home, tmp_path, ledger, path):
    env = Env(tmp_path, ledger)
    r = await env.run("write_file", {"path": str(env.ws / path), "content": "x"}, origin="chime")
    assert not r.success and not env.ran


# ---------------------------------------------------------------------------
# From another cwd: the daemon reads her files at home
# ---------------------------------------------------------------------------


def test_daemon_reads_home_from_any_cwd(home, tmp_path, monkeypatch):
    from loom.autonomy.circadian.journal import journal_path_for
    from loom.autonomy.circadian.rhythm import load_rhythm
    from loom.autonomy.circadian.room import load_room
    from loom.autonomy.circadian.weave import DEFAULT_WEAVE_PATH  # noqa: F401
    from loom.autonomy.daemon import _registry_path
    from loom.autonomy.schedules import load_schedules

    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "autonomy/circadian").mkdir(parents=True)
    (elsewhere / "autonomy/circadian/rhythm.toml").write_text(
        '[[anchors]]\ntime = "09:00"\nname = "decoy"\nmeaning = "x"\n')
    monkeypatch.chdir(elsewhere)
    (home / "autonomy/circadian/rhythm.toml").write_text(
        '[[anchors]]\ntime = "08:30"\nname = "dawn"\nmeaning = "wake"\n'
        'skills = ["pet-cat"]\n')
    (home / "autonomy/circadian/room.toml").write_text(
        '[room]\nenabled = true\n[[furniture]]\nname = "miji"\n'
        'command = ["python3", "skills/pet-cat/pet.py", "peek"]\nskill = "pet-cat"\n'
        'input_trust = "local"\n')
    (home / "autonomy/schedules.toml").write_text(
        '[[schedules]]\nname = "s"\ncron = "0 0 * * *"\nintent = "x"\nskills = ["pet-cat"]\n')
    assert _registry_path() == home / "autonomy/schedules.toml"
    assert [a.name for a in load_rhythm()] == ["dawn"]
    room = load_room()
    assert [f.name for f in room.furniture] == ["miji"] and not room.errors
    assert [s["name"] for s in load_schedules()["schedules"]] == ["s"]
    assert journal_path_for("2026-12-09").parent == home / "autonomy/circadian/journal"


async def test_furniture_runs_at_home_and_finds_its_skill(home, tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from loom.autonomy.circadian.room import Furniture, run_furniture

    (home / "skills/pet-cat/pet.py").write_text(
        "import json, os\nprint(json.dumps({'signals': [{'id': 'cwd', 'key': 'k', "
        "'text': os.getcwd()}]}))\n")
    monkeypatch.chdir(tmp_path)
    f = Furniture(name="miji", label="喵吉", command=("python3", "skills/pet-cat/pet.py", "peek"),
                  priorities={}, default_priority="normal", skill="pet-cat")
    signals, _ = await run_furniture(f, datetime.now(timezone.utc))
    assert [Path(s.text).resolve() for s in signals] == [home]


def test_skill_allows_found_in_any_root(home, tmp_path, monkeypatch):
    """A shipped skill (checkout) and a local one (home) both give allows to
    an activity at home; exec scripts are checked in the skill's own root."""
    from loom.autonomy.skill_allows import read_skill_allows

    repo = tmp_path / "repo"
    news = repo / "skills/news-aggregator"
    (news / "scripts").mkdir(parents=True)
    (news / "scripts/fetch_news.py").write_text("")
    (news / "SKILL.md").write_text(
        "---\nname: news-aggregator\nallows:\n  exec:\n"
        "    - python3 skills/news-aggregator/scripts/fetch_news.py\n"
        "  write:\n    - news/current\n---\n")
    monkeypatch.setattr(aw, "repo_root", lambda: repo)
    allows = read_skill_allows("news-aggregator", home)
    assert allows.exec == ("python3 skills/news-aggregator/scripts/fetch_news.py",)
    assert allows.write == ("news/current",)
    assert read_skill_allows("pet-cat", home).exec == ("python3 skills/pet-cat/pet.py status",)


def test_personality_at_home_first(home, tmp_path, monkeypatch):
    from loom.core.cognition.prompt_stack import PromptStack

    repo = tmp_path / "repo"
    (repo / "personalities").mkdir(parents=True)
    (repo / "personalities/architect.md").write_text("shipped")
    (repo / "personalities/personality_sisi_tarot_mood.md").write_text("old copy")
    (home / "personalities").mkdir()
    (home / "personalities/personality_sisi_tarot_mood.md").write_text("today's card")
    monkeypatch.setattr(aw, "repo_root", lambda: repo)
    stack = PromptStack.from_config(
        {"identity": {"personality": "personalities/personality_sisi_tarot_mood.md"}})
    stack.load()
    assert "today's card" in stack.composed_prompt
    assert set(stack.available_personalities()) >= {"architect", "personality_sisi_tarot_mood"}


# ---------------------------------------------------------------------------
# Migrate: move, never copy; trust carried; references; refusal; verify
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A git checkout holding her pre-S1b life, and an empty home."""
    user_home = tmp_path / "user"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.delenv("LOOM_WORKSPACE", raising=False)
    target = user_home / ".loom" / "workspace"
    target.mkdir(parents=True)
    (user_home / ".loom/pursuits").mkdir()
    (user_home / ".loom/memory.db").write_text("db")
    (target / "SOUL.md").write_text("her soul")   # moved in S1
    (target / "Agent.md").write_text("her rules")
    (target / "loom.toml").write_text("[identity]\n")
    (target / ".env").write_text("K=v\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(aw, "repo_root", lambda: repo)
    import loom.core.workspace_migrate as wm
    monkeypatch.setattr(wm, "running_loom", lambda: [])
    tracked = {
        "skills/news-aggregator/SKILL.md": "---\nname: news-aggregator\n---\n",
        "autonomy/schedules.example.toml": "# example\n",
        "autonomy/circadian/rhythm.example.toml": "# example\n",
        "personalities/architect.md": "shipped\n",
        "loom/core/x.py": "code\n",
        "doc/notes.md": "doc\n",
        "SOUL.md.example": "template\n",
    }
    for rel, text in tracked.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, "init", "-q")
    _git(repo, "add", "--", *tracked)
    _git(repo, "commit", "-q", "-m", "shipped")
    untracked = {
        "autonomy/schedules.toml":
            f'[[schedules]]\nname = "news"\nintent = """寫到 {repo}/news/current/x.md，'
            '參考 doc/notes.md，跑 python3 skills/news-aggregator/scripts/fetch_news.py"""\n',
        "autonomy/circadian/rhythm.toml": '[[anchors]]\nmeaning = "python3 skills/pet-cat/pet.py status"\n',
        "autonomy/circadian/room.toml": "[room]\n",
        "autonomy/circadian/daily_weave.md": "# 今日織程\n",
        "autonomy/circadian/journal/2026-12-08.md": "# 12-08\n",
        "autonomy/circadian/journal/2026-12-09.md": "# 12-09\n",
        "autonomy/circadian/dreams/2026-12-02.md": "# dream\n",
        "skills/pet-cat/SKILL.md": "---\nname: pet-cat\nprecondition_checks:\n  - ref: checks.guard\n---\n",
        "skills/pet-cat/checks.py": CHECKS,
        "skills/pet-cat/pet.py": "print('meow')\n",
        "skills/pdf/SKILL.md": "---\nname: pdf\n---\n",
        "personalities/personality_sisi_tarot_mood.md": "card\n",
        "news/current/2026-12-09/daily_briefing.md": "news\n",
        "outputs/self_check/a.md": "a\n",
        "diary/2026-04-02.md": "d\n",
        "reading/book.md": "r\n",
        "tmp/news.json": "{}\n",
        "memory.db": "old db\n",
    }
    for rel, text in untracked.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    # DK trusted pet-cat's checks where it was.
    SkillCheckManager.resolve_callable(repo / "skills/pet-cat", "checks.guard")
    return repo, target, user_home


def _cli(*args):
    from loom.platform.cli.main import cli

    return CliRunner().invoke(cli, ["workspace", *args])


LIFE = ["autonomy/schedules.toml", "autonomy/circadian/rhythm.toml",
        "autonomy/circadian/room.toml", "autonomy/circadian/daily_weave.md",
        "autonomy/circadian/journal", "autonomy/circadian/dreams", "skills/pet-cat",
        "skills/pdf", "personalities/personality_sisi_tarot_mood.md", "news", "outputs",
        "diary", "reading"]
KEPT = ["skills/news-aggregator/SKILL.md", "autonomy/schedules.example.toml",
        "autonomy/circadian/rhythm.example.toml", "personalities/architect.md",
        "loom/core/x.py", "doc/notes.md", "tmp/news.json", "memory.db"]


def test_migrate_dry_run_plans_her_life_and_touches_nothing(checkout):
    repo, target, _ = checkout
    r = _cli("migrate")
    assert r.exit_code == 0, r.output
    for rel in LIFE:
        assert f" {rel}\n" in r.output, rel
        assert (repo / rel).exists()
    for rel in KEPT:
        assert f"move file {rel}\n" not in r.output and f"move dir  {rel}\n" not in r.output
    # The absolute path is rewritten; the checkout-only relative path is listed.
    assert f"{repo}/news/current/x.md  →  {target}/news/current/x.md" in r.output
    assert "doc/notes.md" in r.output.split("check by hand")[1]
    # skills/<name>/… resolves through the skill roots: not listed.
    assert "fetch_news.py" not in r.output and "pet.py" not in r.output
    assert not (target / "news").exists()


def test_migrate_moves_never_copies(checkout):
    repo, target, user_home = checkout
    r = _cli("migrate", "--apply")
    assert r.exit_code == 0, r.output
    for rel in LIFE:
        assert (target / rel).exists(), rel
        assert not (repo / rel).exists(), rel  # one copy only
    for rel in KEPT:
        assert (repo / rel).exists() and not (target / rel).exists(), rel
    # One journal, each day once.
    journals = sorted(p.relative_to(tmp) for tmp in (repo, target)
                      for p in tmp.rglob("2026-12-09.md") if "journal" in p.parts)
    assert journals == [Path("autonomy/circadian/journal/2026-12-09.md")]
    assert (target / "SOUL.md").read_text() == "her soul"
    text = (target / "autonomy/schedules.toml").read_text()
    assert f"{target}/news/current/x.md" in text and str(repo) not in text
    backup = next((user_home / ".loom/backups").glob("workspace-migrate-*"))
    assert str(repo) in (backup / "autonomy/schedules.toml").read_text()
    assert (backup / "autonomy/circadian/journal/2026-12-09.md").is_file()
    again = _cli("migrate", "--apply")
    assert again.exit_code == 0 and "nothing to move" in again.output


def test_every_moved_skill_keeps_its_trust(checkout):
    repo, target, _ = checkout
    assert _cli("migrate", "--apply").exit_code == 0
    moved = target / "skills/pet-cat"
    # Still trusted where it now lives: loads without a new approval...
    assert callable(SkillCheckManager.resolve_callable(moved, "checks.guard"))
    assert skill_checks._trust_record(moved / "checks.py") == skill_checks._record_path(
        moved / "checks.py")
    # ...and a change after the move is still noticed (logged, #740).
    (moved / "checks.py").write_text(CHECKS + "# tampered\n")
    changes: list = []
    assert callable(SkillCheckManager.resolve_callable(moved, "checks.guard", changes.append))
    assert len(changes) == 1


def test_migrate_refuses_while_loom_runs(checkout, monkeypatch):
    repo, target, _ = checkout
    import loom.core.workspace_migrate as wm
    monkeypatch.setattr(wm, "running_loom", lambda: ["python loom discord start --autonomy"])
    r = _cli("migrate", "--apply")
    assert r.exit_code == 1 and "still running" in r.output
    for rel in LIFE:
        assert (repo / rel).exists() and not (target / rel).exists()
    assert not (target.parent / "backups").exists()


def test_running_loom_sees_a_daemon_but_not_itself(monkeypatch):
    import loom.core.workspace_migrate as wm

    class R:
        stdout = ("  1     0 /sbin/launchd\n"
                  " 50     1 /x/.venv/bin/python /x/.venv/bin/loom discord start --autonomy\n"
                  " 60     1 /x/.venv/bin/python /x/.venv/bin/loom chat\n"
                  " 70     1 vim loom.toml\n"
                  f" {__import__('os').getpid()}  1 /x/.venv/bin/python /x/.venv/bin/loom workspace migrate\n")
    monkeypatch.setattr(wm.subprocess, "run", lambda *a, **k: R())
    assert wm.running_loom() == ["/x/.venv/bin/python /x/.venv/bin/loom discord start --autonomy",
                                 "/x/.venv/bin/python /x/.venv/bin/loom chat"]


def test_verify_passes_after_the_move(checkout):
    repo, target, _ = checkout
    assert _cli("migrate", "--apply").exit_code == 0
    (target / "autonomy/circadian/journal/2026-12-06.md").write_text("# 12-06\n")
    r = _cli("verify")
    assert r.exit_code == 0, r.output
    assert "skill trust kept: pet-cat/checks.py" in r.output
    assert "journal: 3 day(s), 2026-12-06 … 2026-12-09" in r.output
    assert "warn  journal: 1 day(s) without an entry: 2026-12-07" in r.output


@pytest.mark.parametrize("breakage,expected", [
    ("leftover", "left at the old place"),
    ("duplicate", "a second file for 2026-12-09"),
    ("soul", "SOUL.md at home is the shipped template"),
    ("pursuits", "missing:"),
    ("trust", "skill trust BROKEN: pet-cat/checks.py"),
])
def test_verify_fails_loudly(checkout, breakage, expected):
    repo, target, user_home = checkout
    assert _cli("migrate", "--apply").exit_code == 0
    if breakage == "leftover":
        (repo / "autonomy/circadian/journal").mkdir(parents=True)
        (repo / "autonomy/circadian/journal/2026-12-09.md").write_text("# copy\n")
    elif breakage == "duplicate":
        (target / "autonomy/circadian/journal/2026-12-09 (1).md").write_text("# dup\n")
    elif breakage == "soul":
        (target / "SOUL.md").write_text("template\n")
    elif breakage == "pursuits":
        (user_home / ".loom/pursuits").rmdir()
    elif breakage == "trust":
        (target / "skills/pet-cat/checks.py").write_text(CHECKS + "# changed\n")
    r = _cli("verify")
    assert r.exit_code == 1 and expected in r.output, r.output
