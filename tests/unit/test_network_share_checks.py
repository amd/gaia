# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
r"""Checks made before an approval decide about ``//host/share`` by its spelling.

Every filesystem call is replaced by one that fails the test when it is handed a
path on ``server.invalid``, so no test looks for that name on a network.
"""

from __future__ import annotations

import builtins
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import gaia.security as security
from gaia.agents.base.tool_grants import _is_network_path
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.canonical_path import is_off_this_pc
from gaia.security import PathValidator

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows share spellings")
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX path spellings")

HOST = "server.invalid"
SHARES = [
    f"//{HOST}/share/a.txt",
    f"\\\\{HOST}\\share\\a.txt",
    f"/\\{HOST}\\share\\a.txt",
    f"\\/{HOST}/share/a.txt",
    f"\\\\?\\UNC\\{HOST}\\share\\a.txt",
    f"//?/UNC/{HOST}/share/a.txt",
    f"\\\\.\\UNC\\{HOST}\\share\\a.txt",
    f"\\??\\UNC\\{HOST}\\share\\a.txt",
    f"\\\\?\\C:\\..\\UNC\\{HOST}\\share\\a.txt",
    f"\\\\?\\UNC\\localhost\\C$\\..\\..\\{HOST}\\share\\a.txt",
    f"\\\\.\\UNC\\localhost\\C$\\..\\..\\{HOST}\\share\\a.txt",
    f"\\??\\UNC\\localhost\\C$\\..\\..\\{HOST}\\share\\a.txt",
]
SLASHED = SHARES[0]

#: How a network path starts; `C:\\w\\@\\server.invalid` is a local name.
_LEAVES = re.compile(r"[\\/]{2}|[\\/]\?\?[\\/]")


@pytest.fixture
def touched(monkeypatch):
    """Paths on the share that reached the filesystem; the real call never sees one."""
    seen = []

    def watch(owner, name):
        real = getattr(owner, name)

        def guarded(*args, **kwargs):
            for arg in (*args, *kwargs.values()):
                if isinstance(arg, (str, bytes, os.PathLike)):
                    text = os.fsdecode(arg).lower()
                    if HOST in text and _LEAVES.match(text):
                        seen.append((name, os.fsdecode(arg)))
                        raise AssertionError(f"{name} was handed {arg!r}")
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, guarded)

    for name in ("stat", "lstat", "scandir", "listdir", "open", "access", "readlink"):
        watch(os, name)
    for name in (
        "realpath",
        "isdir",
        "isfile",
        "exists",
        "lexists",
        "islink",
        "getsize",
        "samefile",
    ):
        watch(os.path, name)
    for name in ("is_file", "is_dir", "exists", "resolve", "read_text"):
        watch(Path, name)
    watch(builtins, "open")
    watch(shutil, "which")

    def no_program(*args, **kwargs):
        if HOST in str(args) + str(kwargs):
            seen.append(("Popen", str(args)))
        raise AssertionError("nothing may run")

    monkeypatch.setattr(subprocess, "Popen", no_program)
    yield seen
    assert seen == []


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """The one folder the chat may use, which is also the current one."""
    fake = (tmp_path / "home").resolve()
    scope = fake / "scope"
    scope.mkdir(parents=True)
    (scope / "notes.txt").write_text("line 42 // comment\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake))
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(fake))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia_state"))
    monkeypatch.delenv("GAIA_ALLOWED_PATHS", raising=False)
    monkeypatch.setattr(security, "SECRET_DIRECTORIES", security._secret_directories())
    monkeypatch.setattr(security, "_system_temp_roots", lambda: set())
    monkeypatch.chdir(scope)
    return scope


@pytest.fixture
def host(folder):
    from gaia.agents.tools.shell_tools import ShellToolsMixin

    host = type("_Host", (ShellToolsMixin,), {})()
    host.path_validator = PathValidator(allowed_paths=[str(folder)])
    host.path_validator.set_access_prompt(lambda path: pytest.fail(f"asked: {path}"))
    return host


def _tier(host, command, working_directory=None):
    error, _ = host._line_verdict(command, working_directory)
    return None if error is None else error.get("tier")


# ── The spelling ─────────────────────────────────────────────────────────


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_a_share_is_recognised_by_its_spelling(touched, path):
    assert is_off_this_pc(path)
    assert _is_network_path(path)


@windows_only
@pytest.mark.parametrize(
    "path",
    [
        "C:\\w\\a.txt",
        "\\\\?\\C:\\w\\a.txt",
        "\\??\\C:\\w\\a.txt",
        "\\\\localhost\\C$\\w\\a.txt",
        "\\\\?\\UNC\\localhost\\C$\\w\\..\\a.txt",
        "a//b.txt",
        "/tmp/x",
        "https://example.com/a//b",
        "~/a.txt",
        "",
    ],
)
def test_a_path_on_this_pc_is_not_a_share(touched, path):
    assert not is_off_this_pc(path)


@windows_only
@pytest.mark.parametrize(
    "path",
    [
        "C:\\w\\a.txt",
        "\\\\?\\C:\\",
        "\\\\?\\C:\\w\\a.txt",
        "//./C:/w/a.txt",
        "\\\\?\\C:\\w\\.\\sub\\..\\a.txt",
    ],
)
def test_both_checks_keep_a_drive_path_local(touched, path):
    assert not is_off_this_pc(path)
    assert not _is_network_path(path)


#: Where a path leads by how it starts: (off this PC, a network path) while it stays
#: below its start, then once ``..`` leads above it.
_LOCAL, _OFF, _ADMIN = (False, False), (True, True), (False, True)
_STARTS = {
    # prefix kind: {place: (stays, climbs)}
    "none": {"C:": (_LOCAL, _LOCAL)},
    "share": {
        "C:\\w": (_OFF, _OFF),
        "localhost\\C$": (_ADMIN, _ADMIN),  # Windows stops ``..`` at the share here
        f"{HOST}\\share": (_OFF, _OFF),
    },
    "device": {
        "C:": (_LOCAL, _OFF),
        "localhost\\C$": (_OFF, _OFF),
        f"{HOST}\\share": (_OFF, _OFF),
    },
    "device share": {
        "C:\\w": (_OFF, _OFF),
        "localhost\\C$": (_ADMIN, _OFF),
        f"{HOST}\\share": (_OFF, _OFF),
    },
}
_PREFIXES = {
    "none": [""],
    "share": ["\\\\", "//", "/\\", "\\/"],
    "device": ["\\\\?\\", "\\\\.\\", "\\??\\", "//?/", "//./", "/??/", "\\/?\\"],
}
_PREFIXES["device share"] = [
    prefix + unc for prefix in _PREFIXES["device"] for unc in ("UNC\\", "unc/")
]
_STAYS = ["", "\\", "\\w\\a.txt", "\\w\\..\\a.txt", "\\w\\.\\v\\..\\..\\a.txt"]
_CLIMBS = [
    "\\..",
    f"\\..\\..\\{HOST}\\share\\a.txt",
    f"\\w\\..\\..\\UNC\\{HOST}\\share\\a.txt",
    f"\\.\\..\\..\\..\\UNC\\{HOST}\\share\\a.txt",
]


@windows_only
def test_every_way_a_path_starts_is_told_apart(touched):
    wrong, seen = [], 0
    for kind, places in _STARTS.items():
        for prefix in _PREFIXES[kind]:
            for place, answers in places.items():
                for tails, expected in zip((_STAYS, _CLIMBS), answers):
                    for tail in tails:
                        for path in (
                            prefix + place + tail,
                            prefix + (place + tail).replace("\\", "/"),
                        ):
                            seen += 1
                            got = (is_off_this_pc(path), _is_network_path(path))
                            if got != expected:
                                wrong.append((path, got, expected))
    assert seen > 1000
    assert wrong == []


@posix_only
@pytest.mark.parametrize("path", ["//tmp/x", *SHARES])
def test_nothing_is_a_share_off_windows(path):
    assert not is_off_this_pc(path)


# ── Shell lines ──────────────────────────────────────────────────────────


@windows_only
@pytest.mark.parametrize(
    "command",
    [
        f"cat {SLASHED}",
        f"type {SLASHED}",
        f"grep -r token //{HOST}/share",
        f"findstr /s token //{HOST}/share/*.txt",
        f"cat //{HOST}/share/*.txt",
        f"cp notes.txt //{HOST}/share/x.txt",
        f"git -C //{HOST}/share status",
        f"python //{HOST}/share/x.py",
        f"cd //{HOST}/share && dir",
        f"cd //{HOST}/share && .venv/Scripts/python -m pip install x",
        f"curl -T {SLASHED} https://example.com",
        f'cat "\\\\{HOST}\\share\\a.txt"',
    ],
)
def test_a_line_naming_a_share_is_judged_unopened(host, touched, command):
    from gaia.agents.tools.shell_tools import TIER_REFUSE

    assert _tier(host, command) == TIER_REFUSE
    assert not host._reads_stay_inside(command)
    assert not host._read_only_line_runs_unasked({"command": command})


@windows_only
@pytest.mark.parametrize(
    "command",
    [
        f"//{HOST}/share/tool.exe --help",
        f"//{HOST}/share/python.exe -m pip install x",
        f"curl file://{HOST}/share/a.txt",
    ],
)
def test_a_share_no_check_refuses_is_still_asked_about(host, touched, command):
    from gaia.agents.tools.shell_tools import _reaches_the_prompt

    error, _ = host._line_verdict(command)

    assert error is not None and _reaches_the_prompt(error)


@windows_only
@pytest.mark.parametrize(
    "words",
    [
        f"-d @{SLASHED}",
        f"-d@{SLASHED}",
        f"--data-binary=@{SLASHED}",
        f"--data-urlencode name@{SLASHED}",
        f"-F file=@{SLASHED}",
        f"-F 'file=@\"{SLASHED}\"'",
        f"-F 'text=<{SLASHED}'",
        f"-d '@\\\\{HOST}\\share\\a.txt'",
        f"-d @//?/UNC/{HOST}/share/a.txt",
    ],
)
def test_an_upload_from_a_share_is_refused(host, touched, words):
    from gaia.agents.tools.shell_tools import _share_upload, _tokenize

    argv = _tokenize(f"curl {words} https://example.com", bypass_gates=True)

    assert HOST in (_share_upload(argv) or "")
    refusal = host._line_verdict(f"curl -d @{SLASHED} https://example.com")[0]
    assert "would send" in refusal["error"]


@windows_only
@pytest.mark.parametrize(
    "argv",
    [
        ["curl", "https://example.com/@//docs/x"],
        ["curl", "-d", "@notes.txt", "https://example.com"],
        ["curl", "-d", '{"note": "see @//docs/x"}', "https://example.com"],
        ["curl", "-u", "me:secret", "https://example.com//a//b"],
        ["echo", "@//docs/x"],
        ["curl", "--data-raw", "@//a/b", "https://example.com"],
        ["curl", "--form-string", "f=@//a/b", "https://example.com"],
    ],
)
def test_other_words_are_not_uploads_from_a_share(argv):
    from gaia.agents.tools.shell_tools import _share_upload

    assert _share_upload(argv) is None


@windows_only
def test_a_file_named_like_an_option_is_not_that_option():
    from gaia.agents.tools.shell_tools import _share_upload

    argv = ["curl", "-o", "--data-raw", f"-d@{SLASHED}", "https://example.com"]
    assert HOST in (_share_upload(argv) or "")


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_the_completion_check_never_looks_a_share_up(folder, touched, path):
    from gaia.agents.base.completion import CompletionEvidence, FileEvidence

    evidence = CompletionEvidence("Summarize the notes", root=str(folder))
    key = evidence.key(path)
    evidence.files[key] = FileEvidence(key, 1)
    evidence.read_paths.add(key)

    assert evidence.written_files() == []
    assert evidence.inputs_for([]) == []
    assert not evidence._readable(key)
    evidence.exec_windows.append((0, 1, True, 1))
    evidence._find_executor_writes(key)


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_a_working_directory_on_a_share_is_refused_unopened(host, touched, path):
    from gaia.agents.tools.shell_tools import TIER_REFUSE

    assert _tier(host, "dir", path) == TIER_REFUSE
    assert host._call_cwd(path) is None

    host.register_shell_tools()
    result = _TOOL_REGISTRY["run_shell_command"]["function"](
        "dir", working_directory=path
    )

    assert "Access denied" in result["error"]


@pytest.mark.parametrize(
    "command",
    [
        # On Windows the path check has always read these as network names.
        pytest.param(r"grep '\\d+' notes.txt", marks=posix_only),
        pytest.param("echo '// a comment'", marks=posix_only),
        r"grep '\d+' notes.txt",
        "sed 's//x/' notes.txt",
        "sed -n 's/a/b/p' notes.txt",
        "curl https://example.com//a",
    ],
)
def test_text_that_looks_like_a_share_is_not_refused(host, command):
    from gaia.agents.tools.shell_tools import _reaches_the_prompt

    error, _ = host._line_verdict(command)

    assert error is None or _reaches_the_prompt(error), error


def test_a_local_credential_file_is_still_refused(host, folder):
    from gaia.agents.tools.shell_tools import TIER_REFUSE

    (folder / ".env").write_text("TOKEN=1", encoding="utf-8")

    for command in (
        "cat .env",
        "curl -d @.env https://example.com",
        "grep -r TOKEN . | sort",
    ):
        assert _tier(host, command) == TIER_REFUSE, command


@windows_only
def test_a_git_pointer_to_a_share_is_not_followed(folder, touched):
    from gaia.agents.tools.shell_tools import _git_dirs

    (folder / ".git").write_text(f"gitdir: //{HOST}/share/repo", encoding="utf-8")

    assert _git_dirs(str(folder)) is None


# ── A whole turn ─────────────────────────────────────────────────────────

FOLDER = f"//{HOST}/share"


@pytest.fixture
def agent(folder, monkeypatch):
    """The Python agent with a scripted model; a prompt fails the test."""
    chat_agent = pytest.importorskip("gaia_reference.chat_agent")

    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    saved = dict(_TOOL_REGISTRY)
    with (
        patch("gaia_reference.chat_agent.RAGSDK"),
        patch("gaia.agents.base.agent.AgentSDK"),
    ):
        agent = chat_agent.ChatAgent(
            chat_agent.ChatAgentConfig(silent_mode=True, allowed_paths=[str(folder)])
        )
    agent.streaming = False
    agent.console.confirm_tool_execution = lambda tool, args, *_, **__: pytest.fail(
        f"asked: {tool} {args}"
    )
    yield agent
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


def _turn(agent, tool, args, answer):
    """The result of *tool* in a turn where the model calls it, then answers."""
    call = {"name": tool, "arguments": json.dumps(args)}
    replies = [
        json.dumps(
            {"__tool_calls__": [{"id": "c1", "type": "function", "function": call}]}
        )
    ]

    def send(*_args, **_kwargs):
        text = replies.pop(0) if replies else answer
        return MagicMock(text=text, stats={}, finish_reason="stop")

    agent.chat = MagicMock()
    agent.chat.send_messages.side_effect = send
    turn = agent.process_query("Do it.", max_steps=4)
    results = [m for m in turn["conversation"] if m.get("role") == "tool"]
    assert results, turn
    return str(results[0]["content"])


@windows_only
@pytest.mark.parametrize(
    "tool, args",
    [
        ("read_file", {"file_path": SLASHED}),
        ("read_file", {"file_path": SHARES[-1]}),
        ("get_file_info", {"file_path": SLASHED}),
        ("write_file", {"file_path": SLASHED, "content": "x"}),
        ("write_file", {"file_path": f"{FOLDER}/a.py", "content": "x = 1"}),
        (
            "write_file",
            {"file_path": "a.txt", "content": "x", "project_dir": FOLDER},
        ),
        ("edit_file", {"file_path": SLASHED, "old_content": "a", "new_content": "b"}),
        (
            "edit_file",
            {
                "file_path": "a.txt",
                "old_content": "a",
                "new_content": "b",
                "project_dir": FOLDER,
            },
        ),
        ("list_files", {"path": FOLDER}),
        ("browse_directory", {"directory_path": FOLDER}),
        ("tree", {"path": FOLDER}),
        ("search_file", {"file_pattern": "*.txt", "directory": FOLDER}),
        ("search_directory", {"directory_name": "x", "search_root": FOLDER}),
        ("search_file_content", {"pattern": "x", "directory": FOLDER}),
        ("find_files", {"query": "x", "scope": FOLDER}),
        ("run_shell_command", {"command": f"cat {SLASHED}"}),
        ("run_shell_command", {"command": f"echo x > {SLASHED}"}),
        ("run_shell_command", {"command": "dir", "working_directory": FOLDER}),
        ("download_file", {"url": "https://example.com/a", "save_to": SLASHED}),
        ("download_file", {"url": "https://example.com/a", "save_to": FOLDER}),
        ("transcribe_media", {"file_path": SLASHED}),
        ("transcribe_media", {"file_path": "notes.txt", "output_path": SLASHED}),
        ("refine_transcript", {"transcript_path": SLASHED}),
        (
            "refine_transcript",
            {"transcript_path": "notes.txt", "output_path": SLASHED},
        ),
        ("analyze_transcript", {"transcript_path": SLASHED, "request": "Names?"}),
        ("export_transcript", {"transcript_path": SLASHED}),
        ("dictate_document", {"file_path": SLASHED}),
        (
            "dictate_document",
            {"file_path": "notes.txt", "output_path": f"{FOLDER}/a.mp3"},
        ),
    ],
)
def test_a_refused_call_is_never_looked_up_in_the_whole_turn(
    agent, touched, tool, args
):
    agent._web_client = MagicMock()

    result = _turn(agent, tool, args, f"I could not reach {SLASHED}, line 3.")

    assert f"network share of another computer ('{HOST}')" in result or (
        "Access denied" in result
    )
    agent._web_client.download.assert_not_called()


@windows_only
@pytest.mark.parametrize("path", [f"{FOLDER}/a.png", FOLDER, *SHARES])
def test_an_image_is_never_saved_to_a_share(host, touched, path):
    from gaia.sd.mixin import SDToolsMixin

    target, _, refusal = SDToolsMixin._image_output_destination(host, path)

    assert target is None and refusal["status"] == "error"


@windows_only
@pytest.mark.parametrize("path", [f"{FOLDER}/a.wav", FOLDER, *SHARES])
@pytest.mark.parametrize("tool", ["generate_music", "generate_sound_effect"])
def test_generated_audio_is_never_saved_to_a_share(host, touched, tool, path):
    from gaia.agents.tools.audio_generation_tools import AudioGenerationToolsMixin

    kind = {"generate_music": "acestep", "generate_sound_effect": "thinksound"}[tool]
    maker = type("_Maker", (AudioGenerationToolsMixin,), {})()
    maker.path_validator = host.path_validator
    saved = dict(_TOOL_REGISTRY)
    try:
        maker.init_audio_generation(str(Path.cwd()))
        maker.audio_gen_client = MagicMock()
        maker.audio_gen_client.list_models.return_value = {
            "data": [{"id": "m", "recipe": kind, "labels": ["audio-generation"]}]
        }
        result = _TOOL_REGISTRY[tool]["function"](
            prompt="rain", model="m", save_to=path
        )
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    assert result["status"] == "error"
    maker.audio_gen_client.generate_audio.assert_not_called()


# ── Skill tools ──────────────────────────────────────────────────────────

SKILLS = Path(__file__).resolve().parents[2] / "hub" / "skills"


@pytest.fixture
def skill_tools(host):
    """``use(name)`` binds a bundled skill's call and returns its tools."""
    from gaia.skills import context, parse_skill_file
    from gaia.skills.loader import register_skill_tools, unregister_skill_tools
    from gaia.skills.manager import ROOT_AGENT_BUNDLED

    saved, bound = dict(_TOOL_REGISTRY), []

    def use(name):
        skill = parse_skill_file(SKILLS / name)
        skill.root = ROOT_AGENT_BUNDLED
        tools = register_skill_tools(skill)
        call = context.bind(host, skill)
        call.__enter__()
        bound.append((call, name))
        return {key.split("/", 1)[1]: tool for key, tool in tools.items()}

    yield use
    for call, name in reversed(bound):
        call.__exit__(None, None, None)
        unregister_skill_tools(name)
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_a_skill_never_looks_a_share_up_to_refuse_it(host, touched, path):
    from gaia.skills import context
    from gaia.skills.errors import SkillPermissionError

    skill = SimpleNamespace(name="any", parsed_permissions=lambda: [])
    with context.bind(host, skill):
        for check in (context.check_read, context.check_write):
            with pytest.raises(SkillPermissionError):
                check(path)


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_a_log_on_a_share_is_never_looked_up(skill_tools, touched, path):
    triage = skill_tools("log-triage")["triage_logs"]
    quoted = f'"{path}"'
    log = Path("app.log")
    log.write_text("2025-03-04 00:00:00 ERROR disk full\n" * 20, encoding="utf-8")

    read = triage["function"](paths=[quoted])
    args = {"paths": [str(log.absolute())], "output_path": quoted}
    asked = triage["preflight"].prompt_args_of(args)
    written = triage["function"](**args)

    assert "No readable log files" in read["error"]
    assert not any(asked.values())
    assert written["output"]["written"] is False
    assert "was not written" in written["error"]


@windows_only
@pytest.mark.parametrize("path", [SLASHED, SHARES[1], SHARES[4], SHARES[-2]])
def test_a_deck_never_looks_a_share_up(skill_tools, folder, touched, path):
    tools = skill_tools("slide-decks")
    deck = str(folder / "deck.pptx")
    title = {"type": "title", "title": "Plan"}
    picture = [title, {"type": "image", "title": "Map", "path": path}]
    chart = [title, {"type": "chart", "title": "Sales", "data_path": path}]
    calls = [
        ("build_deck", {"outline": {"slides": picture}, "output_path": deck}),
        ("build_deck", {"outline": {"slides": chart}, "output_path": deck}),
        ("build_deck", {"outline": {"slides": [title]}, "output_path": f" {path}"}),
        ("add_slide", {"deck_path": path, "slide": title}),
        ("export_slide_image", {"deck_path": path}),
    ]
    for name, args in calls:
        asked = tools[name]["preflight"].prompt_args_of(args)
        assert not any(asked.values()), (name, args)
        assert tools[name]["function"](**args)["status"] == "error", (name, args)


@windows_only
@pytest.mark.parametrize("path", [SLASHED, SHARES[1], SHARES[4], SHARES[-2]])
def test_a_deck_check_never_looks_a_share_up(skill_tools, folder, touched, path):
    pytest.importorskip("pptx")
    tools = skill_tools("slide-decks")
    deck = str(folder / "deck.pptx")
    title = {"type": "title", "title": "Plan"}
    picture = [title, {"type": "image", "title": "Map", "path": path}]
    chart = [title, {"type": "chart", "title": "Sales", "data_path": path}]
    built = tools["build_deck"]["function"](
        outline={"slides": [title]}, output_path=deck
    )
    assert built["status"] != "error", built
    verify = tools["verify_deck"]["function"]
    for extra in (
        {"render_dir": path},
        {"outline": {"slides": picture}},
        {"outline": {"slides": chart}},
    ):
        assert verify(path=deck, render=False, **extra)["status"] == "error"


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_an_upload_from_a_share_is_refused_unopened(folder, touched, path, monkeypatch):
    from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin
    from gaia.browser import driver

    monkeypatch.setattr(driver, "installed", lambda: True)

    host = type("_Host", (BrowserUseToolsMixin,), {})()
    host.path_validator = PathValidator(allowed_paths=[str(folder)])
    saved = dict(_TOOL_REGISTRY)
    try:
        host.register_browser_use_tools()
        upload = _TOOL_REGISTRY["browser_upload"]["function"]
        result = upload(ref="e1", paths=[path])
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    assert "Upload blocked" in str(result)


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_a_share_is_never_an_edit_inside_the_workspace(folder, touched, path):
    from gaia.agents.base.console import edit_is_inside
    from gaia.skills.saves import _only_new

    validator = PathValidator(allowed_paths=[str(folder)])
    host = SimpleNamespace(path_validator=validator, allowed_paths=[str(folder)])

    assert edit_is_inside(str(folder / "new.txt"), (str(folder),))
    assert not edit_is_inside(path, (str(folder),))
    assert _only_new(host, [path]) == []


# ── Python code ──────────────────────────────────────────────────────────


@windows_only
@pytest.mark.parametrize("path", SHARES)
@pytest.mark.parametrize(
    "code",
    ["open({!r}).read()", "import os\nos.listdir({!r})", "open({!r}, 'w').write('x')"],
)
def test_python_naming_a_share_is_refused_unopened(host, folder, touched, path, code):
    from gaia.agents.base.credential_reads import python_credential_refusal
    from gaia.agents.base.python_scope import python_scope_refusal

    agent = SimpleNamespace(_read_validator=lambda: host.path_validator)
    args = {"code": code.format(path)}

    assert python_credential_refusal("run_python", args, [str(folder)]) is None
    refusal = python_scope_refusal(agent, "run_python", args, [str(folder)])

    assert refusal is not None and "Not run" in refusal["error"]


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_a_script_on_a_share_is_never_read_to_judge_it(host, folder, touched, path):
    from gaia.agents.base.credential_reads import python_credential_refusal
    from gaia.agents.base.denied_effects import effects_of_call, render_call
    from gaia.agents.base.python_scope import python_scope_refusal

    script = path.replace("a.txt", "a.py")
    args = {"file_path": script}
    agent = SimpleNamespace(_read_validator=lambda: host.path_validator)

    assert python_credential_refusal("execute_python_file", args, [str(folder)]) is None
    assert (
        python_scope_refusal(agent, "execute_python_file", args, [str(folder)]) is None
    )
    effects_of_call("execute_python_file", args, str(folder))
    render_call("execute_python_file", args)


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_a_share_named_in_code_is_not_a_folder_to_watch(folder, touched, path):
    jobs = pytest.importorskip("gaia_reference.python_jobs")
    local = str(folder / "out.txt")

    assert jobs.folders_named_in(f"a = {path!r}\nb = {local!r}") == [str(folder)]


@pytest.mark.parametrize(
    "code",
    [
        "# see //docs/x\nprint(7 // 2)",
        "import re\nprint(re.findall(r'\\\\d+', 'a1'))",
        "print('https://example.com//a')",
        "print(open('notes.txt').read())",
    ],
)
def test_ordinary_code_is_not_refused(host, folder, code):
    from gaia.agents.base.python_scope import python_scope_refusal

    agent = SimpleNamespace(_read_validator=lambda: host.path_validator)

    assert (
        python_scope_refusal(agent, "run_python", {"code": code}, [str(folder)]) is None
    )


# ── Grants, keys and snapshots ───────────────────────────────────────────


@windows_only
@pytest.mark.parametrize("path", SHARES)
def test_grants_and_records_leave_a_share_alone(host, touched, path):
    from gaia.agents.base.completion import _normalize_key
    from gaia.agents.base.extraction import read_snapshot
    from gaia.agents.base.tool_grants import _folder_grant_is_safe
    from gaia.agents.base.write_safety import lists_mcp_servers

    assert not lists_mcp_servers(path)
    assert not _folder_grant_is_safe(path, os.path.dirname(path))
    assert HOST in _normalize_key(path, os.getcwd())
    with pytest.raises(ValueError):
        read_snapshot(path, host.path_validator)


@windows_only
def test_a_protected_name_on_a_share_is_still_protected(folder, touched):
    word = f"//{HOST}/share/.env"

    assert security.credential_file_read(word, str(folder)) == word
