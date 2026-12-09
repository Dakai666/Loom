"""#721: precise personal rhythm, credential paths, and bounded shell prose.

Executors/models are the existing synthetic approval harness; no real shell,
providers, or live files are used.
"""
from pathlib import Path, PurePosixPath
import asyncio
import errno
import shlex

import pytest

# #702 S1b: no agent home here: this module tests the session workspace's boundary.
pytestmark = pytest.mark.usefixtures("absent_home")

from loom.core.harness.approval import (
    _path_like, _write_rule, hard_boundary, protected_write_target, RuleOutcome,
)
from loom.core.harness.middleware import ToolCall
from loom.core.harness.permissions import PermissionMode, ToolCapability, TrustLevel
from loom.core.harness.scope import PermissionVerdict, ScopeGrant
from tests.test_approval_classifier_690_s6 import Env, ledger, _no_network, _write

RHYTHM = "autonomy/circadian/rhythm.toml"


def _env(tmp_path, ledger, **kwargs):
    env = Env(tmp_path, ledger, **kwargs)
    env.blast._workspace = env.ws
    return env


@pytest.fixture(autouse=True)
async def _finish_permission_emits(ledger):
    yield
    # The production permission telemetry is fire-and-forget. Let its real
    # SQLite writes settle before the existing ledger fixture closes it.
    pending = [t for t in asyncio.all_tasks() if "_schedule_permission_decision_emit.<locals>._emit" in t.get_coro().__qualname__]
    if pending:
        await asyncio.gather(*pending)


@pytest.mark.parametrize("absolute", [False, True])
async def test_personal_rhythm_chime_write_needs_no_model(tmp_path, ledger, absolute, monkeypatch):
    env = _env(tmp_path, ledger)
    monkeypatch.setenv("LOOM_WORKSPACE", str(env.ws))  # #702 S1b: her rhythm is at home
    path = str(env.ws / RHYTHM) if absolute else RHYTHM
    result = await env.run("write_file", _write(path, '[[anchors]]\nname="rest"\n'))
    assert result.success and len(env.ran) == 1
    assert env.model.requests == [] and env.confirm.await_count == 0
    assert protected_write_target(PurePosixPath(RHYTHM), env.ws) is None


@pytest.mark.parametrize("path", ["loom.toml", "autonomy/schedules.toml", "autonomy/circadian/room.toml", "rhythm.toml", "notes/rhythm.toml", "autonomy/circadian/rhythm.toml/extra.toml"])
async def test_other_toml_remains_policy_even_with_declared_write(tmp_path, ledger, path):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    result = await env.run("write_file", _write(path))
    assert not result.success and not env.ran
    assert "policy_file" in result.error
    assert protected_write_target(PurePosixPath(path), env.ws) == "policy_file"


@pytest.mark.parametrize("grant", [False, True])
async def test_personal_rhythm_still_checks_credential_content(tmp_path, ledger, grant, monkeypatch):
    env = _env(tmp_path, ledger)
    monkeypatch.setenv("LOOM_WORKSPACE", str(env.ws))  # #702 S1b: her rhythm is at home
    env.blast._workspace = env.ws
    if grant:
        env.perm.grant(ScopeGrant(resource="path", action="write", selector="autonomy/circadian", source="autonomy:phase"))
    result = await env.run("write_file", _write(RHYTHM, "OPENAI=sk-proj-abcdefghijklmnopqrstuvwxyz"))
    assert not result.success and not env.ran
    assert "credential_content" in result.error


@pytest.mark.parametrize("target", ["loom.toml", "notes/elsewhere.toml", "../outside/rhythm.toml"])
async def test_canonical_rhythm_symlink_never_gets_personal_exemption(tmp_path, ledger, target):
    env = _env(tmp_path, ledger)
    path = env.ws / RHYTHM
    path.parent.mkdir(parents=True)
    path.symlink_to(env.ws / target)
    result = await env.run("write_file", _write(RHYTHM))
    assert not result.success and not env.ran
    assert _write_rule(ToolCall(session_id="test", tool_name="write_file", args=_write(RHYTHM), trust_level=TrustLevel.GUARDED), env.ws).outcome is RuleOutcome.REFUSE


async def test_rhythm_parent_symlink_cannot_exempt_another_policy_file(tmp_path, ledger):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    other = env.ws / "configuration"
    other.mkdir()
    (other / "rhythm.toml").write_text("x=1\n")
    (env.ws / "autonomy").mkdir()
    (env.ws / "autonomy/circadian").symlink_to(other, target_is_directory=True)
    result = await env.run("write_file", _write(RHYTHM))
    assert not result.success and not env.ran and "policy_file" in result.error


@pytest.mark.parametrize("alias", ["alias.toml", "alias.md", "notes/rhythm.toml"])
async def test_alias_to_personal_rhythm_does_not_expand_exemption(tmp_path, ledger, alias):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    target = env.ws / RHYTHM
    target.parent.mkdir(parents=True)
    target.write_text("x=1\n")
    link = env.ws / alias
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    result = await env.run("write_file", _write(alias))
    assert not result.success and not env.ran
    assert "policy_file" in result.error


@pytest.mark.parametrize("command,expected", [
    ("echo x > autonomy/circadian/rhythm.toml", None),
    ("cd autonomy/circadian && echo x > rhythm.toml", None),
    ("echo x > loom.toml", "policy_file"),
    ("echo x > autonomy/circadian/room.toml", "policy_file"),
])
def test_shell_hard_boundary_uses_exact_workspace_rhythm(tmp_path, command, expected, monkeypatch):
    monkeypatch.setenv("LOOM_WORKSPACE", str(tmp_path))  # #702 S1b: her rhythm is at home
    (tmp_path / "autonomy/circadian").mkdir(parents=True)
    (tmp_path / "loom.toml").write_text("x=1\n")
    (tmp_path / RHYTHM).write_text("x=1\n")
    env_call = ToolCall(session_id="test", tool_name="run_bash", args={"command": command}, trust_level=TrustLevel.GUARDED, capabilities=ToolCapability.EXEC)
    from loom.core.harness.permissions import PermissionContext
    reason = hard_boundary(env_call, None, PermissionVerdict.CONFIRM, PermissionContext(session_id="x"), tmp_path)
    assert reason == expected


def test_uncreated_bare_toml_shell_target_is_still_policy(tmp_path):
    from loom.core.harness.permissions import PermissionContext
    call = ToolCall(session_id="test", tool_name="run_bash", args={"command": "echo x > loom.toml"}, trust_level=TrustLevel.GUARDED, capabilities=ToolCapability.EXEC)
    assert hard_boundary(call, None, PermissionVerdict.CONFIRM, PermissionContext(session_id="x"), tmp_path) == "policy_file"


async def test_traversal_to_rhythm_does_not_get_personal_exemption(tmp_path, ledger):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    result = await env.run("write_file", _write("autonomy/circadian/../circadian/rhythm.toml"))
    assert not result.success and not env.ran
    assert "policy_file" in result.error


async def test_rhythm_rule_cannot_expand_existing_routine_write_ceiling(tmp_path, ledger):
    env = _env(tmp_path, ledger)
    env.perm.grant(ScopeGrant(resource="path", action="write", selector="notes", source="autonomy:other"))
    result = await env.run("write_file", _write(RHYTHM))
    assert not result.success and not env.ran and not env.model.requests
    assert "scope_ceiling" in result.error


@pytest.mark.parametrize("path", [
    "outputs/doc/authorization-wait-investigation.md",
    "outputs/doc/authorization-wait-investigation-20261201.md",
    "outputs/doc/privacy-research-notes.md", "outputs/doc/authentication-flow-report.md",
    "outputs/doc/myprivateanalysis.md", "outputs/authorization-design/report.md",
])
async def test_ordinary_auth_private_reports_reach_normal_review(tmp_path, ledger, path):
    env = _env(tmp_path, ledger)
    result = await env.run("write_file", _write(path))
    assert result.success and len(env.ran) == 1
    assert len(env.model.requests) == 1


@pytest.mark.parametrize("path", ["notes/auth.json", "notes/AUTH.JSON", "config/token.txt", "config/tokens.json", "config/secrets.json", "outputs/api_token.md", "config/access-token.json", "keys/id_rsa", "keys/id_ed25519", "keys/server.pem", "keys/server.key", "notes/credentials.json", "data/store.db", "data/store.sqlite", ".env", ".env.local", "credentials/notes.md"])
async def test_real_credentials_remain_blocked(tmp_path, ledger, path):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    result = await env.run("write_file", _write(path))
    assert not result.success and not env.ran and env.model.requests == []


@pytest.mark.parametrize("path", [
    "chatgpt-auth.json", "openai_api_key.txt", "github-token.txt", "gh_token",
    "my_secret.txt", "service-account-credentials.json",
    "model.auth.profile.json", "vendor api key.txt", "opaque_id_rsa_backup.txt",
    "private-notes.md", ".netrc",
])
@pytest.mark.parametrize("operation", ["write", "read"])
async def test_compound_credential_names_stay_protected(tmp_path, ledger, path, operation):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    (env.ws / path).write_text("synthetic credential fixture")
    if operation == "write":
        result = await env.run("write_file", _write(path))
    else:
        result = await env.run("run_bash", {"command": "cat " + shlex.quote(path)})
    assert not result.success and not env.ran and not env.model.requests
    assert "credential_path" in result.error or "hidden_path" in result.error


@pytest.mark.parametrize("secret_is_link", [False, True])
@pytest.mark.parametrize("secret", ["chatgpt-auth.json", ".netrc"])
async def test_compound_and_netrc_names_protect_both_symlink_names(tmp_path, ledger, secret_is_link, secret):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    secret_path, report = env.ws / secret, env.ws / "report.md"
    target, link = (report, secret_path) if secret_is_link else (secret_path, report)
    target.write_text("synthetic fixture")
    link.symlink_to(target)
    result = await env.run("write_file", _write(link.name))
    assert not result.success and not env.ran and not env.model.requests


async def test_secret_path_alias_still_blocked(tmp_path, ledger):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    (env.ws / "notes").mkdir()
    (env.ws / "notes/auth.json").write_text("{}")
    (env.ws / "notes/report.md").symlink_to("auth.json")
    result = await env.run("write_file", _write("notes/report.md"))
    assert not result.success and not env.ran
    assert "credential_path" in result.error


async def test_credential_named_symlink_cannot_hide_behind_benign_target(tmp_path, ledger):
    env = _env(tmp_path, ledger, name_authorized=["write_file"])
    (env.ws / "notes").mkdir()
    (env.ws / "notes/report.md").write_text("ordinary report")
    (env.ws / "notes/auth.json").symlink_to("report.md")
    result = await env.run("write_file", _write("notes/auth.json"))
    assert not result.success and not env.ran
    assert "credential_path" in result.error


async def test_readonly_database_extension_exception_stays_case_insensitive(tmp_path, ledger):
    env = _env(tmp_path, ledger)
    (env.ws / "data").mkdir()
    (env.ws / "data/state.DB").write_text("synthetic fixture")
    result = await env.run("run_bash", {"command": "sqlite3 -readonly data/state.DB 'select 1'"})
    assert result.success and len(env.ran) == 1 and not env.model.requests


def test_long_inline_body_is_not_probed_as_filename(tmp_path):
    assert _path_like("這是很長的調查結論。" * 600, tmp_path) is False


def test_path_probe_oserror_does_not_escape(tmp_path, monkeypatch):
    def too_long(_path):
        raise OSError(errno.ENAMETOOLONG, "synthetic path lookup failure")
    monkeypatch.setattr(Path, "exists", too_long)
    assert _path_like("ordinary-prose", tmp_path) is False


async def test_gh_long_inline_body_keeps_normal_delegation_decision(tmp_path, ledger):
    env = _env(tmp_path, ledger, intent="請在 issue #721 留言調查結果。")
    env.blast._workspace = env.ws
    env.perm.mode = PermissionMode.SELF
    body = "調查內容已核對，請參照證據。" * 80
    result = await env.run("run_bash", {"command": "gh issue comment 721 --body " + shlex.quote(body)}, origin="discord")
    assert result.success and len(env.ran) == 1
    assert env.confirm.await_count == 0 and len(env.model.requests) == 1
