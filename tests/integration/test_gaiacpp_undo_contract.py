# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Undoing what a gaiacpp turn changed, through the Agent UI backend.

The real backend starts the real gaiacpp through the daemon, a scripted model
calls its file and shell tools, and the host's own routes list, diff and undo
the turn: gaiacpp writes the record, the backend's existing code reads it.
Run by .github/workflows/build_agents.yml on the gaiacpp it just built.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest

from tests.integration.harness_contract.surfaces import ask_print, ask_ui
from tests.integration.harness_contract.world import (
    SAVED_MODEL,
    World,
    _kill,
    gaiacpp_binary,
)

pytestmark = pytest.mark.integration

needs_posix_shell = pytest.mark.skipif(
    sys.platform == "win32" and shutil.which("git") is None,
    reason="gaiacpp runs POSIX commands through Git Bash on Windows",
)


def _root(tmp_path_factory) -> Path:
    """A home outside shared temp folders, which the agent never writes to."""
    named = os.environ.get("GAIA_TEST_WORLD_ROOT") or os.environ.get("RUNNER_TEMP")
    if not named:
        return tmp_path_factory.mktemp("undo")
    root = Path(named) / f"undo-contract-{uuid.uuid4().hex[:8]}"
    root.mkdir(parents=True)
    return root.resolve()


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    harnesses = os.environ.get("GAIA_TEST_HARNESSES", "gaiapy,gaiacpp").split(",")
    if "gaiacpp" not in harnesses:
        pytest.skip("GAIA_TEST_HARNESSES leaves gaiacpp out of this run")
    if gaiacpp_binary() is None:
        pytest.fail(
            "no gaiacpp to test: build it (cmake -S cpp -B cpp/build && cmake --build "
            "cpp/build --target gaiacpp) or set GAIA_TEST_GAIACPP to one."
        )
    made = World(_root(tmp_path_factory), source_agent=False)
    made.harness = "gaiacpp"
    try:
        made.configure(default_model=SAVED_MODEL, flagship_agent="gaiacpp")
        made.mark_agent_installed()
        made.start_model_server()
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


def _new_chat(world: World, **settings: Any):
    """A new chat working in an empty folder of its own: ``(session id, folder)``."""
    folder = world.work / f"مشروع one {uuid.uuid4().hex[:6]}"
    folder.mkdir()
    body = {"folders": [str(folder)], **settings}
    reply = world.api("POST", "/api/sessions", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()["id"], folder


@pytest.fixture
def chat(world):
    return _new_chat(world)


def _call(tool_name: str, **arguments: Any) -> Dict[str, Any]:
    return {"name": tool_name, "arguments": arguments}


def _turn(world: World, session: str, calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One message whose reply makes *calls*; returns the turn's record, or {}."""
    before = {t["turn_id"] for t in _turns(world, session)}
    said = f"please-{uuid.uuid4().hex[:8]}"
    world.play([{"when": said, "tool_calls": calls, "then": "Done."}])
    turn = ask_ui(world, said, decide=lambda _event: True, session=session)
    assert "Done." in turn.answer, turn.said
    new = [t for t in _turns(world, session) if t["turn_id"] not in before]
    assert len(new) <= 1
    return new[0] if new else {}


def _turns(world: World, session: str) -> List[Dict[str, Any]]:
    reply = world.api("GET", f"/api/sessions/{session}/changes")
    assert reply.status_code == 200, reply.text
    return reply.json()["turns"]


def _undo(
    world: World, session: str, turn: Dict[str, Any], force: bool = False, **options
):
    return world.api(
        "POST",
        f"/api/sessions/{session}/changes/{turn['turn_id']}/undo",
        json={"force": force, **options},
    )


def _files(folder: Path) -> Dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file()
    }


def _changes(turn: Dict[str, Any]) -> Dict[str, str]:
    return {Path(f["path"]).name: f["change"] for f in turn.get("files", [])}


def test_a_turn_is_undone_to_the_exact_bytes_after_a_restart(world, chat):
    session, folder = chat
    original = b"one\r\ntwo\n\x00\xff tail"
    (folder / "ملف قديم.txt").write_bytes(original)
    (folder / "notes.md").write_bytes(b"alpha\nbeta\n")

    turn = _turn(
        world,
        session,
        [
            _call("file_read", path=str(folder / "notes.md")),
            _call("file_write", path=str(folder / "ملف قديم.txt"), content="new"),
            _call(
                "file_edit",
                path=str(folder / "notes.md"),
                old_string="beta",
                new_string="gamma",
            ),
            _call("file_write", path=str(folder / "a" / "b" / "c.txt"), content="c"),
        ],
    )
    assert _changes(turn) == {
        "ملف قديم.txt": "edited",
        "notes.md": "edited",
        "c.txt": "created",
    }
    assert turn["message_id"], "the record is not linked to its answer"
    assert not turn["incomplete"]
    diff = world.api("GET", f"/api/sessions/{session}/changes/{turn['turn_id']}/diff")
    assert "+gamma" in diff.text and "-beta" in diff.text

    _kill(world.backend)
    world.start_backend()

    done = _undo(world, session, turn)
    assert done.status_code == 200, done.text
    assert _files(folder) == {
        "ملف قديم.txt": original,
        "notes.md": b"alpha\nbeta\n",
    }
    assert not (folder / "a").exists()


@needs_posix_shell
def test_a_shell_delete_and_rename_are_undone(world, chat):
    session, folder = chat
    before = {"gone.txt": b"g\r\n", "old name.txt": b"o", "sub/keep.txt": b"k"}
    for name, data in before.items():
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_bytes(data)
    turn = _turn(
        world,
        session,
        [_call("bash_execute", command="rm gone.txt && mv 'old name.txt' sub/new.txt")],
    )
    assert _files(folder) == {"sub/keep.txt": b"k", "sub/new.txt": b"o"}
    assert not turn["incomplete"], turn
    assert _undo(world, session, turn).status_code == 200
    assert _files(folder) == before


@needs_posix_shell
def test_edit_after_a_script_preserves_the_original_for_undo(world, chat):
    session, folder = chat
    path = folder / "sub" / "notes.txt"
    path.parent.mkdir()
    path.write_bytes(b"original")
    (folder / "fix.sh").write_bytes(b"printf formatted > notes.txt")
    turn = _turn(
        world,
        session,
        [
            _call("file_write", path=str(path), content="draft"),
            _call("bash_execute", command="cd sub && sh ../fix.sh"),
            _call(
                "file_edit", path=str(path), old_string="formatted", new_string="done"
            ),
        ],
    )
    assert path.read_bytes() == b"done"
    assert turn["incomplete"], "a script can have other side effects"
    assert _undo(world, session, turn).status_code == 200
    assert path.read_bytes() == b"original"


@needs_posix_shell
@pytest.mark.parametrize(
    "original", [True, False, None], ids=["original", "reviewed", "remove"]
)
def test_undo_after_rereading_a_script_rewrite(world, chat, original):
    session, folder = chat
    path = folder / "notes.txt"
    if original is not None:
        path.write_bytes(b"original")
    (folder / "fix.py").write_bytes(
        b"from pathlib import Path\nname = 'notes' + '.txt'\nPath(name).write_bytes(b'formatted')\n"
    )
    turn = _turn(
        world,
        session,
        [
            _call("file_write", path=str(path), content="draft"),
            _call(
                "bash_execute", command=f'"{Path(sys.executable).as_posix()}" fix.py'
            ),
            _call("file_read", path=str(path)),
            _call(
                "file_edit", path=str(path), old_string="formatted", new_string="done"
            ),
        ],
    )
    assert path.read_bytes() == b"done"
    assert turn["incomplete"]
    (file,) = turn["files"]
    assert file["turn_start"] == ("remove" if original is None else "restore")
    if original is False:
        assert _undo(world, session, turn).status_code == 200
        assert path.read_bytes() == b"formatted"
    else:
        result = _undo(world, session, turn, original_paths=[file["path"]])
        assert result.status_code == 200, result.text
        if original is None:
            assert not path.exists()
        else:
            assert path.read_bytes() == b"original"


REWRITE = b"import sys\nopen(sys.argv[1], 'wb').write(b'formatted')\n"


def _rewritten(folder: Path, name: str, reread: bool = True) -> List[Dict[str, Any]]:
    """GAIA writes *name*, a script it can't follow rewrites it, GAIA edits it."""
    path = folder / name
    (folder / "fix.py").write_bytes(REWRITE)
    python = Path(sys.executable).as_posix()
    return [
        _call("file_write", path=str(path), content="draft"),
        _call("bash_execute", command=f'"{python}" fix.py {name}'),
        *([_call("file_read", path=str(path))] if reread else []),
        _call("file_edit", path=str(path), old_string="formatted", new_string="done"),
    ]


def _undo_all(world: World, session: str, **options):
    return world.api("POST", f"/api/sessions/{session}/changes/undo", json=options)


def _copies(result) -> List[bytes]:
    return sorted(Path(p).read_bytes() for p in result.json()["kept_copies"])


@needs_posix_shell
@pytest.mark.parametrize("whole_chat", [False, True])
def test_undo_offers_each_original_and_saves_the_other_versions(
    world, chat, whole_chat
):
    session, folder = chat
    (folder / "a.txt").write_bytes(b"original")
    (folder / "b.txt").write_bytes(b"original b")
    calls = [c for n in ("a.txt", "b.txt", "new.txt") for c in _rewritten(folder, n)]
    turn = _turn(world, session, calls)
    changes = world.api("GET", f"/api/sessions/{session}/changes/total").json()
    offered = {Path(f["path"]).name: f for f in changes["files"]}
    assert {n: f["turn_start"] for n, f in offered.items()} == {
        "a.txt": "restore",
        "b.txt": "restore",
        "new.txt": "remove",
    }
    picked = [offered["a.txt"]["path"], offered["new.txt"]["path"]]
    if whole_chat:
        result = _undo_all(world, session, original_paths=picked)
        again = _undo_all(world, session)
    else:
        result = _undo(world, session, turn, original_paths=picked)
        again = _undo(world, session, turn)
    assert result.status_code == 200, result.text
    assert (folder / "a.txt").read_bytes() == b"original"
    assert (folder / "b.txt").read_bytes() == b"formatted"
    assert not (folder / "new.txt").exists()
    assert _copies(result) == [b"formatted", b"formatted", b"original b"]
    assert again.status_code == 409, again.text
    assert (folder / "b.txt").read_bytes() == b"formatted"


@needs_posix_shell
def test_undoing_over_a_rewrite_saves_it(world, chat):
    session, folder = chat
    path = folder / "notes.txt"
    path.write_bytes(b"original")
    turn = _turn(world, session, _rewritten(folder, path.name, reread=False))
    assert _undo(world, session, turn).json()["detail"]["status"] == "conflict"
    done = _undo(world, session, turn, force=True)
    assert path.read_bytes() == b"original"
    assert _copies(done) == [b"formatted"]


@needs_posix_shell
def test_undo_all_goes_back_past_a_formatter_in_a_later_turn(world, chat):
    session, folder = chat
    path = folder / "notes.txt"
    path.write_bytes(b"original")
    _turn(
        world,
        session,
        [
            _call("file_read", path=str(path)),
            _call("file_edit", path=str(path), old_string="original", new_string="one"),
        ],
    )
    _turn(world, session, _rewritten(folder, path.name))
    changes = world.api("GET", f"/api/sessions/{session}/changes/total").json()
    (listed,) = changes["files"]
    assert listed["turn_start"] == "restore"
    done = _undo_all(world, session, original_paths=[listed["path"]])
    assert done.status_code == 200, done.text
    assert path.read_bytes() == b"original"
    assert _copies(done) == [b"formatted"]


@needs_posix_shell
def test_three_turns_undo_all_restores_the_original(world, chat):
    session, folder = chat
    path = folder / "notes.txt"
    path.write_bytes(b"original")
    write, script, *edit = _rewritten(folder, path.name)
    for calls in ([write], [script], edit):
        _turn(world, session, calls)
    done = _undo_all(world, session)
    assert done.status_code == 200, done.text
    assert path.read_bytes() == b"original"
    assert _copies(done) == [b"formatted"]


def test_undo_all_saves_a_persons_edit_between_two_turns(world, chat):
    session, folder = chat
    path = folder / "notes.txt"
    path.write_bytes(b"original")
    _turn(world, session, [_call("file_write", path=str(path), content="one")])
    path.write_bytes(b"theirs")
    read = _call("file_read", path=str(path))
    _turn(world, session, [read, _call("file_write", path=str(path), content="two")])
    done = _undo_all(world, session)
    assert done.status_code == 200, done.text
    assert path.read_bytes() == b"original"
    assert _copies(done) == [b"theirs"]


@needs_posix_shell
def test_a_command_gaia_cannot_follow_says_undo_may_be_incomplete(world, chat):
    session, folder = chat
    (folder / "a.txt").write_bytes(b"a")
    read = _turn(world, session, [_call("bash_execute", command="cat a.txt")])
    assert read == {}, "a command that only reads is not a change"
    turn = _turn(
        world, session, [_call("bash_execute", command="sh -c 'echo b > made.txt'")]
    )
    assert turn["incomplete"]
    assert [u["kind"] for u in turn["untracked"]] == ["shell"]


@pytest.mark.parametrize("allow", [False, True])
def test_replacing_a_slide_deck_waits_for_approval(world, chat, allow):
    from pptx import Presentation

    session, folder = chat
    path = folder / "existing.pptx"
    Presentation().save(path)
    original = path.read_bytes()
    calls = [
        _call("load_skill", name="slide-decks"),
        _call(
            "run_skill_tool",
            skill="slide-decks",
            tool="build_deck",
            arguments={
                "outline": {"slides": [{"type": "title", "title": "Project plan"}]},
                "output_path": str(path),
            },
        ),
    ]
    said = f"replace-deck-{uuid.uuid4().hex[:8]}"
    world.play([{"when": said, "tool_calls": calls, "then": "Done."}])
    cards = []

    def decide(event):
        if "build_deck" not in json.dumps(event):
            return True
        cards.append(event)
        assert path.read_bytes() == original
        return allow

    turn = ask_ui(world, said, session=session, decide=decide)
    assert len(cards) == 1 and path.name in str(cards[0]), turn.events
    if allow:
        assert len(Presentation(path).slides) == 1, turn.events
        (record,) = _turns(world, session)
        assert record["incomplete"] and record["untracked"], record
    else:
        assert path.read_bytes() == original
        assert not _turns(world, session)


@pytest.mark.parametrize("mode", ["ask", "auto"])
@pytest.mark.parametrize("internet", [True, False])
def test_a_skill_tool_is_the_same_call_under_every_name(world, mode, internet):
    """Same card or refusal, same steps, same record: the name alone decides nothing."""
    from pptx import Presentation

    def outcome(name):
        session, folder = _new_chat(world)
        reply = world.api(
            "PUT", f"/api/chat/permissions/{session}", json={"mode": mode}
        )
        assert reply.status_code == 200, reply.text
        path = folder / "existing.pptx"
        Presentation().save(path)
        original = path.read_bytes()
        arguments = {
            "outline": {"slides": [{"type": "title", "title": "Project plan"}]},
            "output_path": str(path),
        }
        call = {
            "run_skill_tool": _call(
                "run_skill_tool",
                skill="slide-decks",
                tool="build_deck",
                arguments=arguments,
            ),
            "call_tool": {
                "name": "call_tool",
                "arguments": {"name": "slide-decks/build_deck", "arguments": arguments},
            },
        }.get(name) or _call(name, **arguments)
        _turn(world, session, [_call("load_skill", name="slide-decks")])
        if not internet:
            off = world.api(
                "PUT",
                f"/api/sessions/{session}/environment/internet",
                json={"on": False},
            )
            assert off.status_code == 200, off.text
        said = f"same-deck-{uuid.uuid4().hex[:8]}"
        world.play([{"when": said, "tool_calls": [call], "then": "Done."}])
        cards = []

        def decide(event):
            cards.append(event)
            return False

        turn = ask_ui(world, said, session=session, decide=decide)
        assert path.read_bytes() == original

        def plain(event):
            kept = {
                k: v
                for k, v in event.items()
                if k in ("type", "tool", "args", "success", "summary", "always_scope")
            }
            return json.dumps(kept, sort_keys=True).replace(folder.name[-6:], "ID")

        steps = [e for e in turn.events if str(e.get("type")).startswith("tool_")]
        # The backend displays the skill and its tool for every spelling of the call.
        assert [(s["type"], s["tool"]) for s in steps] == [
            ("tool_start", "slide-decks/build_deck"),
            ("tool_args", "slide-decks/build_deck"),
            ("tool_result", "slide-decks/build_deck"),
        ]
        assert steps[1]["args"] == arguments
        assert steps[2]["success"] is False
        records = [t["untracked"] for t in _turns(world, session)]
        return [plain(e) for e in cards], [plain(e) for e in steps], records

    expected = outcome("run_skill_tool")
    cards, _, _ = expected
    assert len(cards) == (1 if internet else 0), cards
    for name in ("slide-decks/build_deck", "build_deck", "call_tool"):
        assert outcome(name) == expected, name


def _deck(tool: str, **arguments: Any) -> List[Dict[str, Any]]:
    return [
        _call("load_skill", name="slide-decks"),
        _call("run_skill_tool", skill="slide-decks", tool=tool, arguments=arguments),
    ]


def test_auto_saves_and_extends_a_new_deck_without_asking(world, chat):
    from pptx import Presentation

    session, folder = chat
    mode = world.api("PUT", f"/api/chat/permissions/{session}", json={"mode": "auto"})
    assert mode.status_code == 200, mode.text
    mine, theirs = folder / "garden.pptx", folder / "theirs.pptx"
    Presentation().save(theirs)
    slide = {"type": "title", "title": "Our garden"}

    def cards(calls):
        said, asked = f"deck-{uuid.uuid4().hex[:8]}", []
        world.play([{"when": said, "tool_calls": calls, "then": "Done."}])
        turn = ask_ui(
            world, said, session=session, decide=lambda e: asked.append(e) or False
        )
        assert "Done." in turn.answer, turn.said
        return len(asked)

    outline = {"slides": [slide]}
    assert not cards(_deck("build_deck", outline=outline, output_path=str(mine)))
    assert not cards(_deck("add_slide", deck_path=str(mine), slide=slide))
    assert len(Presentation(mine).slides) == 2
    assert cards(_deck("add_slide", deck_path=str(theirs), slide=slide)) == 1
    assert len(Presentation(theirs).slides) == 0
    # Two answers made the deck. The declined edit never produced a file.
    creations = world.api("GET", "/api/my-work/creations").json()["items"]
    saves = [row for row in creations if row["session_id"] == session]
    assert [Path(row["path"]) for row in saves] == [mine, mine]
    assert saves[0]["message_id"] > saves[1]["message_id"]
    outputs = world.api("GET", f"/api/sessions/{session}/outputs").json()["items"]
    assert {Path(row["path"]) for row in outputs} == {mine}
    assert outputs[0]["state"] == "present"


def test_always_answers_the_next_deck_style_change_in_this_chat_only(world, chat):
    def scopes(session):
        said, asked = f"style-{uuid.uuid4().hex[:8]}", []
        calls = _deck("update_deck_prefs", feedback="use fewer words per slide")
        world.play([{"when": said, "tool_calls": calls, "then": "Done."}])
        turn = ask_ui(
            world, said, session=session, decide=lambda e: asked.append(e) or "always"
        )
        assert "Done." in turn.answer, turn.said
        return [card.get("always_scope") for card in asked]

    assert scopes(chat[0]) == ["run_skill_tool:slide-decks/update_deck_prefs"]
    assert scopes(chat[0]) == []
    assert len(scopes(_new_chat(world)[0])) == 1


def test_two_turns_on_one_file_undo_in_order(world, chat):
    session, folder = chat
    target = folder / "f.txt"
    target.write_bytes(b"0")
    first = _turn(world, session, [_call("file_write", path=str(target), content="1")])
    second = _turn(world, session, [_call("file_write", path=str(target), content="2")])
    refused = _undo(world, session, first)
    assert refused.status_code == 409, refused.text
    assert target.read_bytes() == b"2"
    assert _undo(world, session, second).status_code == 200
    assert target.read_bytes() == b"1"
    assert _undo(world, session, first).status_code == 200
    assert target.read_bytes() == b"0"


def test_a_private_chat_can_be_undone_too(world):
    session, folder = _new_chat(world, private=True)
    (folder / "f.txt").write_bytes(b"0")
    turn = _turn(
        world, session, [_call("file_write", path=str(folder / "f.txt"), content="1")]
    )
    assert _undo(world, session, turn).status_code == 200
    assert (folder / "f.txt").read_bytes() == b"0"


def test_deleting_the_chat_deletes_its_copies(world, chat):
    session, folder = chat
    (folder / "f.txt").write_bytes(b"0")
    _turn(
        world, session, [_call("file_write", path=str(folder / "f.txt"), content="1")]
    )
    copies = world.gaia_home / "snapshots" / session
    assert copies.is_dir()
    assert not [p for p in folder.rglob("*") if p.name != "f.txt"]
    assert world.api("DELETE", f"/api/sessions/{session}").status_code == 200
    assert not copies.exists()


def test_a_headless_run_records_nothing(world):
    kept = {p.name for p in (world.gaia_home / "snapshots").glob("*")}
    target = world.work / f"headless-{uuid.uuid4().hex[:6]}.txt"
    said = f"write-{uuid.uuid4().hex[:8]}"
    calls = [_call("file_write", path=str(target), content="x")]
    world.play([{"when": said, "tool_calls": calls, "then": "Done."}])
    turn = ask_print(world, said)
    assert turn.exit_code == 0, turn.said
    assert target.read_text("utf-8") == "x"
    assert {p.name for p in (world.gaia_home / "snapshots").glob("*")} == kept
