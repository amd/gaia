# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A model added from a Hugging Face link downloads on first use and answers.

Every other test of `gaia model add` mocks Hugging Face or Lemonade, so none can
see Lemonade refuse the registration a first chat sends. This one drives the
CLI against a real Lemonade: add a small GGUF from its link, chat with it (which
registers and downloads it), then remove it and check its download went too.

Opt in with GAIA_RUN_MODEL_ADD_LIVE=1. It needs a running Lemonade (set
LEMONADE_BASE_URL when it is not GAIA's default) and access to huggingface.co.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("GAIA_RUN_MODEL_ADD_LIVE") != "1",
    reason="set GAIA_RUN_MODEL_ADD_LIVE=1 to add and run a model on a real Lemonade",
)

REPO = "unsloth/Qwen3-0.6B-GGUF"
QUANT = "Q4_K_M"
MODEL_ID = f"user.Qwen3-0.6B-{QUANT}-GGUF"
SRC = Path(__file__).resolve().parents[2] / "src"


def _gaia(home: Path, *args: str, timeout: int) -> subprocess.CompletedProcess:
    """Run this checkout's `gaia` CLI with its own GAIA home."""
    env = {
        **os.environ,
        "GAIA_HOME": str(home),
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(SRC), os.environ.get("PYTHONPATH", "")) if p
        ),
        "PYTHONUTF8": "1",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "gaia.cli", *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    assert proc.returncode == 0, (
        f"`gaia {' '.join(args)}` exited {proc.returncode}\n"
        f"--- stdout\n{proc.stdout[-3000:]}\n--- stderr\n{proc.stderr[-3000:]}"
    )
    return proc


def _json(stdout: str) -> dict:
    return json.loads(stdout[stdout.index("{") :])


def _on_server(entry: dict) -> dict:
    """The model's row in Lemonade's catalog, found the way `gaia model remove` finds it."""
    from gaia.llm.custom_models import listed_entry
    from gaia.llm.lemonade_client import LemonadeClient

    catalog = LemonadeClient(verbose=False).list_models(show_all=True).get("data") or []
    name = listed_entry(catalog, entry)
    return next((m for m in catalog if m.get("id") == name), {})


def test_the_running_llamacpp_is_checked_against_the_shipped_list():
    """Else adding a model depends on GitHub answering, here and for users."""
    from gaia.llm.custom_models import llamacpp_release
    from gaia.llm.lemonade_client import LemonadeClient
    from gaia.llm.lemonade_model_support import LLAMACPP_ARCHITECTURES

    info = LemonadeClient(verbose=False).get_system_info()
    assert (
        llamacpp_release(info, None) in LLAMACPP_ARCHITECTURES
    ), "run python util/gen_lemonade_model_support.py"


def test_a_model_added_from_a_link_downloads_on_first_use_and_answers(tmp_path):
    home = tmp_path / "gaia_home"
    home.mkdir()
    added = _json(
        _gaia(
            home, "model", "add", REPO, "--quant", QUANT, "--json", timeout=180
        ).stdout
    )
    entry = added["model"]
    assert entry["id"] == MODEL_ID, added
    assert MODEL_ID in _gaia(home, "model", "list", timeout=60).stdout
    try:
        answer = _gaia(
            home,
            "llm",
            "--model",
            MODEL_ID,
            "What is the capital of France? Answer in one word.",
            timeout=1200,
        ).stdout
        assert "paris" in answer.lower(), answer[-2000:]
        row = _on_server(entry)
        assert row.get("downloaded") is True, row
    finally:
        try:
            _gaia(home, "model", "remove", MODEL_ID, timeout=300)
        finally:
            # `gaia llm` started a daemon for this home; leave none behind.
            _gaia(home, "daemon", "stop", timeout=120)
    assert MODEL_ID not in _gaia(home, "model", "list", timeout=60).stdout
    row = _on_server(entry)
    assert not row.get("downloaded"), row
