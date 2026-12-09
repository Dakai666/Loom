"""Public loader for ``loom.toml`` runtime configuration.

Single source of truth for the file-system search + parse logic. Other
layers (session, autonomy, cognition) import ``load_loom_config`` instead
of reaching into private session-module helpers — see #306.
"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path

from loom.core.agent_workspace import agent_workspace
from loom.core.infra.log_once import log_once

logger = logging.getLogger(__name__)

_RETIRED_PLUGIN_KEYS = ("plugins", "adapter", "adapters")


def _warn_retired_config_keys(cfg: dict) -> None:
    present = [k for k in _RETIRED_PLUGIN_KEYS if k in cfg]
    if present:
        log_once(
            logger, logging.WARNING, ("retired_config_keys", tuple(present)),
            "loom.toml contains retired plugin/adapter section(s) %s "
            "(retired in #708 S4a); plugins and adapters are no longer loaded "
            "— remove these keys or migrate to [[mcp.servers]].",
            ", ".join(f"[{k}]" for k in present),
        )


def loom_config_path() -> Path:
    """Where ``loom.toml`` lives: the agent workspace (#702 S1), whatever
    the launch cwd."""
    return agent_workspace() / "loom.toml"


def load_loom_config() -> dict:
    """Load the agent workspace's ``loom.toml``; return ``{}`` on miss."""
    path = loom_config_path()
    if path.exists():
        with open(path, "rb") as fh:
            cfg = tomllib.load(fh)
        if isinstance(cfg, dict):
            _warn_retired_config_keys(cfg)
        return cfg
    return {}
