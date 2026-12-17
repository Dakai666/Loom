"""
Contract: a changed skill check module is recorded, never blocked (#740).

DK: "技能驗證這件事有點過度工程，其實都是自己的技能". Since #90 a check
module whose SHA-256 differed from its record raised and the skill's checks
(and the routine that needed them) stayed off until someone refreshed the
hash (#700). Now (option B in #740):

- the module still loads and its checks mount;
- the change is logged, and ``load_skill`` hands one ``skill_file_changed``
  payload per changed module to the session, which writes it to the ledger;
- the record moves to the new hash (the old value goes to ``backups``), so
  one change is recorded once, and #700's diff-on-write offer keeps working.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from loom.core.harness import skill_checks
from loom.core.harness.middleware import ToolCall
from loom.core.harness.permissions import TrustLevel
from loom.core.harness.skill_checks import SkillCheckManager

OLD = "async def guard(call):\n    return True\n"
NEW = "async def guard(call):\n    return False\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _skill(root: Path, content: str = OLD) -> Path:
    d = root / "pet-cat"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text("---\nname: pet-cat\n---\n")
    (d / "checks.py").write_text(content)
    return d


def _load(d: Path) -> tuple:
    changes: list = []
    fn = SkillCheckManager.resolve_callable(d, "checks.guard", changes.append)
    return fn, changes


def test_first_load_records_and_reports_nothing(tmp_path):
    d = _skill(tmp_path)
    fn, changes = _load(d)
    assert callable(fn) and changes == []
    assert skill_checks._trust_record(d / "checks.py").read_text() == _sha(OLD)


def test_changed_module_loads_the_new_code_and_is_reported(tmp_path):
    d = _skill(tmp_path)
    _load(d)
    (d / "checks.py").write_text(NEW)
    fn, [change] = _load(d)
    assert callable(fn)
    assert change.module == (d / "checks.py").resolve()
    assert (change.old_hash, change.new_hash) == (_sha(OLD), _sha(NEW))
    payload = change.ledger_payload(skill="pet-cat", call_id="c1")
    assert payload == {"skill": "pet-cat", "file": str((d / "checks.py").resolve()),
                       "old_hash": _sha(OLD)[:12], "new_hash": _sha(NEW)[:12],
                       "call_id": "c1"}


async def test_changed_module_runs_the_new_check(tmp_path):
    d = _skill(tmp_path)
    _load(d)
    (d / "checks.py").write_text(NEW)
    fn, _ = _load(d)
    assert await fn(None) is False


def test_change_is_recorded_once_and_old_hash_backed_up(tmp_path):
    d = _skill(tmp_path)
    _load(d)
    (d / "checks.py").write_text(NEW)
    _load(d)
    assert skill_checks._trust_record(d / "checks.py").read_text() == _sha(NEW)
    backups = list((skill_checks._HASH_DIR / "backups").iterdir())
    assert [b.read_text() for b in backups] == [_sha(OLD)]
    _, again = _load(d)
    assert again == []


def test_two_refs_in_one_module_report_one_change(tmp_path):
    d = _skill(tmp_path, OLD + "\n\nasync def other(call):\n    return True\n")
    refs = [skill_checks.SkillPreconditionRef(ref=r, applies_to=["x"], description=r)
            for r in ("checks.guard", "checks.other")]
    SkillCheckManager.resolve_all(d, refs)
    (d / "checks.py").write_text(NEW + "\n\nasync def other(call):\n    return True\n")
    changes: list = []
    fns = SkillCheckManager.resolve_all(d, refs, changes.append)
    assert set(fns) == {"checks.guard", "checks.other"}
    assert len(changes) == 1


def test_unreadable_record_never_blocks(tmp_path, monkeypatch):
    d = _skill(tmp_path)
    _load(d)
    (d / "checks.py").write_text(NEW)

    def boom(*a, **k):
        raise OSError("disk gone")
    monkeypatch.setattr(skill_checks, "_trust_record", boom)
    fn, changes = _load(d)
    assert callable(fn) and changes == []


# ---------------------------------------------------------------------------
# load_skill mounts the changed check and hands the change to the session
# ---------------------------------------------------------------------------


def _tool(tmp_path, on_file_changed, content=OLD):
    from loom.core.memory.procedural import SkillGenome
    from loom.platform.cli.skill_tools import make_load_skill_tool

    _skill(tmp_path, content)
    skill = SkillGenome(
        name="pet-cat", body="---\nname: pet-cat\n---\n# pet",
        precondition_check_refs=[{
            "ref": "checks.guard", "applies_to": ["run_bash"], "description": "guard",
        }],
    )
    procedural = MagicMock()
    procedural.get = AsyncMock(return_value=skill)
    procedural.list_active = AsyncMock(return_value=[])
    manager = MagicMock()
    manager.mounted_skills = MagicMock(return_value=[])
    manager.mount = MagicMock(return_value=["run_bash: guard"])
    tool = make_load_skill_tool(
        procedural=procedural, skills_dirs=[tmp_path], semantic=None,
        skill_check_manager=manager, confirm_fn=AsyncMock(return_value=True),
        on_file_changed=on_file_changed,
    )
    return tool, manager


def _call() -> ToolCall:
    return ToolCall(tool_name="load_skill", args={"name": "pet-cat"},
                    trust_level=TrustLevel.SAFE, session_id="t", origin="interactive")


async def test_load_skill_mounts_changed_check_and_reports_it(tmp_path):
    # The trusted record holds OLD; the file on disk is NEW.
    d = tmp_path / "pet-cat"
    d.mkdir()
    skill_checks._HASH_DIR.mkdir(parents=True)
    skill_checks._record_path(d / "checks.py").write_text(_sha(OLD))

    seen: list[dict] = []

    async def on_file_changed(payload):
        seen.append(payload)
    tool, manager = _tool(tmp_path, on_file_changed, content=NEW)
    call = _call()
    result = await tool.executor(call)
    assert result.success
    manager.mount.assert_called_once()  # checks still mount
    assert result.metadata["skill_checks_ready"] is True
    [payload] = seen
    assert payload["skill"] == "pet-cat" and payload["call_id"] == call.id
    assert (payload["old_hash"], payload["new_hash"]) == (_sha(OLD)[:12], _sha(NEW)[:12])
    assert result.metadata["skill_files_changed"] == [payload]


async def test_load_skill_unchanged_reports_nothing(tmp_path):
    on_file_changed = AsyncMock()
    tool, manager = _tool(tmp_path, on_file_changed)
    result = await tool.executor(_call())
    assert result.success
    manager.mount.assert_called_once()
    on_file_changed.assert_not_awaited()
    assert "skill_files_changed" not in result.metadata


async def test_failing_recorder_never_blocks_the_load(tmp_path):
    d = tmp_path / "pet-cat"
    d.mkdir()
    skill_checks._HASH_DIR.mkdir(parents=True)
    skill_checks._record_path(d / "checks.py").write_text(_sha(OLD))
    tool, manager = _tool(tmp_path, AsyncMock(side_effect=RuntimeError("ledger down")),
                          content=NEW)
    result = await tool.executor(_call())
    assert result.success
    manager.mount.assert_called_once()


# ---------------------------------------------------------------------------
# The session writes the change to the ledger
# ---------------------------------------------------------------------------


async def test_session_records_skill_file_changed_in_ledger(tmp_path):
    from types import SimpleNamespace

    from loom.core.ledger import LedgerEmitter, LedgerStore
    from loom.core.ledger.correlation import turn_scope
    from loom.core.session import LoomSession

    store = LedgerStore(db_path=tmp_path / "ledger.db", blob_dir=tmp_path / "blobs")
    await store.open()
    try:
        fake = SimpleNamespace(_ledger_emitter=LedgerEmitter(store, session_id="t"))
        payload = {"skill": "pet-cat", "file": "/x/checks.py", "old_hash": "a" * 12,
                   "new_hash": "b" * 12, "call_id": "c1"}
        with turn_scope("turn_test"):
            await LoomSession._record_skill_file_changed(fake, payload)
        rows = await store.execute_sql(
            "SELECT payload FROM events WHERE event_type='skill_file_changed'")
        assert [json.loads(r[0]) for r in rows] == [payload]
    finally:
        await store.close()


async def test_session_without_ledger_only_logs(caplog):
    from types import SimpleNamespace

    from loom.core.session import LoomSession

    fake = SimpleNamespace(_ledger_emitter=None)
    with caplog.at_level("WARNING"):
        await LoomSession._record_skill_file_changed(fake, {"skill": "pet-cat"})
    assert "loaded anyway" in caplog.text
