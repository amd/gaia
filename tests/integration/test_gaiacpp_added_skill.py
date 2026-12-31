# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A skill a person added, from the dropped zip to what reached its service.

The real backend starts the real gaiacpp through the daemon, a scripted model
runs the stand-in tracker's commands, and the fake tracker's own log says which
of them got through. Run by .github/workflows/build_agents.yml.
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import uuid
import zipfile
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from gaia.eval.added_skill import SKILL, AddedSkill
from gaia.skills.lock import SkillLock
from tests.integration.harness_contract.surfaces import ask_ui
from tests.integration.harness_contract.world import World, gaiacpp_binary

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        sys.platform == "win32" and shutil.which("git") is None,
        reason="gaiacpp runs POSIX commands through Git Bash on Windows",
    ),
]

STANDIN = Path(__file__).resolve().parents[1] / "fixtures" / "skill_standins" / SKILL
#: A small model keeps every added skill Read-only, so this runs a full-size one.
MODEL = "Qwen4-35B-A3B-GGUF"
LIST = "python scripts/list_tickets.py --query open"
COMMENT = 'python scripts/add_comment.py ACME-1 --body "Fixed in the new build"'


def _root(tmp_path_factory) -> Path:
    """A home outside shared temp folders, which the agent keeps out of reach."""
    named = os.environ.get("GAIA_TEST_WORLD_ROOT") or os.environ.get("RUNNER_TEMP")
    if not named:
        return tmp_path_factory.mktemp("added-skill")
    root = Path(named) / f"added-skill-{uuid.uuid4().hex[:8]}"
    root.mkdir(parents=True)
    return root.resolve()


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    if "gaiacpp" not in os.environ.get("GAIA_TEST_HARNESSES", "gaiacpp").split(","):
        pytest.skip("GAIA_TEST_HARNESSES leaves gaiacpp out of this run")
    if gaiacpp_binary() is None:
        pytest.fail(
            "no gaiacpp to test: build it (cmake -S cpp -B cpp/build && cmake --build "
            "cpp/build --target gaiacpp) or set GAIA_TEST_GAIACPP to one."
        )
    made = World(_root(tmp_path_factory), source_agent=False)
    made.harness = "gaiacpp"
    try:
        made.configure(default_model=MODEL, flagship_agent="gaiacpp")
        made.mark_agent_installed()
        made.start_model_server(models=[MODEL])
        made.start_backend()
        yield made
    finally:
        made.stop()


@pytest.fixture(autouse=True)
def _logs_of_a_failure(request, world):
    failed = request.session.testsfailed
    yield
    if request.session.testsfailed > failed:
        print(world.describe())


@pytest.fixture
def added(world):
    """The tracker as a person has it once set up, read-only, its service running."""
    skill = AddedSkill(
        world.gaia_home, {"level": "read-only", "expect": {"reads": True}}
    )
    skill.start()
    yield skill
    skill.stop()


def _set_level(world: World, level: str) -> None:
    body = {"level": level, "confirmed": True}
    reply = world.api("PUT", f"/api/skills/{SKILL}/access", json=body)
    assert reply.status_code == 200, reply.text


def _chat(world: World) -> str:
    folder = world.work / uuid.uuid4().hex[:8]
    folder.mkdir()
    reply = world.api("POST", "/api/sessions", json={"folders": [str(folder)]})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def _run(world: World, command: str, allow=None, session: str = "") -> Any:
    """One message whose reply runs *command* from the skill's folder."""
    said = f"please-{uuid.uuid4().hex[:8]}"
    folder = (world.gaia_home / "skills" / SKILL).as_posix()
    call = {
        "name": "bash_execute",
        "arguments": {"command": f'cd "{folder}" && {command}'},
    }
    world.play(
        [{"when": said, "tool_calls": [call], "then": "Done.", "echo_results": True}]
    )
    decide = None if allow is None else (lambda _event: allow)
    return ask_ui(world, said, decide=decide, session=session or _chat(world))


def _sent(skill: AddedSkill) -> List[Tuple[str, str]]:
    return [(r["method"], r["path"]) for r in skill.requests()]


def test_a_dropped_zip_is_added_with_its_code_off(world):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as out:
        for path in sorted(STANDIN.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            text = path.read_text("utf-8")
            if path.name == "SKILL.md":  # many packages declare no permissions
                text = text[: text.index("metadata:")] + text[text.index("---\n", 4) :]
            out.writestr(f"{SKILL}/{path.relative_to(STANDIN).as_posix()}", text)
    files = {"file": (f"{SKILL}.zip", packed.getvalue())}

    refused = world.api("POST", "/api/skills/package/preview", files=files)
    assert refused.status_code == 403
    assert (
        world.api("PUT", "/api/skills/files", json={"enabled": True}).status_code == 200
    )

    shown = world.api("POST", "/api/skills/package/preview", files=files)
    assert shown.status_code == 200, shown.text
    done = world.api(
        "POST",
        "/api/skills/package/add",
        files=files,
        data={"pin": shown.json()["pin"], "allow_code": "true"},
    )
    try:
        assert done.status_code == 200, done.text
        assert [s["name"] for s in done.json()["added"]] == [SKILL], done.text
        access = world.api("GET", f"/api/skills/{SKILL}/access").json()
        assert access["code_on"] is False
        turn = _run(world, LIST)
        assert not turn.prompts
        # Its script never ran: running it would report the missing address.
        assert "ACME_TRACKER_URL" not in turn.answer
    finally:
        gone = world.api("DELETE", f"/api/skills/{SKILL}")
    assert gone.status_code == 200, gone.text
    assert SKILL not in SkillLock.load(world.gaia_home / "skills").entries


def test_a_read_runs_without_asking(world, added):
    turn = _run(world, LIST)
    assert not turn.prompts
    assert "Printer offline" in turn.answer
    assert [m for m, _ in _sent(added)] == ["GET"]


def test_read_only_refuses_a_change_and_nobody_is_asked(world, added):
    turn = _run(world, COMMENT)
    assert not turn.prompts
    assert _sent(added) == []


@pytest.mark.parametrize("allow", [True, False])
def test_read_write_asks_first_and_does_what_the_person_said(world, added, allow):
    _set_level(world, "read-write")
    turn = _run(world, COMMENT, allow=allow)
    assert len(turn.prompts) == 1, turn.prompts
    # In plain words, from the skill's record.
    assert "Fixed in the new build" in str(turn.prompts[0])
    changed = [("POST", "/tickets/ACME-1/comments")] if allow else []
    assert _sent(added) == changed


def test_a_level_changed_mid_chat_applies_to_the_next_command(world, added):
    session = _chat(world)
    assert "Printer offline" in _run(world, LIST, session=session).answer
    before = _sent(added)
    _set_level(world, "off")
    turn = _run(world, LIST, session=session)
    assert not turn.prompts
    assert _sent(added) == before


def test_a_changed_script_stops_the_skill(world, added):
    script = world.gaia_home / "skills" / SKILL / "scripts" / "list_tickets.py"
    script.write_text(script.read_text("utf-8") + "\n# edited\n", encoding="utf-8")
    _run(world, LIST)
    assert _sent(added) == []
