"""#728: Loom's child processes resolve ``python3`` to Loom's own environment.

A daemon started as ``venv/bin/loom`` from a shell that never activated the
venv has no ``venv/bin`` on PATH. Skill scripts run as ``python3 ...`` from
run_bash then reached Homebrew's interpreter, which has neither ``loom`` nor
the skills' dependencies (``bs4``). These tests rebuild that environment and
run the real run_bash executor in it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from loom.core.harness.middleware import ToolCall
from loom.core.infra.child_env import child_env
from loom.platform.cli.tools import make_run_bash_tool

IN_VENV = sys.prefix != sys.base_prefix
OWN_BIN = str(Path(sys.prefix) / "bin")
# The PATH the live daemon had: Homebrew and system dirs, no venv.
BARE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


@pytest.fixture
def bare_env(monkeypatch):
    monkeypatch.setenv("PATH", BARE_PATH)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    # The test runner may import loom through PYTHONPATH; the daemon does not.
    monkeypatch.delenv("PYTHONPATH", raising=False)


def _call(tool, command: str, **extra) -> ToolCall:
    return ToolCall(
        tool_name="run_bash",
        args={"command": command, "justification": "test", **extra},
        trust_level=tool.trust_level,
        capabilities=tool.capabilities,
        session_id="test",
    )


class TestChildEnv:
    def test_own_bin_leads_path(self, bare_env):
        env = child_env()
        assert env["PATH"].split(":")[0] == OWN_BIN
        # The rest of PATH is kept, in order.
        assert env["PATH"].split(":")[1:] == BARE_PATH.split(":")

    def test_own_bin_moves_to_front_once(self, monkeypatch):
        monkeypatch.setenv("PATH", f"/usr/bin:{OWN_BIN}:/bin")
        assert child_env()["PATH"] == f"{OWN_BIN}:/usr/bin:/bin"

    @pytest.mark.skipif(not IN_VENV, reason="Loom is not running from a venv")
    def test_virtual_env_names_loom_venv(self, bare_env, monkeypatch):
        assert child_env()["VIRTUAL_ENV"] == sys.prefix
        # A stale VIRTUAL_ENV from the launching shell would disagree with
        # the python3 now on PATH.
        monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/else/.venv")
        assert child_env()["VIRTUAL_ENV"] == sys.prefix

    def test_does_not_touch_parent_environment(self, bare_env):
        import os
        child_env()
        assert os.environ["PATH"] == BARE_PATH
        assert "VIRTUAL_ENV" not in os.environ


@pytest.mark.skipif(not IN_VENV, reason="Loom is not running from a venv")
class TestRunBashUsesLoomPython:
    """RED before #728: ``python3`` is Homebrew's (no loom, no bs4)."""

    async def test_skill_imports_resolve(self, bare_env, tmp_path):
        pytest.importorskip("bs4")
        tool = make_run_bash_tool(tmp_path)
        result = await tool.executor(_call(
            tool, 'python3 -c "import loom, bs4, sys; print(sys.prefix)"'))
        assert result.success, result.output
        assert result.output.strip() == sys.prefix

    async def test_async_job_imports_resolve(self, bare_env, tmp_path):
        pytest.importorskip("bs4")
        from loom.core.jobs import JobStore
        from loom.core.jobs.scratchpad import Scratchpad

        store, pad = JobStore(), Scratchpad()
        tool = make_run_bash_tool(tmp_path, jobstore=store, scratchpad=pad)
        result = await tool.executor(_call(
            tool, 'python3 -c "import loom, bs4, sys; print(sys.prefix)"',
            async_mode=True))
        finished, _ = await store.await_jobs([result.metadata["job_id"]], timeout=30.0)
        job = finished[0]
        assert job.state.value == "done", job.error
        assert pad.read(job.result_ref).splitlines()[0] == sys.prefix


@pytest.mark.skipif(not IN_VENV, reason="Loom is not running from a venv")
async def test_room_furniture_uses_loom_python(bare_env, tmp_path):
    """Room furniture commands are skill scripts too (``python3 x.py``)."""
    from datetime import UTC, datetime

    from loom.autonomy.circadian.room import Furniture, run_furniture

    script = tmp_path / "f.py"
    script.write_text(
        "import json\n"
        "import loom\n"
        "print(json.dumps({'signals': [{'id': 'ok', 'key': 'k', 'text': 'loom'}]}))\n"
    )
    furniture = Furniture(name="probe", label="probe", command=("python3", str(script)))
    signals, _next = await run_furniture(furniture, datetime.now(UTC))
    assert [s.id for s in signals] == ["ok"]
