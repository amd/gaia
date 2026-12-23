# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Register (or remove) the ``gaia_mcp`` stub servers for the flagship agent.

``install`` merges two entries into the MCP server list the agent reads
(``$GAIA_HOME/mcp_servers.json``, else ``~/.gaia/mcp_servers.json``) and activates
them for the flagship in ``connectors/activations.json`` under the same home — the two
things ChatAgent reads before it surfaces an MCP server's tools:

- ``acme_orders``   → ``mcp_acme_orders_lookup_order`` (answers)
- ``acme_shipping`` → ``mcp_acme_shipping_track_shipment`` (always fails)

``remove`` deletes exactly those entries and leaves everything else in both
files untouched, so it is safe on a developer machine with real servers.

Run ``install`` before the ``gaia_mcp`` category and ``remove`` right after:
each session builds a fresh agent that reads the config, so the stub joins
every session in between. The command uses this interpreter, so run it from
the eval's venv.

    python tests/fixtures/gaia/mcp_stub/stage_mcp_stub.py install
    python tests/fixtures/gaia/mcp_stub/stage_mcp_stub.py remove
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

# Import this checkout's gaia, not whichever one is editable-installed: an older
# install can still ignore GAIA_HOME and write the developer's real ~/.gaia.
_REPO_SRC = Path(__file__).resolve().parents[4] / "src"
if str(_REPO_SRC) not in sys.path:
    sys.path.insert(0, str(_REPO_SRC))

import gaia  # noqa: E402
from gaia.config import mcp_servers_path  # noqa: E402
from gaia.connectors.activations import (  # noqa: E402
    activate_agent,
    activations_path,
    deactivate_agent,
)

STUB = Path(__file__).resolve().parent / "acme_mcp.py"

#: Registry id the flagship carries in the Agent UI backend (registry.py).
FLAGSHIP_AGENT_ID = "installed:gaia"

SERVERS = {"acme_orders": "orders", "acme_shipping": "shipping"}


def _check_own_checkout() -> None:
    if os.environ.get("GAIA_ALLOW_EXTERNAL_IMPORTS"):
        return
    loaded = Path(gaia.__file__).resolve()
    if not loaded.is_relative_to(_REPO_SRC):
        raise SystemExit(
            f"stage_mcp_stub imported gaia from {loaded}, not this checkout's "
            f"{_REPO_SRC}. Run it from this checkout, or set "
            "GAIA_ALLOW_EXTERNAL_IMPORTS=1 to stage with an installed gaia."
        )


def _check_inside_gaia_home(paths) -> None:
    home = os.environ.get("GAIA_HOME")
    if not home:
        return
    root = Path(home).resolve()
    outside = [p for p in paths if not Path(p).resolve().is_relative_to(root)]
    if outside:
        raise SystemExit(
            f"GAIA_HOME is {root}, but staging would write "
            f"{', '.join(str(p) for p in outside)}. Refusing, so a developer's "
            "real settings stay untouched. That path must follow GAIA_HOME."
        )


def _write_paths() -> list:
    _check_own_checkout()
    paths = [_config_path(), activations_path()]
    _check_inside_gaia_home(paths)
    return paths


def _config_path() -> Path:
    # The agent's own resolver, so an eval under GAIA_HOME stages where it reads.
    return mcp_servers_path()


def _read_config(path: Path) -> dict:
    if not path.exists():
        return {"mcpServers": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(
            f"{path} is not valid JSON ({exc}); fix or move it, then re-run."
        ) from exc
    if not isinstance(data, dict):
        raise SystemExit(f"{path} must hold a JSON object; fix or move it.")
    return data


def _servers_key(data: dict) -> str:
    # Mirror MCPConfig: `mcpServers` wins, `servers` is the legacy spelling.
    return "servers" if "servers" in data and "mcpServers" not in data else "mcpServers"


def _write_config(path: Path, data: dict) -> None:
    # Atomic: a crash mid-write must not corrupt a developer's real config.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def install() -> None:
    path = _write_paths()[0]
    data = _read_config(path)
    servers = data.setdefault(_servers_key(data), {})
    for name, persona in SERVERS.items():
        servers[name] = {
            "command": sys.executable,
            "args": [str(STUB), "--server", persona],
        }
    _write_config(path, data)
    for name in SERVERS:
        activate_agent(name, FLAGSHIP_AGENT_ID)
    print(f"staged {sorted(SERVERS)} -> {path} (active for {FLAGSHIP_AGENT_ID})")


def remove() -> None:
    path = _write_paths()[0]
    if path.exists():
        data = _read_config(path)
        servers = data.get(_servers_key(data), {})
        for name in SERVERS:
            servers.pop(name, None)
        _write_config(path, data)
    for name in SERVERS:
        deactivate_agent(name, FLAGSHIP_AGENT_ID)
    print(f"removed {sorted(SERVERS)} from {path}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["install", "remove"])
    action = parser.parse_args(argv).action
    install() if action == "install" else remove()
    return 0


if __name__ == "__main__":
    sys.exit(main())
