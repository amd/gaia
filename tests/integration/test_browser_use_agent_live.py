# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A real model drives the live browser: open a page, click, read what appears.

test_browser_use_live.py proves the driver works in real Chromium, but nothing
proved a model picks the browser tools and uses them. This runs one headless
gaiacpp turn (`gaia -p --harness gaiacpp`) against a page on a local server whose
code word only appears after a click, and checks the answer carries it.

Opt in with GAIA_RUN_BROWSER_AGENT_LIVE=1. It needs the [browser] extra with
Chromium installed and a running Lemonade with the model downloaded:
Gemma-4-E4B by default, or the one GAIA_BROWSER_AGENT_LIVE_MODEL names.
"""

import base64
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("GAIA_RUN_BROWSER_AGENT_LIVE") != "1",
    reason="set GAIA_RUN_BROWSER_AGENT_LIVE=1 to drive the browser with a real model",
)

MODEL = os.environ.get("GAIA_BROWSER_AGENT_LIVE_MODEL") or "Gemma-4-E4B-it-GGUF"
ROOT = Path(__file__).resolve().parents[2]
ATTEMPTS = 2

# The word is only decoded on click, so no snapshot or fetch of the page has it.
PAGE = """<!doctype html><title>Vault</title><body>
<h1>Vault</h1>
<p id="out">The code word is hidden.</p>
<button id="reveal" onclick="document.getElementById('out').textContent =
  'The code word is ' + atob('{encoded}') + '.'">Reveal the code word</button>
</body>"""


_WORDS = (
    "marigold",
    "lantern",
    "harbor",
    "falcon",
    "juniper",
    "copper",
    "meadow",
    "orchid",
    "glacier",
    "thimble",
    "saffron",
    "walnut",
    "tundra",
    "pelican",
)


@pytest.fixture
def site(tmp_path):
    """A page on 127.0.0.1 and the code word it reveals."""
    # A word plus digits: hex runs like "dddf" get miscopied by the model.
    word = f"{secrets.choice(_WORDS)}{100 + secrets.randbelow(900)}"
    encoded = base64.b64encode(word.encode()).decode()
    (tmp_path / "index.html").write_text(
        PAGE.replace("{encoded}", encoded), encoding="utf-8"
    )

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(tmp_path), **kwargs)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html", word
    finally:
        server.shutdown()
        server.server_close()


def _env(home: Path) -> dict:
    return {
        **os.environ,
        "GAIA_HOME": str(home),
        "GAIA_MEMORY_DB": str(home / "memory.db"),
        "GAIA_CONFIG_DIR": str(home),
        "GAIA_CONFIG_FILE": str(home / "config.json"),
        "GAIA_BROWSER_PYTHON": sys.executable,
        # The page is on loopback, which the live browser refuses by default.
        "GAIA_BROWSER_ALLOW_PRIVATE": "1",
        "PYTHONPATH": os.pathsep.join(
            p
            for p in (
                str(ROOT / "src"),
                str(ROOT / "hub" / "agents" / "gaia" / "python"),
                os.environ.get("PYTHONPATH", ""),
            )
            if p
        ),
        "PYTHONUTF8": "1",
    }


def _turn(home: Path, prompt: str) -> dict:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gaia.cli",
            "-p",
            prompt,
            "--harness",
            "gaiacpp",
            "--model",
            MODEL,
            "--output-format",
            "json",
            "--verbose",
            "--dangerously-skip-permissions",
        ],
        env=_env(home),
        cwd=str(home),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    out = proc.stdout
    assert "{" in out, (
        f"`gaia -p` exited {proc.returncode} with no JSON\n"
        f"--- stdout\n{out[-3000:]}\n--- stderr\n{proc.stderr[-3000:]}"
    )
    return json.loads(out[out.index("{") :])


def _tools_called(record: dict) -> list:
    names = []
    for message in record.get("conversation") or []:
        for call in message.get("tool_calls") or []:
            names.append((call.get("function") or {}).get("name") or call.get("name"))
        if message.get("role") == "tool" and message.get("name"):
            names.append(message["name"])
    return [n for n in names if n]


def test_a_real_model_clicks_through_a_page_in_the_live_browser(tmp_path, site):
    url, word = site
    home = tmp_path / "home"
    home.mkdir()
    prompt = (
        f"Open {url} in the browser, click the button that reveals the code "
        "word, and tell me the code word in capital letters."
    )
    problems = []
    try:
        for n in range(1, ATTEMPTS + 1):
            record = _turn(home, prompt)
            tools = _tools_called(record)
            answer = record.get("result") or ""
            if not record.get("is_error") and word.upper() in answer:
                assert any(
                    t.startswith("browser_") for t in tools
                ), f"answered without the browser: {tools}"
                return
            problems.append(
                f"attempt {n}: status {record.get('status')}, tools {tools}, "
                f"error {record.get('error')!r}, answer {answer[-300:]!r}"
            )
    finally:
        # `gaia -p` started a daemon for this home; leave none behind.
        subprocess.run(
            [sys.executable, "-m", "gaia.cli", "daemon", "stop"],
            env=_env(home),
            capture_output=True,
            timeout=120,
            check=True,
        )
    pytest.fail(f"never read {word.upper()} off the page: " + " | ".join(problems))
