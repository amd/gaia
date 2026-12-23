# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The desktop app's log masking, pinned to ``gaia.log_reader``.

``services/log-redaction.cjs`` masks the logs "Save diagnostics" bundles after
the backend has died, when Python can't. A pattern added only to Python would
leave that credential readable in a file made to be shared.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from gaia import log_reader

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "src" / "gaia" / "apps" / "webui" / "services" / "log-redaction.cjs"

_RUN = """
const h = require(process.argv[1]);
const { text, secrets, env } = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify({
  redactions: h.REDACTIONS, placeholders: h.PLACEHOLDER_KEYS, envPattern: h.SECRET_ENV_PATTERN,
  masked: h.redact(text, secrets), envSecrets: h.envSecrets(env),
}));
"""

_FILLER = "a1B2c3D4" * 4
LOG = "\n".join(
    [
        "2026-12-01 | INFO | n_tokens = 512, token: 1 '<eos>'",
        f"Authorization: Bearer {_FILLER}",
        f"sent bearer {_FILLER} to the server",
        "lemond --api-key abc123 --port 13305",
        '{"api_key": "abc-123", "hf_token": "x-y-z"}',
        "api_key: {not masked}",
        "token=abc123&next=1",
        "GET /callback?code=abc123&state=xyz HTTP/1.1",
        f"hf_{_FILLER} sk-{_FILLER} ghp_{_FILLER} xoxb-{_FILLER}",
        "password:",
        "next line stays",
        "key from the store: named-secret-1, on lemonade",
        "naïve café — ünïcode stays",
        "",
    ]
)
SECRETS = ["named-secret-1", "lemonade", "abc"]
ENV = {"MY_API_KEY": " env-secret ", "HF_TOKEN": "short", "PATH": "/usr/bin/env"}


@pytest.fixture(name="js", scope="module")
def _js():
    node = shutil.which("node")
    if node is None:
        pytest.skip("needs node to run the desktop app's helper")
    out = subprocess.run(
        [node, "-e", _RUN, str(HELPER)],
        input=json.dumps({"text": LOG, "secrets": SECRETS, "env": ENV}),
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)


def test_patterns_match_python(js):
    python = [
        [
            pattern.pattern.removeprefix("(?i)").replace('\\"', '"'),
            "gi" if pattern.flags & re.IGNORECASE else "g",
            replacement.replace(r"\1", "$1"),
        ]
        for pattern, replacement in log_reader._REDACTIONS
    ]
    assert (
        js["redactions"] == python
    ), f"{HELPER.relative_to(REPO)} differs from gaia.log_reader._REDACTIONS"
    assert js["placeholders"] == sorted(log_reader._PLACEHOLDER_KEYS)
    assert js["envPattern"] == log_reader._SECRET_ENV_RE.pattern


def test_a_log_is_masked_as_python_masks_it(js):
    expected = log_reader.redact_lines(LOG.encode("utf-8"), SECRETS).decode("utf-8")
    assert js["masked"] == expected
    for secret in ("abc123", "abc-123", _FILLER, "named-secret-1"):
        assert secret not in js["masked"]


def test_env_secrets_match_python(js, monkeypatch):
    monkeypatch.setattr(log_reader.os, "environ", ENV)
    assert js["envSecrets"] == log_reader.env_secrets() == ["env-secret"]
