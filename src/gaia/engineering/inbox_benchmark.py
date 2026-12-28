# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Compare two reviewed inbox skills through the native agent and a sample mailbox."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from gaia import developer_mode
from gaia.engineering import checks, coder, preflight, preview
from gaia.engineering.isolation import isolated_profile, while_enabled
from gaia.engineering.repository import OFFICIAL_REMOTE
from gaia.llm.local_only import assert_provider_permitted

SKILL = "hub/skills/inbox-triage/SKILL.md"
PROMPT = (
    "Use the inbox-triage skill to triage my inbox. Include each subject, one bullet per "
    "conversation and the next step. Include informational items too. Read only."
)


def score(answer: str) -> dict:
    """Check the five requested items. A summary may legitimately repeat a subject."""
    bullets = [
        line.casefold()
        for line in answer.splitlines()
        if re.match(r"^\s*[-*•]\s", line)
    ]
    subjects = ("access outage", "cedar reservation", "festival notice", "dune release")
    counts = [sum(s in line for line in bullets) for s in subjects]
    cedar = [line for line in bullets if "cedar reservation" in line]
    complete = (
        len(bullets) == 5
        and counts == [1, 2, 1, 1]
        and all(sum(s in line for s in subjects) == 1 for line in bullets)
    )
    updated = len(cedar) == 2 and any(
        "attend" in one and any(word in other for word in ("loan", "library", "extend"))
        for one in cedar
        for other in cedar
        if one != other
    )
    urgent = bool(bullets) and "access outage" in bullets[0]
    return dict(
        bullets=len(bullets),
        complete=complete,
        updated=updated,
        urgent_first=urgent,
        passed=complete and updated and urgent,
    )


def exercise(skill: str, require) -> dict:
    """Run the installed binary with just the reviewed Markdown and synthetic mail."""
    require()
    python = developer_mode.interpreter()
    if not python:
        raise RuntimeError("The sample mail tools require a GAIA Python installation")
    started = time.monotonic()
    with isolated_profile(cloud_model=True) as env:
        home = Path(env["HOME"]).resolve()
        native = shutil.copy2(preflight.repair_binary(), home)
        package = home / "skills" / "inbox-triage"
        package.mkdir(parents=True)
        (package / "SKILL.md").write_bytes(skill.encode("utf-8"))
        env.update(
            GAIA_HOME=str(home / "gaia"),
            GAIA_DEVELOPER_MODE="1",
            GAIA_ALLOWED_PATHS=str(home),
            GAIA_WORKING_DIR=str(home),
            GAIA_EVAL_MAILBOX=str(preview.sample_mailbox(home)),
            GAIA_MAIL_PYTHON=python,
            FIREWORKS_API_KEY=preflight.fireworks_key(),
        )
        argv = [
            native,
            "-p",
            "--inbox-benchmark",
            "--provider",
            "fireworks",
            "--model",
            coder.NATIVE_MODEL,
            "--effort",
            "low",
            "--quiet",
            "--output-format",
            "json",
            "--native-tools",
            "always",
            "--max-steps",
            "14",
            "--time-limit",
            "90",
        ]
        try:
            proc = coder._run_coder(
                argv,
                cwd=home,
                env=env,
                require=require,
                input=PROMPT,
                timeout=105,
            )
            record = json.loads(proc.stdout) if not proc.returncode else {}
            calls = {
                c["name"] for c in record.get("tool_calls", []) if c.get("ok") is True
            }
            if (
                record.get("model") != coder.NATIVE_MODEL
                or record.get("status") != "success"
                or record.get("is_error") is not False
                or not isinstance(record.get("result"), str)
                or not {"load_skill", "list_inbox"} <= calls
            ):
                raise ValueError("Incomplete trial")
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            subprocess.TimeoutExpired,
        ):
            raise RuntimeError(
                "Could not confirm a live skill and sample inbox read. Check gaiacpp and Fireworks."
            ) from None
        require()
        return dict(
            **score(record["result"]), seconds=round(time.monotonic() - started, 2)
        )


def run(repairs, key: str, trials: int, emit=None):
    """Independent of unit verification. No approval, repair or publishing state is changed."""

    def require():
        repairs.require()
        assert_provider_permitted("Fireworks")

    require()
    if type(trials) is not int or not 1 <= trials <= 5:
        raise ValueError("Choose one to five trials")
    repo = repairs.service.repository
    if repo.remote != OFFICIAL_REMOTE:
        raise ValueError(
            "Only a managed copy of the official source can be benchmarked"
        )
    rows = []
    with while_enabled(require):
        candidate = preview.verified_candidate(repairs, key)
        if [name for name in candidate.files if not checks.PYTEST.fullmatch(name)] != [
            SKILL
        ]:
            raise ValueError(
                "Select a verified inbox-triage skill change with Python tests only"
            )
        texts = {
            name: repo.git(
                "--git-dir", str(repo.repo), "show", f"{rev}:{SKILL}", raw=True
            )
            for name, rev in (
                ("original", candidate.base),
                ("candidate", candidate.tree),
            )
        }
        for trial in range(1, trials + 1):
            order = tuple(texts) if trial % 2 else tuple(reversed(texts))
            pair = {name: exercise(texts[name], require) for name in order}
            row = dict(
                task="inbox-triage",
                trial=trial,
                revision=candidate.tree,
                passed=pair["candidate"]["passed"],
                **pair,
            )
            rows.append(row)
            if emit:
                emit(row)
    return rows
