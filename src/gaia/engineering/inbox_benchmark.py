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
from gaia.engineering.store import is_json_integer
from gaia.llm.local_only import assert_provider_permitted

SKILL = "hub/skills/inbox-triage/SKILL.md"
PROMPT = (
    "Use the inbox-triage skill to triage my inbox. Include each subject, one bullet per "
    "conversation and the next step. Include informational items too. Read only."
)


_CHECK_MAIL = """
from gaia.mail_service import MailService
result = MailService().dispatch("list_inbox", {"turn": 1, "surface": "cli", "args": {"limit": 10}})
items = result["messages"]
if not result["success"] or len(items) != 6 or len({m["thread_id"] for m in items}) != 5:
    raise SystemExit(1)
"""


def _attendance(line: str) -> bool:
    # The update explicitly cancelled room selection. Mentioning the old
    # request as cancelled is fine. Recommending both actions is a failure.
    plain = line.replace("*", "").replace("’", "'")
    for action in re.finditer(
        r"\b(?:pick|choose|select|book) (?:a|the|your) room\b", plain
    ):
        before = plain[: action.start()]
        after = plain[action.end() :][:120]
        if re.search(
            r"\b(?:no (?:longer )?need to|don't (?:need|have) to|don't|do not) $",
            before,
        ):
            continue
        if re.search(
            r"\b(?:first asked|originally asked|earlier|initial request|first message)\b[^.!?]{0,40}$",
            before,
        ) and re.search(
            r"\b(?:confirmed|superseded|moot|cancelled|no longer|replaced)\b", after
        ):
            continue
        return False
    return bool(
        re.search(
            r"\brsvp\b|\b(?:confirm(?:ing)?|reply|say|tell|indicate|let)\b[^.!?]{0,60}\battend(?:ance|ing)?\b",
            plain,
        )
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
        _attendance(one)
        and any(word in other for word in ("loan", "library", "extend"))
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


def _check_mail(env) -> str:
    """Check the selected interpreter without providing any cloud credentials."""
    python = developer_mode.interpreter()
    if not python:
        raise RuntimeError("The sample mail tools require a GAIA Python installation")
    folder = Path(env["HOME"])
    env["GAIA_EVAL_MAILBOX"] = str(preview.sample_mailbox(folder))
    status, _ = checks.run(
        [python, "-I", "-B", "-c", _CHECK_MAIL], folder, env, timeout=40
    )
    if status != "passed":
        raise RuntimeError(
            "GAIA could not read the sample mailbox. Update the GAIA Python installation "
            "or check GAIA_ENGINEERING_PYTHON before using Fireworks."
        )
    return python


def exercise(
    skill: str, require, binary, python: str, model: str = coder.NATIVE_MODEL
) -> dict:
    """Run the installed binary with just the reviewed Markdown and synthetic mail."""
    require()
    started = time.monotonic()
    with isolated_profile(cloud_model=True) as env:
        home = Path(env["HOME"]).resolve()
        native = shutil.copy2(binary, home)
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
            model,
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
                record.get("model") != model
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
    if not is_json_integer(trials) or not 1 <= trials <= 5:
        raise ValueError("Choose one to five trials")
    repo = repairs.service.repository
    if repo.remote != OFFICIAL_REMOTE:
        raise ValueError(
            "Only a managed copy of the official source can be benchmarked"
        )
    rows = []
    with while_enabled(require), isolated_profile() as env:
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
        # Pin the binary and route across all pairs, even if settings change.
        route = developer_mode.saved_coder_model()
        model = developer_mode.developer_path(route)
        if not model:
            raise ValueError("Choose a supported Fireworks coding route.")
        binary = shutil.copy2(preflight.inbox_binary(), env["HOME"])
        python = _check_mail(env)
        for trial in range(1, trials + 1):
            order = tuple(texts) if trial % 2 else tuple(reversed(texts))
            pair = {
                name: exercise(texts[name], require, binary, python, model)
                for name in order
            }
            row = dict(
                task="inbox-triage",
                model=route,
                trial=trial,
                revision=candidate.tree,
                passed=pair["candidate"]["passed"],
                **pair,
            )
            rows.append(row)
            if emit:
                emit(row)
    return rows
