"""Environment for Loom's child processes (#728).

Skill scripts run as ``python3 script.py`` and import ``loom`` and the
packages installed next to it. That holds only when ``python3`` is the
interpreter Loom itself runs on. A daemon started as ``venv/bin/loom`` from
a shell that never activated the venv inherits a PATH without ``venv/bin``,
so ``python3`` reached Homebrew's interpreter and every such script failed
at import.

Every spawn of agent- or skill-driven commands passes ``env=child_env()``:
Loom's own ``bin`` directory leads PATH, and inside a venv ``VIRTUAL_ENV``
names it, whatever shell started Loom.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def own_bin_dir() -> Path:
    """The ``bin`` directory of the environment Loom runs in.

    ``sys.prefix`` is the venv root inside a venv, also for a macOS
    framework build, where ``sys.executable`` can name the venv's symlink
    or the framework binary depending on how Python was launched.
    """
    return Path(sys.prefix) / "bin"


def child_env() -> dict[str, str]:
    """A copy of ``os.environ`` whose ``python3`` is Loom's interpreter."""
    env = dict(os.environ)
    own = str(own_bin_dir())
    rest = [p for p in env.get("PATH", "").split(os.pathsep) if p and p != own]
    env["PATH"] = os.pathsep.join([own, *rest])
    if sys.prefix != sys.base_prefix:
        # A VIRTUAL_ENV left by the launching shell may name another venv;
        # it must agree with the python3 now first on PATH.
        env["VIRTUAL_ENV"] = sys.prefix
    return env
