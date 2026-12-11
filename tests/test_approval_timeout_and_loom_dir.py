"""
Contract: the Go reviewer gets its own timeout, and a pure read of ``~/.loom``
no longer asks DK (follow-up to #735 / #702 S1b).

1. After #735 gave the OpenCode Go reviewer 2048 tokens, a web_search review
   hit the shared 5 s wall (``timeout`` at 5002 ms). Go has its own, longer
   timeout; Codex keeps 5 s.
2. Since #702 S1b her home is ``~/.loom/workspace``, so ``ls ~/.loom`` was
   ``outside_workspace`` and went straight to DK's confirm prompt. Reading
   names and non-credential files there is allowed by rule; the credential
   files and every write stay refused.
"""

from __future__ import annotations

import pytest

from loom.core.harness import approval
from loom.core.harness.approval import (
    REVIEW_TIMEOUT_SECONDS,
    REVIEW_TIMEOUT_SECONDS_GO,
    Effect,
    classify_shell,
    review_timeout_seconds,
)

from tests.test_approval_classifier_690_s6 import (  # noqa: F401  (fixtures)
    Env,
    FakeModel,
    _no_network,
    _skipped,
    ledger,
)


class TestReviewTimeout:
    def test_values(self):
        assert REVIEW_TIMEOUT_SECONDS == 5.0
        assert REVIEW_TIMEOUT_SECONDS_GO > REVIEW_TIMEOUT_SECONDS
        assert review_timeout_seconds("opencode-go/deepseek-v4.1-flash") == REVIEW_TIMEOUT_SECONDS_GO
        assert review_timeout_seconds("opencode/x") == REVIEW_TIMEOUT_SECONDS_GO
        assert review_timeout_seconds("codex/luna") == REVIEW_TIMEOUT_SECONDS

    @pytest.mark.parametrize("model,expected", [
        ("opencode-go/deepseek-v4.1-flash", "go"), ("codex/luna", "codex")])
    def test_provider_timeout_per_model(self, monkeypatch, model, expected):
        import loom.core.cognition.codex_responses_provider as codex_mod
        import loom.core.cognition.providers as prov_mod
        import loom.core.session_support as ss
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS", 7.0)
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS_GO", 31.0)
        seen: dict = {}

        class _Fake:
            def __init__(self, *a, **k):
                seen.update(k)
        monkeypatch.setattr(prov_mod, "OpenCodeGoProvider", _Fake)
        monkeypatch.setattr(codex_mod, "CodexResponsesProvider", _Fake)
        monkeypatch.setattr(ss, "_load_env", lambda: {})
        approval._build_review_chat(model, {})
        if expected == "go":
            assert seen["timeout"] == 31.0
        else:
            assert (seen["timeout"], seen["first_event_timeout"],
                    seen["idle_event_timeout"]) == (7.0, 7.0, 7.0)

    async def test_go_review_outlives_the_codex_budget(self, tmp_path, ledger, monkeypatch):
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS_GO", 2.0)
        model = FakeModel(delay=0.3)
        model.model = "opencode-go/deepseek-v4.1-flash"
        env = Env(tmp_path, ledger, model=model)
        r = await env.run("web_search", {"query": "台北 今日 新聞"})
        assert r.success and len(env.ran) == 1  # accepted, not a timeout

    async def test_go_review_times_out_at_the_go_budget(self, tmp_path, ledger, monkeypatch):
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS_GO", 0.05)
        model = FakeModel(delay=0.5)
        model.model = "opencode-go/deepseek-v4.1-flash"
        env = Env(tmp_path, ledger, model=model)
        r = await env.run("web_search", {"query": "台北 今日 新聞"})
        assert _skipped(r, env)

    async def test_codex_review_keeps_the_short_budget(self, tmp_path, ledger, monkeypatch):
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(approval, "REVIEW_TIMEOUT_SECONDS_GO", 2.0)
        model = FakeModel(delay=0.3)
        model.model = "codex/luna"
        env = Env(tmp_path, ledger, model=model)
        r = await env.run("web_search", {"query": "台北 今日 新聞"})
        assert _skipped(r, env)


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """A HOME whose ``.loom`` holds the files DK has; nothing touches the
    real one. Her home is the default ``<HOME>/.loom/workspace``."""
    h = tmp_path / "fakehome"
    loom = h / ".loom"
    (loom / "backups").mkdir(parents=True)
    for name, text in {
        "auth.json": '{"token": "abc"}\n',
        "chatgpt-auth.json": '{"access_token": "abc"}\n',
        "chatgpt-auth.json.lock": "",
        "notes.txt": "plain notes\n",
        "backups/loom.toml.old": "[cognition]\n",
        "ledger.db": "SQLite format 3\n",
    }.items():
        (loom / name).write_text(text)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("LOOM_WORKSPACE", raising=False)
    return h


class TestLoomDirReads:
    @pytest.mark.parametrize("command", [
        "ls {h}/.loom", "ls -la {h}/.loom", "ls ~/.loom", "ls -la ~/.loom/backups",
        "find {h}/.loom -maxdepth 1 -name '*.db'", "stat {h}/.loom/ledger.db",
        "du -sh {h}/.loom", "cat {h}/.loom/notes.txt", "head -n 3 ~/.loom/notes.txt",
        "ls {h}/.loom/auth.json",  # a listing of one name opens nothing
    ])
    def test_read_only_is_allowed(self, fake_home, command):
        ws = fake_home / ".loom" / "workspace"
        assert classify_shell(command.format(h=fake_home), ws)[0] is Effect.READ

    @pytest.mark.parametrize("command", [
        "cat {h}/.loom/auth.json", "cat ~/.loom/chatgpt-auth.json",
        "cat {h}/.loom/chatgpt-auth.json.lock", "cat {h}/.loom/.env",
        "cat ~/.loom/*", "grep token {h}/.loom/auth.json",
        "cat {h}/.loom/ledger.db",
    ])
    def test_credentials_still_ask(self, fake_home, command):
        ws = fake_home / ".loom" / "workspace"
        assert classify_shell(command.format(h=fake_home), ws)[0] is Effect.ASK

    @pytest.mark.parametrize("command", [
        "echo x > {h}/.loom/notes.txt", "rm {h}/.loom/notes.txt",
        "cp {h}/.loom/notes.txt {h}/.loom/n2.txt", "touch ~/.loom/new",
        "cat {h}/.loom/notes.txt > {h}/.loom/copy.txt",
    ])
    def test_writes_unchanged(self, fake_home, command):
        ws = fake_home / ".loom" / "workspace"
        assert classify_shell(command.format(h=fake_home), ws)[0] is Effect.ASK

    @pytest.mark.parametrize("command", [
        "ls {h}", "ls {h}/.ssh", "ls ~", "ls ~/.loomx", "cat {h}/.loom/../.zshrc",
        "ls ~/.loom/../.ssh", "ls ~/.loom/{{a,b}}",
    ])
    def test_nothing_else_outside_opens(self, fake_home, command):
        ws = fake_home / ".loom" / "workspace"
        assert classify_shell(command.format(h=fake_home), ws)[0] is Effect.ASK

    def test_symlink_out_of_loom_dir_is_not_a_way_around(self, fake_home):
        (fake_home / ".ssh").mkdir()
        (fake_home / ".ssh" / "id").write_text("x")
        (fake_home / ".loom" / "link").symlink_to(fake_home / ".ssh" / "id")
        ws = fake_home / ".loom" / "workspace"
        assert classify_shell(f"cat {fake_home}/.loom/link", ws)[0] is Effect.ASK


class TestLoomDirEndToEnd:
    async def test_ls_runs_without_asking(self, tmp_path, ledger, fake_home):
        env = Env(tmp_path, ledger)
        r = await env.run("run_bash", {"command": f"ls {fake_home}/.loom"})
        assert r.success and len(env.ran) == 1
        env.confirm.assert_not_called()

    @pytest.mark.parametrize("command", [
        "cat {h}/.loom/auth.json", "cat {h}/.loom/chatgpt-auth.json",
        "echo x > {h}/.loom/notes.txt",
    ])
    async def test_credentials_and_writes_are_refused(self, tmp_path, ledger, fake_home, command):
        env = Env(tmp_path, ledger)
        r = await env.run("run_bash", {"command": command.format(h=fake_home)})
        assert _skipped(r, env)
