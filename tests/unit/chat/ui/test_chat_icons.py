# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A chat's icon: named in the title reply, read from the title, or the user's own."""

import asyncio
import re
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_NAME,
    LARGE_DEFAULT_MODEL_NAME,
    MODELS,
    NPU_DEFAULT_MODEL_NAME,
    SMALL_DEFAULT_MODEL_NAME,
    SMALL_TEXT_MODEL_NAME,
    TINY_DEFAULT_MODEL_NAME,
    TINY_TEXT_MODEL_NAME,
)
from gaia.ui import _chat_helpers as ch
from gaia.ui import chat_icons
from gaia.ui.database import ChatDatabase
from gaia.ui.server import create_app

REPO = Path(__file__).resolve().parents[4]
LEMONADE = "http://localhost:13305/api/v1"
QUESTION = "Plan three days in Lisbon"


@pytest.fixture(autouse=True)
def _fresh_state():
    def clear():
        chat_icons._waiting.clear()
        ch._AUTO_TITLE_SETTLED.clear()
        ch._AUTO_TITLE_FAILURES.clear()
        ch._AUTO_TITLE_ATTEMPTS.clear()
        ch._AUTO_TITLE_NO_TOPIC.clear()

    clear()
    yield
    clear()


@pytest.fixture
def db():
    return ChatDatabase(":memory:")


@pytest.fixture
def client():
    with TestClient(create_app(db_path=":memory:")) as c:
        yield c


# ── One table ────────────────────────────────────────────────────────────


def test_the_app_draws_every_icon_in_the_hue_of_its_group():
    source = (REPO / "src/gaia/apps/webui/src/utils/chatIcons.ts").read_text("utf-8")
    drawn = dict(
        re.findall(r"^    (\w+): \{ hue: '(\w+)', icon: \w+ \},$", source, re.M)
    )
    assert drawn == chat_icons.ICONS
    hues = re.search(r"CHAT_HUES = \[(.*?)\]", source).group(1)
    assert re.findall(r"'(\w+)'", hues) == list(chat_icons.HUES)


def test_the_set_stays_small():
    assert len(chat_icons.ICONS) <= 45
    assert len(chat_icons.HUES) - 1 <= 6


# ── The model's reply ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "reply, title, icon",
    [
        ("Lisbon trip plan\ntravel", "Lisbon trip plan", "travel"),
        ("Lisbon trip plan\n\n  **Travel**.", "Lisbon trip plan", "travel"),
        ("Lisbon trip plan\nIcon: travel", "Lisbon trip plan", "travel"),
        ("Lisbon trip plan | travel", "Lisbon trip plan", "travel"),
        # Real replies to the labelled request.
        ("Title: كبسة بالدجاج\nIcon: food", "كبسة بالدجاج", "food"),
        ("Title: 東京旅行プラン\nIcon: travel", "東京旅行プラン", "travel"),
        ("Email to landlord\nIcon: mail", "Email to landlord", "mail"),
        ("Clean wine stain\nrepair", "Clean wine stain", "repair"),
        ("Title: Wonderwall chords", "Wonderwall chords", None),
        ("Travel: Lisbon plan", "Travel: Lisbon plan", None),
        ("Title: Travel: Lisbon plan\nIcon: travel", "Travel: Lisbon plan", "travel"),
        ("Title:\nLisbon trip plan\nIcon: travel", "Lisbon trip plan", "travel"),
        ("Icon: travel\nTitle: Lisbon trip plan", "Lisbon trip plan", "travel"),
        ("Icon: travel", "", "travel"),
        ("Icon: a new logo", "Icon: a new logo", None),
        # Wrong or missing: the title stands on its own.
        ("Lisbon trip plan", "Lisbon trip plan", None),
        ("Lisbon trip plan\nluggage", "Lisbon trip plan", None),
        ("Lisbon trip plan\ntravel, food", "Lisbon trip plan", None),
        ("Tea | coffee", "Tea | coffee", None),
        ("| travel", "| travel", None),
        # Only the second line is read, so nothing later can smuggle one in.
        ("Lisbon trip plan\nHere you go:\ntravel", "Lisbon trip plan", None),
        ("Lisbon trip plan\n<img src=x onerror=alert(1)>", "Lisbon trip plan", None),
        ("Lisbon trip plan\n../../travel", "Lisbon trip plan", None),
        ("", "", None),
        ("\n \n", "", None),
    ],
)
def test_a_reply_is_a_title_and_an_icon_from_the_list(reply, title, icon):
    assert chat_icons.split_reply(reply) == (title, icon)


def test_a_runaway_reply_is_cut():
    title, icon = chat_icons.split_reply("word " * 200_000 + "\ntravel")
    assert len(title) <= 2000
    assert icon is None


def _titled(content, question=QUESTION, model="Gemma-4-E4B-it-GGUF"):
    """What the titler returns for a model that replied *content*, and the calls made."""
    llm = MagicMock()
    llm.health_check.return_value = {
        "all_models_loaded": [{"model_name": model, "recipe": "llamacpp"}]
    }
    llm.slot_count.return_value = 1
    llm.chat_completions.return_value = {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}]
    }
    with patch("gaia.llm.lemonade_client.LemonadeClient", return_value=llm):
        title = asyncio.run(ch._generate_session_title(LEMONADE, model, question, "ok"))
    return title, llm.chat_completions


def test_title_and_icon_come_from_one_request():
    title, calls = _titled("Lisbon trip plan\ntravel")
    assert (title, title.icon) == ("Lisbon trip plan", "travel")
    assert calls.call_count == 1


def _prompt(calls):
    return calls.call_args.args[1][0]["content"]


@pytest.mark.parametrize(
    "model",
    [
        LARGE_DEFAULT_MODEL_NAME,
        DEFAULT_MODEL_NAME,
        NPU_DEFAULT_MODEL_NAME,
        "a-model-gaia-does-not-list",
    ],
)
def test_a_model_that_can_is_asked_for_a_title_and_an_icon(model):
    _title, calls = _titled("Lisbon trip plan\ntravel", model=model)
    assert f"{ch._TITLE_INSTRUCTION}\n{chat_icons.PROMPT}\n\n" in _prompt(calls)
    assert _prompt(calls).endswith("</conversation>\nTitle:")


@pytest.mark.parametrize("model", [SMALL_DEFAULT_MODEL_NAME, SMALL_TEXT_MODEL_NAME])
def test_a_model_that_needs_labels_is_asked_for_two_labelled_lines(model):
    title, calls = _titled(
        "Title: كبسة بالدجاج\nIcon: food", "كيف أحضّر الكبسة؟", model
    )
    prompt = _prompt(calls)
    assert prompt.startswith(f"{ch._TITLE_INSTRUCTION}\n\n")
    assert prompt.endswith(
        "Reply with exactly two lines:\nTitle: the title\n"
        f"Icon: one word from this list: {', '.join(chat_icons.ICONS)}"
    )
    assert (title, title.icon) == ("كبسة بالدجاج", "food")


def test_every_listed_model_names_a_real_title_style():
    assert {m.title_style for m in MODELS.values()} <= set(chat_icons.TITLE_STYLES)


@pytest.mark.parametrize("reply", ["Title: repair\nIcon: repair", "Repair | repair"])
def test_a_title_that_only_repeats_its_icon_gives_way_to_the_question(reply):
    question = "The kitchen tap drips even after I changed the washer"
    title, _calls = _titled(reply, question)
    assert (title, title.icon) == (question, "repair")


def test_a_labelled_greeting_has_no_topic():
    with pytest.raises(ch._NoTopicYet):
        _titled("Title: none\nIcon: chat", "hi", SMALL_DEFAULT_MODEL_NAME)


@pytest.mark.parametrize("model", [TINY_DEFAULT_MODEL_NAME, TINY_TEXT_MODEL_NAME])
def test_a_model_that_cannot_is_asked_for_the_title_alone(model):
    title, calls = _titled("4-day Lisbon trip with partner", model=model)
    prompt = _prompt(calls)
    assert prompt.startswith(f"{ch._TITLE_INSTRUCTION}\n\n")
    assert "icon" not in prompt and "spreadsheet" not in prompt
    assert (title, title.icon) == ("4-day Lisbon trip with partner", None)
    # The title's own words still find the picture.
    assert chat_icons.icon_of({"title": title}).name == "travel"


def test_a_reply_without_an_icon_is_still_the_title():
    title, calls = _titled("Lisbon trip plan")
    assert (title, title.icon) == ("Lisbon trip plan", None)
    assert calls.call_count == 1


@pytest.mark.parametrize(
    "written, shown",
    [
        ("laptop for video editing", "Laptop for video editing"),
        ("documentos para tirar passaporte", "Documentos para tirar passaporte"),
        ("übung für morgen", "Übung für morgen"),
        ("¿cómo quitar una mancha?", "¿Cómo quitar una mancha?"),
        ("don't panic", "Don't panic"),
        ("half-marathon plan", "Half-marathon plan"),
        ("a trip", "A trip"),
        # Already right, or a name with its own spelling.
        ("Laptop for editing", "Laptop for editing"),
        ("iPhone battery drain", "iPhone battery drain"),
        ("eBay listing", "eBay listing"),
        ("useEffect runs twice", "useEffect runs twice"),
        ("main.py crashes", "main.py crashes"),
        ("snake_case names", "snake_case names"),
        ("npm install fails", "npm install fails"),
        ("3 days in Lisbon", "3 days in Lisbon"),
        ("[hidden] reset", "[hidden] reset"),
        # No upper case to give.
        ("السفر إلى لشبونة", "السفر إلى لشبونة"),
        ("東京の夜", "東京の夜"),
        ("", ""),
    ],
)
def test_a_title_starts_with_a_capital(written, shown):
    assert ch._capitalize_title(written) == shown


def test_the_models_lower_case_title_is_shown_with_a_capital():
    title, _ = _titled("laptop for video editing\ncomputer", "laptop for editing video")
    assert (title, title.icon) == ("Laptop for video editing", "computer")


def test_a_greeting_with_an_icon_still_has_no_topic():
    with pytest.raises(ch._NoTopicYet):
        _titled("none\nchat", "hi")


# ── From the title's words ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "title, icon",
    [
        ("Fix the login error", "bug"),
        ("Python script for invoices in Python", "code"),
        ("Weeknight dinner ideas", "food"),
        ("Schedule: Morning news", "news"),
        ("Rezept für Kartoffelsuppe", "food"),
        ("Viaje a Lisboa", "travel"),
        ("Orçamento da casa", "money"),
        ("السفر إلى لشبونة", "travel"),
        # No clear topic.
        ("Hello there", None),
        ("Thoughts on this", None),
        ("東京の夜", None),
        ("", None),
        (None, None),
    ],
)
def test_the_title_names_its_icon(title, icon):
    assert chat_icons.icon_from_title(title) == icon


def test_a_word_inside_another_is_not_a_match():
    assert chat_icons.icon_from_title("A scary carpet") is None


# ── Old chats ────────────────────────────────────────────────────────────


def test_an_old_database_gains_the_columns_and_keeps_its_chats(tmp_path):
    path = tmp_path / "old.db"
    ChatDatabase(str(path)).close()
    with sqlite3.connect(path) as conn:
        for column in ("icon", "chosen_icon", "chosen_hue"):
            conn.execute(f"ALTER TABLE sessions DROP COLUMN {column}")
        conn.execute(
            "INSERT INTO sessions (id, title, title_is_custom) "
            "VALUES ('old', 'Weeknight dinner ideas', 0)"
        )
    conn.close()

    for _ in range(2):  # a second start changes nothing
        db = ChatDatabase(str(path))
        row = db.get_session("old")
        assert row["title"] == "Weeknight dinner ideas"
        assert row["icon"] is None
        assert chat_icons.icon_of(row) == ("food", "coral", False)
        db.close()


def test_listing_old_chats_writes_nothing_and_asks_no_model(client):
    db = client.app.state.db
    sid = db.create_session(title="Viaje a Lisboa")["id"]
    with patch("gaia.llm.lemonade_client.LemonadeClient.chat_completions") as asked:
        listed = client.get("/api/sessions").json()["sessions"][0]
    assert (listed["icon"], listed["icon_hue"]) == ("travel", "moss")
    assert listed["icon_is_custom"] is False
    asked.assert_not_called()
    assert db.get_session(sid)["icon"] is None


def test_an_icon_from_a_newer_version_reads_from_the_title(db):
    sid = db.create_session(title="Viaje a Lisboa")["id"]
    db.set_auto_icon(sid, "hologram")
    assert chat_icons.icon_of(db.get_session(sid)).name == "travel"


# ── Arriving with the title ──────────────────────────────────────────────


def _retitle(db, sid, reply, **kwargs):
    if isinstance(reply, tuple):
        title = ch._ModelTitle(reply[0])
        title.icon = reply[1]
        reply = title
    gen = AsyncMock(
        **({"side_effect": reply} if isinstance(reply, Exception) else {}),
        return_value=reply,
    )
    with (
        patch.object(ch, "_title_when_model_free", gen),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.get_base_url",
            return_value=LEMONADE,
        ),
        patch.object(ch, "_hide_private_titles"),
        patch.object(ch, "_private_title", return_value=False),
    ):
        asyncio.run(
            ch._maybe_update_session_title(
                db, sid, QUESTION, "ok", "Gemma-4-E4B-it-GGUF", **kwargs
            )
        )


@pytest.fixture
def asked(db):
    """A chat that just took its first question."""
    sid = db.create_session(title="New Task")["id"]
    db.begin_turn(sid, QUESTION, None)
    with patch.object(ch, "_private_title", return_value=False):
        ch._set_provisional_title(db, sid, QUESTION)
    return sid


def test_the_icon_changes_once_with_the_title(db, asked):
    assert chat_icons.icon_of(db.get_session(asked)).name == "chat"
    _retitle(db, asked, ("Lisbon trip plan", "travel"))
    _retitle(db, asked, ("Lisbon trip plan", "food"))  # settled: not asked again
    row = db.get_session(asked)
    assert row["title"] == "Lisbon trip plan"
    assert chat_icons.icon_of(row).name == "travel"


@pytest.mark.parametrize(
    "outcome", [None, ch._TitleModelBusy("busy"), ch._NoTopicYet(), ValueError("boom")]
)
def test_a_title_that_never_comes_leaves_the_words(db, asked, outcome):
    """No icon and no title: the chat stops waiting and reads its own question."""
    db.replace_auto_title(asked, QUESTION, "Three day trip to Lisbon")
    with patch.object(ch, "_should_retitle", return_value=True):
        if isinstance(outcome, ValueError):
            with pytest.raises(ValueError):
                _retitle(db, asked, outcome)
        else:
            _retitle(db, asked, outcome)
    assert chat_icons.icon_of(db.get_session(asked)).name == "travel"


def test_a_local_turn_starting_keeps_waiting(db, asked):
    _retitle(db, asked, ("Lisbon trip plan", "travel"), at_turn_start=True)
    assert chat_icons.icon_of(db.get_session(asked)).name == "chat"


def test_an_icon_does_not_wait_for_ever(db, asked, monkeypatch):
    db.replace_auto_title(asked, QUESTION, "Three day trip to Lisbon")
    monkeypatch.setattr(chat_icons, "_WAIT_LIMIT_S", -1)
    assert chat_icons.icon_of(db.get_session(asked)).name == "travel"


def test_the_model_keeping_the_name_still_brings_its_icon(db, asked):
    _retitle(db, asked, (QUESTION, "travel"))
    assert db.get_session(asked)["icon"] == "travel"


def test_hiding_a_private_title_drops_its_icon(db):
    sid = db.create_session()["id"]
    db.replace_auto_title(sid, "New Chat", "Sleep and headaches", "health")
    db.hide_private_titles(lambda title, created: True)
    assert chat_icons.icon_of(db.get_session(sid)).name == "chat"


# ── Renaming, and the user's own pick ────────────────────────────────────


def test_a_rename_keeps_the_icon_unless_the_name_fits_another(client):
    db = client.app.state.db
    sid = db.create_session()["id"]
    db.replace_auto_title(sid, "New Chat", "Lisbon trip plan", "travel")
    url = f"/api/sessions/{sid}"
    assert client.put(url, json={"title": "For Maya"}).json()["icon"] == "travel"
    assert client.put(url, json={"title": "Tax return"}).json()["icon"] == "money"
    assert client.put(url, json={"title": "New Chat"}).json()["icon"] == "chat"


def test_a_picked_icon_outlives_titles_renames_and_restarts(tmp_path):
    path = str(tmp_path / "chat.db")
    db = ChatDatabase(path)
    sid = db.create_session()["id"]
    db.update_session(sid, icon="music", icon_hue="teal")
    db.replace_auto_title(sid, "New Chat", "Lisbon trip plan", "travel")
    db.update_session(sid, title="Tax return")
    db.close()
    row = ChatDatabase(path).get_session(sid)
    assert chat_icons.icon_of(row) == ("music", "teal", True)


def test_picking_and_handing_back(client):
    db = client.app.state.db
    sid = db.create_session()["id"]
    db.replace_auto_title(sid, "New Chat", "Lisbon trip plan", "travel")
    url = f"/api/sessions/{sid}"
    before = client.get(url).json()["updated_at"]

    picked = client.put(url, json={"icon": "music"}).json()
    assert (picked["icon"], picked["icon_hue"]) == ("music", "rose")
    assert picked["icon_is_custom"] is True
    assert picked["updated_at"] == before  # not activity: the chat keeps its place

    exported = client.get(f"{url}/export?format=json").json()["session"]
    assert (exported["icon"], exported["icon_hue"]) == ("music", "rose")

    back = client.put(url, json={"icon": "auto"}).json()
    assert (back["icon"], back["icon_is_custom"]) == ("travel", False)


@pytest.mark.parametrize(
    "body",
    [
        {"icon": "skull"},
        {"icon": "music", "icon_hue": "gold"},
        {"icon_hue": "teal"},
        {"icon": "auto", "icon_hue": "teal"},
    ],
)
def test_an_icon_the_list_cannot_draw_is_refused(client, body):
    sid = client.post("/api/sessions", json={}).json()["id"]
    assert client.put(f"/api/sessions/{sid}", json=body).status_code == 400
    assert client.get(f"/api/sessions/{sid}").json()["icon"] == "chat"


def test_a_private_chat_has_an_icon_like_any_other(client):
    db = client.app.state.db
    db.create_session(title="Weeknight dinner ideas", private=True)
    listed = client.get("/api/sessions").json()["sessions"][0]
    assert (listed["private"], listed["icon"]) == (True, "food")
