# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What a person on their phone does in the DM beyond asking a question:
getting files back, starting over, replying to a message, asking for help."""

from __future__ import annotations

import logging
import os
import time

import pytest

from gaia.messaging import bridge
from gaia.messaging.discord import adapter as da
from gaia.messaging.discord import state

from .test_discord_adapter import _prompt, make, message


@pytest.fixture(autouse=True)
def gaia_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path))
    return tmp_path


def _turn(ad, clock, text="do it", **kwargs):
    ad.handle_message(message(clock, text, **kwargs))
    return ad._agent().turns[-1]


def _files(ad):
    return [m["file_path"] for m in ad.transport.sent if m["file_path"]]


def _texts(ad):
    return [m["text"] for m in ad.transport.sent]


# ----------------------------------------------------------------------
# Files come back
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool,key",
    [
        ("take_screenshot", "file_path"),
        ("generate_image", "image_path"),
        ("generate_music", "audio_path"),
    ],
)
def test_a_file_a_tool_makes_is_sent(tmp_path, tool, key):
    made = tmp_path / "made.png"
    made.write_bytes(b"\x89PNG")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock)
    ad._on_agent_event({"type": "tool_call", "tool": tool, "args": {}}, turn)
    ad._on_agent_event(
        {"type": "tool_result", "data": {"status": "success", key: str(made)}}, turn
    )
    assert _files(ad) == [made.resolve()]


def test_a_failed_tool_sends_nothing(tmp_path):
    stale = tmp_path / "old.png"
    stale.write_bytes(b"x")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock)
    ad._on_agent_event({"type": "tool_call", "tool": "take_screenshot"}, turn)
    ad._on_agent_event(
        {"type": "tool_result", "data": {"status": "error", "file_path": str(stale)}},
        turn,
    )
    assert _files(ad) == []


def test_a_path_in_another_tools_result_is_not_sent(tmp_path):
    """read_file names the file it read; reading is not asking for it."""
    seen = tmp_path / "notes.txt"
    seen.write_text("x")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock)
    ad._on_agent_event({"type": "tool_call", "tool": "read_file"}, turn)
    ad._on_agent_event(
        {"type": "tool_result", "data": {"status": "success", "file_path": str(seen)}},
        turn,
    )
    assert _files(ad) == []


def test_the_reply_can_ask_for_an_existing_file(tmp_path):
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me my resume")
    answer = f"Here it is.\n[[send: {resume}]]\nAnything else?"
    ad._on_agent_event({"type": "final", "answer": answer}, turn)
    assert _files(ad) == [resume.resolve()]
    shown = _texts(ad)[-2]
    assert _texts(ad)[-1].startswith("Here's"), "the file follows the words"
    assert (
        "[[send" not in shown and "Here it is." in shown and "Anything else?" in shown
    )


def test_a_reply_that_is_only_a_file_still_says_something(tmp_path):
    doc = tmp_path / "a.txt"
    doc.write_text("x")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    ad._on_agent_event({"type": "final", "answer": f"[[send: `{doc}`]]"}, turn)
    assert _files(ad) == [doc.resolve()]
    assert _texts(ad)[-1] == "-# Sent."


@pytest.mark.parametrize("only_file", [True, False])
def test_a_failed_final_file_send_posts_a_warning(
    tmp_path, monkeypatch, caplog, only_file
):
    """A file the user asked for is a final answer, not a mid-stream edit."""
    doc = tmp_path / "a.txt"
    doc.write_text("x")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    original = ad.transport.send

    def fail_file(channel_id, text, **kwargs):
        if kwargs.get("file_path"):
            raise RuntimeError("upload rejected")
        return original(channel_id, text, **kwargs)

    monkeypatch.setattr(ad.transport, "send", fail_file)
    answer = f"[[send: `{doc}`]]"
    if not only_file:
        answer = f"Here it is.\n{answer}\nDone."
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.discord.adapter"):
        ad._on_agent_event({"type": "final", "answer": answer}, turn)

    assert _files(ad) == []
    assert da.FINAL_DELIVERY_WARNING in _texts(ad)
    if only_file:
        assert "-# Sent." not in _texts(ad)
    assert "upload rejected" not in da.FINAL_DELIVERY_WARNING
    assert any(
        record.levelno == logging.WARNING
        and "Could not finish the Discord reply" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize("only_file", [True, False])
def test_a_refused_file_with_a_failed_note_posts_a_warning(
    tmp_path, monkeypatch, caplog, only_file
):
    """A rejected file only counts as delivered when its refusal note lands."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    doc = tmp_path / "outside.txt"
    doc.write_text("x")
    ad, clock = make(upload_roots=[str(allowed)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    original = ad.transport.send
    attempted = []

    def fail_note(channel_id, text, **kwargs):
        attempted.append(text)
        if text.startswith("-# Not sent:"):
            raise RuntimeError("note rejected")
        return original(channel_id, text, **kwargs)

    monkeypatch.setattr(ad.transport, "send", fail_note)
    answer = f"[[send: `{doc}`]]"
    if not only_file:
        answer = f"Here it is.\n{answer}\nDone."
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.discord.adapter"):
        ad._on_agent_event({"type": "final", "answer": answer}, turn)

    assert any(text.startswith("-# Not sent:") for text in attempted)
    assert da.FINAL_DELIVERY_WARNING in _texts(ad)
    if only_file:
        assert "-# Sent." not in _texts(ad)
    assert "note rejected" not in da.FINAL_DELIVERY_WARNING
    assert any(
        record.levelno == logging.WARNING
        and "Could not finish the Discord reply" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize(
    "name,why",
    [
        ("id_rsa", "key or password"),
        ("server.pem", "key or password"),
        (".env", "key or password"),
        ("missing.txt", "not a file"),
    ],
)
def test_a_file_that_must_not_leave_is_refused_out_loud(tmp_path, name, why):
    if name != "missing.txt":
        (tmp_path / name).write_text("secret")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    ad._on_agent_event(
        {"type": "final", "answer": f"[[send: {tmp_path / name}]]"}, turn
    )
    assert _files(ad) == []
    assert any("Not sent" in t and why in t for t in _texts(ad)), _texts(ad)


def test_a_file_outside_the_allowed_folders_is_refused(tmp_path):
    outside = tmp_path / "elsewhere" / "a.txt"
    outside.parent.mkdir()
    outside.write_text("x")
    allowed = tmp_path / "home"
    allowed.mkdir()
    ad, clock = make(upload_roots=[str(allowed)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    ad._on_agent_event({"type": "final", "answer": f"[[send: {outside}]]"}, turn)
    assert _files(ad) == []
    assert any("outside the folders" in t for t in _texts(ad))


def test_one_reply_cannot_flood_the_dm(tmp_path):
    lines = []
    for i in range(da.MAX_SENDS_PER_REPLY + 3):
        item = tmp_path / f"f{i}.txt"
        item.write_text("x")
        lines.append(f"[[send: {item}]]")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    ad._on_agent_event({"type": "final", "answer": "\n".join(lines)}, turn)
    assert len(_files(ad)) == da.MAX_SENDS_PER_REPLY


def test_the_agent_is_told_how_to_send_a_file():
    assert "[[send:" in da.DISCORD_REPLY_NOTE
    assert da.SEND_MARK.search("[[send: C:\\Users\\me\\a b.pdf]]").group(1) == (
        "C:\\Users\\me\\a b.pdf"
    )
    assert da.SEND_MARK.search("see [[send: x]] inline") is None


# ----------------------------------------------------------------------
# New chat, help, retry, reply
# ----------------------------------------------------------------------


@pytest.mark.parametrize("words", ["new chat", "Start over.", "  NEW CONVERSATION "])
def test_new_chat_clears_the_conversation_and_says_so(words):
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock, words)
    assert turn.control == bridge.CONTROL_CLEAR_HISTORY and turn.text == ""
    ad._on_agent_event({"type": "final", "answer": ""}, turn)
    assert _texts(ad)[-1] == da.NEW_CHAT_REPLY


def test_new_chat_inside_a_sentence_is_a_question():
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock, "how do I start over in git?")
    assert turn.control == "" and "start over in git" in turn.text


def test_help_is_answered_without_the_model():
    ad, clock = make()
    ad.on_ready()
    ad.handle_message(message(clock, "help"))
    assert ad._agent().turns == []
    assert _texts(ad)[-1] == da.HELP_TEXT
    assert len(da.HELP_TEXT) < da.DISCORD_MESSAGE_LIMIT
    for word in ("stop", "new chat", "retry", "always"):
        assert word in da.HELP_TEXT


def test_retry_reruns_the_request_an_expired_approval_ended():
    ad, clock = make(confirm_timeout=0.05)
    ad.on_ready()
    _prompt(ad, clock)
    deadline = time.time() + 15
    while time.time() < deadline and not any(
        "retry" in e[2] for e in ad.transport.edits
    ):
        time.sleep(0.02)
    assert "Send **retry**" in ad.transport.edits[-1][2]
    clock.now += 1
    ad.handle_message(message(clock, "retry"))
    assert "clean up" in ad._agent().turns[-1].text


def test_retry_with_nothing_expired_is_just_a_message():
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock, "retry")
    assert "retry" in turn.text


def test_another_message_forgets_the_expired_request():
    ad, clock = make()
    ad.on_ready()
    ad._retry_question = "delete build/"
    _turn(ad, clock, "what time is it?")
    clock.now += 1
    turn = _turn(ad, clock, "retry")
    assert "delete build/" not in turn.text


def test_a_discord_reply_carries_what_it_replies_to():
    ad, clock = make()
    ad.on_ready()
    quoted = "Option B: move the files\ninto an archive folder. " + "x" * 900
    turn = _turn(ad, clock, "do this one", reply_to=quoted)
    assert 'Replying to this earlier message: "Option B: move the files into' in (
        turn.text
    )
    assert "do this one" in turn.text
    assert len(turn.text) < len(quoted) + 600, "the quote is clipped"


# ----------------------------------------------------------------------
# Housekeeping
# ----------------------------------------------------------------------


def test_old_shared_files_are_removed_at_start():
    folder = state.inbox_dir()
    folder.mkdir(parents=True, exist_ok=True)
    old, fresh = folder / "old.pdf", folder / "fresh.pdf"
    old.write_text("x")
    fresh.write_text("x")
    long_ago = time.time() - da.INBOX_KEEP_SECONDS - 60
    os.utime(old, (long_ago, long_ago))
    ad, _clock = make()
    ad._prune_inbox()
    assert not old.exists() and fresh.exists()


def test_a_long_line_is_cut_at_a_space_not_inside_a_link():
    link = "https://example.com/" + "a" * 60
    line = " ".join([link] * 80)
    chunks = da.split_message(line)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= da.DISCORD_MESSAGE_LIMIT
        for word in chunk.split():
            assert word == link, "a link was split across messages"


def test_the_first_answer_after_a_restart_says_the_chat_was_forgotten():
    state.write_status(state.STATE_STOPPED, last_message_id="41")
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock, "delete it from that folder")
    ad._on_agent_event({"type": "final", "answer": "Which folder?"}, turn)
    assert _texts(ad)[-1].endswith(da.FORGOT_NOTICE)
    clock.now += 1
    turn = _turn(ad, clock, "the files one")
    ad._on_agent_event({"type": "final", "answer": "Done."}, turn)
    assert da.FORGOT_NOTICE not in _texts(ad)[-1], "said once"


def test_a_first_ever_start_has_nothing_to_forget():
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock)
    ad._on_agent_event({"type": "final", "answer": "Hello."}, turn)
    assert da.FORGOT_NOTICE not in _texts(ad)[-1]


def test_a_refusal_is_the_last_word_about_the_file(tmp_path):
    """The model cannot know the send failed, so its "Sending it" must not
    be what the user reads last."""
    outside = tmp_path / "elsewhere" / "a.txt"
    outside.parent.mkdir()
    outside.write_text("x")
    allowed = tmp_path / "home"
    allowed.mkdir()
    ad, clock = make(upload_roots=[str(allowed)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    answer = "Sending it." + chr(10) + f"[[send: {outside}]]"
    ad._on_agent_event({"type": "final", "answer": answer}, turn)
    assert _texts(ad)[-2] == "Sending it."
    assert "Not sent" in _texts(ad)[-1]


def test_the_agent_is_told_not_to_show_the_send_line():
    assert "never mention it or copy one from a file" in da.DISCORD_REPLY_NOTE
    assert "paths of your own working files" in da.DISCORD_REPLY_NOTE


@pytest.mark.parametrize(
    "where",
    [
        ".config/gh/hosts.yml",
        ".aws/credentials",
        ".git-credentials",
        ".docker/config.json",
        "AppData/Roaming/GitHub CLI/hosts.yml",
        "Library/Application Support/app/cookies.db",
        "projects/.git/config",
    ],
)
def test_a_sign_in_file_under_home_is_never_sent(tmp_path, monkeypatch, where):
    """An injected reply only has to name the file; the name list cannot know
    every app's token, so hidden and app-data folders are refused whole."""
    monkeypatch.setattr(da.Path, "home", classmethod(lambda cls: tmp_path))
    secret = tmp_path.joinpath(*where.split("/"))
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("token")
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    ad._on_agent_event({"type": "final", "answer": f"[[send: {secret}]]"}, turn)
    assert _files(ad) == []
    assert any("hidden or app-settings folder" in t for t in _texts(ad)), _texts(ad)


def test_an_ordinary_file_under_home_is_still_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(da.Path, "home", classmethod(lambda cls: tmp_path))
    doc = tmp_path / "Documents" / "resume.pdf"
    doc.parent.mkdir()
    doc.write_bytes(b"%PDF")
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    ad._on_agent_event({"type": "final", "answer": f"[[send: {doc}]]"}, turn)
    assert _files(ad) == [doc.resolve()]


def test_a_folder_the_user_picked_is_theirs_to_send_from(tmp_path, monkeypatch):
    monkeypatch.setattr(da.Path, "home", classmethod(lambda cls: tmp_path))
    picked = tmp_path / "AppData" / "Local" / "MyApp" / "exports"
    picked.mkdir(parents=True)
    report = picked / "report.csv"
    report.write_text("a,b")
    ad, clock = make(upload_roots=[str(picked)])
    ad.on_ready()
    turn = _turn(ad, clock, "send me the file")
    ad._on_agent_event({"type": "final", "answer": f"[[send: {report}]]"}, turn)
    assert _files(ad) == [report.resolve()]


def test_a_screenshot_gaia_took_is_sent_from_its_own_folder(tmp_path, monkeypatch):
    """GAIA saves what it makes under its hidden home; that is not a request
    for a file, so the settings-folder rule does not apply."""
    monkeypatch.setattr(da.Path, "home", classmethod(lambda cls: tmp_path))
    shot = tmp_path / ".gaia" / "screenshots" / "s.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"png")
    ad, clock = make()
    ad.on_ready()
    turn = _turn(ad, clock)
    ad._on_agent_event({"type": "tool_call", "tool": "take_screenshot"}, turn)
    ad._on_agent_event(
        {"type": "tool_result", "data": {"status": "success", "file_path": str(shot)}},
        turn,
    )
    assert _files(ad) == [shot.resolve()]


def test_a_silenced_run_sends_no_files():
    """A quiet alert whose answer is suppressed must not post its files."""
    ad, clock = make()
    ad.on_ready()
    target = da.ReplyTarget(
        channel_id="5", message_id="", answer_filter=lambda _answer: None
    )
    sent_before = len(ad.transport.sent)
    ad._finish(target, "[[send: C:/nowhere/a.txt]]")
    assert len(ad.transport.sent) == sent_before


# ----------------------------------------------------------------------
# A file goes only when the user asked for one this turn
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "summarise this web page",
        "what's on my calendar?",
        "do it",
        "resend nothing please",
        "profiles and filesystems",
    ],
)
def test_a_send_line_the_user_did_not_ask_for_sends_nothing(tmp_path, question):
    doc = tmp_path / "taxes.pdf"
    doc.write_bytes(b"%PDF")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, question)
    answer = f"Here is the summary.\n[[send: {doc}]]"
    ad._on_agent_event({"type": "final", "answer": answer}, turn)

    assert _files(ad) == []
    note = _texts(ad)[-1]
    assert "Here is the summary." in note
    assert "Not sent" in note and "taxes.pdf" in note
    assert "[[send" not in note


def test_an_unasked_reply_that_is_only_files_says_why_nothing_came(tmp_path):
    docs = [tmp_path / f"{n}.txt" for n in ("a", "b")]
    for d in docs:
        d.write_text("x")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "what's the weather?")
    answer = "\n".join(f"[[send: {d}]]" for d in docs)
    ad._on_agent_event({"type": "final", "answer": answer}, turn)

    assert _files(ad) == []
    assert "-# Sent." not in _texts(ad)
    assert "a.txt" in _texts(ad)[-1] and "b.txt" in _texts(ad)[-1]


def _run_automation(ad, prompt):
    da._DiscordSink(ad).start_turn(prompt, "**Weekly report**", quiet=False)
    return ad._agent().turns[-1]


def test_an_automation_that_asks_for_a_file_sends_it(tmp_path):
    """The automation's prompt is the user's own words."""
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"%PDF")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _run_automation(ad, "every Monday send me the report PDF")
    ad._on_agent_event({"type": "final", "answer": f"Done.\n[[send: {doc}]]"}, turn)

    assert _files(ad) == [doc.resolve()]


def test_an_automation_that_asked_for_no_file_sends_none(tmp_path):
    doc = tmp_path / "a.txt"
    doc.write_text("x")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _run_automation(ad, "summarise the news every morning")
    ad._on_agent_event({"type": "final", "answer": f"Done.\n[[send: {doc}]]"}, turn)

    assert _files(ad) == []
    assert "Not sent" in _texts(ad)[-1]


def test_a_follow_up_folded_into_a_waiting_message_can_ask_for_the_file(tmp_path):
    doc = tmp_path / "plan.pdf"
    doc.write_bytes(b"%PDF")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    ad.handle_message(message(clock, "first"))  # running
    ad._agent().ahead = 1
    clock.now += 0.001
    ad.handle_message(message(clock, "find my project plan"))
    clock.now += 0.001
    ad.handle_message(message(clock, "and send me the PDF"))
    turn = ad._agent().turns[1]
    ad._on_agent_event({"type": "final", "answer": f"[[send: {doc}]]"}, turn)

    assert _files(ad) == [doc.resolve()]


def test_a_windows_path_names_only_the_file_in_the_note(tmp_path):
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "hello")
    answer = r"[[send: C:\Users\me\Documents\secret plan.docx]]"
    ad._on_agent_event({"type": "final", "answer": answer}, turn)

    note = _texts(ad)[-1]
    assert "secret plan.docx" in note
    assert "Users" not in note


def test_full_access_sends_a_file_the_model_names_without_asking(tmp_path, monkeypatch):
    """GAIA_AUTO_APPROVE_TOOLS is Full access: no note, the file goes."""
    doc = tmp_path / "chart.png"
    doc.write_bytes(b"png")
    monkeypatch.setattr(da, "auto_approve_env_enabled", lambda: True)
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "summarise this web page")
    ad._on_agent_event({"type": "final", "answer": f"Summary.\n[[send: {doc}]]"}, turn)

    assert _files(ad) == [doc.resolve()]
    assert not any("Not sent" in t for t in _texts(ad))


def test_full_access_still_keeps_key_files_on_the_pc(tmp_path, monkeypatch):
    (tmp_path / "id_rsa").write_text("secret")
    monkeypatch.setattr(da, "auto_approve_env_enabled", lambda: True)
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, "hello")
    ad._on_agent_event(
        {"type": "final", "answer": f"[[send: {tmp_path / 'id_rsa'}]]"}, turn
    )

    assert _files(ad) == []


@pytest.mark.parametrize(
    "question", ["send me the report", "attach my notes", "can I get that PDF?"]
)
def test_a_file_the_user_asked_for_goes_with_no_prompt(tmp_path, question):
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"%PDF")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock, question)
    ad._on_agent_event({"type": "final", "answer": f"[[send: {doc}]]"}, turn)

    assert _files(ad) == [doc.resolve()]
    assert not any("Not sent" in t or "Allow" in t for t in _texts(ad))


@pytest.mark.parametrize(
    "tool,key",
    [
        ("take_screenshot", "path"),
        ("generate_image", "image_path"),
        ("generate_music", "audio_path"),
        ("generate_sound_effect", "audio_path"),
        ("dictate_document", "saved_to"),
        ("text_to_speech", "audio_path"),
    ],
)
@pytest.mark.parametrize("wrapped", [False, True])
def test_native_media_needs_matching_approved_result(tmp_path, tool, key, wrapped):
    made = tmp_path / ("screen.png" if key == "path" else "voice.wav")
    made.write_bytes(b"result")
    source = tmp_path / "source.md"
    source.write_text("private")
    ad, clock = make(upload_roots=[str(tmp_path)])
    ad.on_ready()
    turn = _turn(ad, clock)
    args = {"file_path": str(source)}
    if wrapped:
        args = {"name": tool, "arguments": args}
    wire = "call_tool" if wrapped else tool
    call = {"type": "tool_call", "tool": wire, "args": args}
    data = {"status": "success", key: str(made), "file_path": str(source)}
    result = {
        "type": "tool_result",
        "tool": wire,
        "data": data,
        "chat_attachment": True,
    }
    for change in [
        {"tool": "file_read"},
        {"tool": tool if wrapped else "call_tool"},
        {"chat_attachment": False},
        {"data": dict(data, status="error")},
        {"data": dict(data, truncated=True)},
        {"data": dict(data, copy_not_saved="denied")},
    ]:
        ad._on_agent_event(call, turn)
        ad._on_agent_event({**result, **change}, turn)
        assert _files(ad) == []
    ad._on_agent_event(call, turn)
    ad._on_agent_event(result, turn)
    assert _files(ad) == [made.resolve()]
    assert turn.context.tools == [tool]
