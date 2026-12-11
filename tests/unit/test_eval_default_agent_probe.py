# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The eval lanes read the default agent id from a marked line, not raw output.

Both eval workflows set guard-loosening switches, and GAIA warns about them on
stderr. The lanes capture the probe with stderr merged in, so reading the whole
output as the agent id put the warning into it, and every lane stopped before
scoring a scenario. This runs each workflow's own probe the way the lane does.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from gaia.eval.config import DEFAULT_AGENT_TYPE

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = [
    ".github/workflows/eval_flagship.yml",
    ".github/workflows/eval_scenario_lane.yml",
]
MARKER = "DEFAULT_AGENT_TYPE="
PROBE = re.compile(r'\$agentProbe = \(& \$env:VENV_PY -c "([^"]+)" 2>&1')


def _probe_code(workflow: str) -> str:
    text = (ROOT / workflow).read_text(encoding="utf-8")
    found = PROBE.findall(text)
    assert len(found) == 1, f"{workflow}: expected one default-agent probe, got {found}"
    return found[0]


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_the_probe_reads_the_agent_through_a_security_warning(workflow):
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(ROOT / "src"), os.environ.get("PYTHONPATH", "")) if p
        ),
        # What the eval lanes set, and what makes GAIA warn on stderr.
        "GAIA_AUTO_APPROVE_TOOLS": "1",
        "GAIA_WEB_ALLOWED_HOSTS": "127.0.0.1",
    }
    proc = subprocess.run(
        [sys.executable, "-c", _probe_code(workflow)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
        check=True,
    )
    marked = [line for line in proc.stdout.splitlines() if line.startswith(MARKER)]
    assert marked, proc.stdout
    assert marked[-1][len(MARKER) :] == DEFAULT_AGENT_TYPE


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_the_lane_keeps_only_the_marked_line(workflow):
    text = (ROOT / workflow).read_text(encoding="utf-8")
    assert "Where-Object { $_ -like 'DEFAULT_AGENT_TYPE=*' }" in text
    assert "-replace '^DEFAULT_AGENT_TYPE=', ''" in text
