# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A new chat's task cards and working folder come from what is set up here."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.ui import start_screen as ss
from gaia.ui.dependencies import get_db
from gaia.ui.routers import onboarding

STARTER = frozenset(
    {
        "research-report",
        "coding",
        "summarize",
        "check-in",
        "document-brief",
        "inbox-triage",
    }
)


@pytest.fixture(autouse=True)
def in_process_agent(monkeypatch, tmp_path):
    """No agent registry in unit tests; the flagship runs in-process, as from source."""
    import gaia.config as config_mod
    from gaia.ui import session_environment

    monkeypatch.setattr(session_environment, "relayed", lambda _session: False)
    # Which agent was chosen is read from config; never this PC's.
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    config_mod.GaiaConfig.save_key("harness_mode", "full")


def _ctx(skills=STARTER, docs=0, mail=False):
    return ss.Context(skills, docs, mail, "my-project")


def _skills(cards):
    return [c["skill"] for c in cards]


def test_a_fresh_install_gets_four_cards_that_work_without_setup():
    cards = ss.pick_cards(_ctx())
    assert _skills(cards) == ["research-report", "coding", "summarize", "check-in"]


def test_no_code_card_in_gaias_own_documents_folder():
    """The desktop app starts there: "Work on code · In documents" asked about an empty folder."""
    ctx = ss.Context(STARTER, 0, False, "documents", gaia_folder=True)
    assert "coding" not in _skills(ss.pick_cards(ctx))


def test_what_the_user_set_up_comes_first():
    cards = ss.pick_cards(_ctx(docs=3, mail=True))
    assert _skills(cards) == [
        "document-brief",
        "inbox-triage",
        "research-report",
        "coding",
    ]
    assert cards[0]["note"] == "3 indexed documents"


def test_cards_run_on_the_agents_own_tools_without_their_skills():
    cards = ss.pick_cards(_ctx(skills=frozenset(), docs=2, mail=True))
    assert _skills(cards) == [
        "document-brief",
        "inbox-triage",
        "research-report",
        "coding",
    ]


def test_without_the_starter_skills_a_new_chat_still_offers_tasks():
    # What a release agent without the starter pack lists (#3057).
    cards = ss.pick_cards(_ctx(skills=frozenset({"gaia-voice", "document-extract"})))
    assert _skills(cards) == ["research-report", "coding", "summarize"]


def test_check_in_needs_its_skill():
    assert "check-in" not in _skills(ss.pick_cards(_ctx(skills=frozenset())))
    assert "check-in" in _skills(ss.pick_cards(_ctx()))


def test_cards_that_need_a_subject_say_so():
    by_skill = {c["skill"]: c for c in ss.pick_cards(_ctx())}
    assert by_skill["research-report"]["needs_input"] is True
    assert by_skill["check-in"]["needs_input"] is False
    assert "my-project" in by_skill["coding"]["prompt"]


def test_working_folder_is_the_project_directory(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    folder = ss.working_folder(choosable=True)
    assert folder == {
        "path": str(project.resolve()),
        "name": "proj",
        "gaia_folder": False,
        "choosable": True,
    }


@pytest.fixture
def relayed_gaia(monkeypatch):
    """The flagship runs as a daemon sidecar, as on an installed GAIA."""
    from gaia.ui import session_environment
    from gaia.ui.routers import skills
    from gaia.ui.sidecar import daemon_client

    monkeypatch.setattr(session_environment, "relayed", lambda _session: True)
    monkeypatch.setattr(ss, "_mail_connected", lambda: False)
    monkeypatch.setattr(skills, "list_skills", lambda: {"skills": []})
    agent = SimpleNamespace(api_version="2.21")
    monkeypatch.setattr(
        daemon_client,
        "acquire_handle",
        lambda _id: SimpleNamespace(api_version=agent.api_version),
    )
    return agent


def _start(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = FastAPI()
    app.include_router(onboarding.router)
    app.dependency_overrides[get_db] = lambda: _Db([])
    res = TestClient(app).get("/api/onboarding/start")
    assert res.status_code == 200, res.text
    return res.json()


def test_a_relayed_flagship_that_takes_folders_can_pick_one(
    tmp_path, monkeypatch, relayed_gaia
):
    body = _start(tmp_path, monkeypatch)
    assert body["working_folder"]["choosable"] is True
    assert body["skills_error"] is None


def test_a_relayed_flagship_too_old_for_folders_shows_the_folder_as_text(
    tmp_path, monkeypatch, relayed_gaia
):
    relayed_gaia.api_version = "2.17"
    body = _start(tmp_path, monkeypatch)
    assert body["working_folder"]["choosable"] is False
    assert body["skills_error"] is None


def test_a_flagship_that_cannot_start_says_why_and_offers_no_folder(
    tmp_path, monkeypatch, relayed_gaia
):
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.sidecar import daemon_client

    def fail(_agent_id):
        raise SidecarError("sidecar crashed")

    monkeypatch.setattr(daemon_client, "acquire_handle", fail)
    # The service crashed even though the installed engine passed verification.
    monkeypatch.setattr(
        "gaia.daemon.sidecars.fetch.verified_native_flagship",
        lambda: tmp_path / "gaiacpp",
    )
    body = _start(tmp_path, monkeypatch)
    assert body["working_folder"]["choosable"] is False
    assert body["cards"] == []
    assert "couldn't start" in body["skills_error"]
    assert body["agent_problem"] is None


@pytest.fixture
def gaiacpp_chosen(tmp_path, monkeypatch, relayed_gaia):
    """gaiacpp is the saved agent, and the daemon refuses to start it."""
    import gaia.config as config_mod
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.sidecar import daemon_client

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(fetch.NATIVE_FLAGSHIP_PATH_ENV, raising=False)
    config_mod.GaiaConfig.save_key("flagship_agent", fetch.NATIVE_FLAGSHIP)

    def refuse(_agent_id):
        raise SidecarError("the daemon refused to ensure the 'gaia' sidecar")

    monkeypatch.setattr(daemon_client, "acquire_handle", refuse)
    return tmp_path / "home" / "bin" / fetch.native_flagship_executable_name()


def test_a_chosen_gaiacpp_that_is_not_here_is_named_as_the_reason(
    tmp_path, monkeypatch, gaiacpp_chosen
):
    body = _start(tmp_path, monkeypatch)
    assert body["skills_error"]
    assert body["agent_problem"]["code"] == "gaiacpp_missing"
    assert str(gaiacpp_chosen) in body["agent_problem"]["detail"]


def test_a_chosen_gaiacpp_that_fails_its_check_is_named_as_the_reason(
    tmp_path, monkeypatch, gaiacpp_chosen
):
    import json

    from gaia.daemon.sidecars import fetch

    gaiacpp_chosen.parent.mkdir(parents=True)
    gaiacpp_chosen.write_bytes(b"changed after download")
    gaiacpp_chosen.chmod(0o755)
    (gaiacpp_chosen.parent / fetch.NATIVE_INSTALL_RECORD_NAME).write_text(
        json.dumps({"version": "0.26.1", "sha256": "0" * 64}), encoding="utf-8"
    )
    body = _start(tmp_path, monkeypatch)
    assert body["agent_problem"]["code"] == "gaiacpp_invalid"
    assert "does not match" in body["agent_problem"]["detail"]


def test_saved_python_alias_names_the_missing_native_engine(
    tmp_path, monkeypatch, gaiacpp_chosen
):
    import gaia.config as config_mod

    config_mod.GaiaConfig.save_key("flagship_agent", "gaiapy")
    body = _start(tmp_path, monkeypatch)
    assert body["skills_error"]
    assert body["agent_problem"]["code"] == "gaiacpp_missing"
    assert str(gaiacpp_chosen) in body["agent_problem"]["detail"]


def test_working_folder_falls_back_to_gaias_folder_when_cwd_is_home(
    monkeypatch, tmp_path
):
    from gaia.ui import _chat_helpers as chat

    managed = tmp_path / "documents"
    monkeypatch.setattr(chat, "_managed_documents_dir", lambda: managed)
    monkeypatch.chdir(Path.home())
    folder = ss.working_folder(choosable=True)
    assert folder["path"] == str(managed) and folder["gaia_folder"] is True


class _Db:
    def __init__(self, docs):
        self.docs = docs

    def list_documents(self):
        return self.docs


def test_start_screen_counts_only_finished_documents(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ss, "_mail_connected", lambda: False)
    db = _Db([{"indexing_status": "complete"}, {"indexing_status": "indexing"}])
    result = ss.start_screen(db, [{"name": "document-brief"}], choosable=True)
    assert result["cards"][0]["note"] == "1 indexed document"
    assert result["working_folder"]["name"] == tmp_path.name


@pytest.mark.parametrize(
    "disabled,absent",
    [
        ("web", {"inbox-triage", "research-report"}),
        ("email", {"inbox-triage"}),
        ("document_search", {"document-brief"}),
        ("skills", {"check-in"}),
        ("memory", {"check-in"}),
    ],
)
def test_unavailable_starters_follow_the_features_of_the_new_chat(
    monkeypatch, tmp_path, disabled, absent
):
    from gaia.config import GaiaConfig

    monkeypatch.chdir(tmp_path)
    GaiaConfig.save_key("harness_parts", {disabled: False})
    reads = []
    monkeypatch.setattr(ss, "_mail_connected", lambda: reads.append(True) or True)
    skills = [{"name": name} for name in STARTER]

    def cards(count):
        db = _Db([{"indexing_status": "complete"}] * count)
        return _skills(ss.start_screen(db, skills, choosable=True)["cards"])

    shown = cards(1)
    if disabled in {"email", "web"}:
        assert not reads
    else:
        assert reads and "inbox-triage" in shown
    if disabled != "document_search":
        assert "document-brief" in shown
    assert absent.isdisjoint(shown)
    monkeypatch.setattr(ss, "_mail_connected", lambda: False)
    fresh = cards(0)
    assert absent.isdisjoint(fresh)
    assert ("check-in" in fresh) == (disabled not in {"memory", "skills"})


def test_mail_counts_as_connected_when_any_account_is(monkeypatch, mock_home):
    import gaia.connectors.accounts as store
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import

    monkeypatch.setattr(
        store,
        "peek_connection",
        lambda ref, **_kw: {"x": 1} if ref == "microsoft" else None,
    )
    assert ss._mail_connected() is True
    monkeypatch.setattr(store, "peek_connection", lambda ref, **_kw: None)
    assert ss._mail_connected() is False


def test_work_account_alone_does_not_offer_inbox_triage(monkeypatch, mock_home):
    import gaia.connectors.accounts as store

    monkeypatch.setattr(
        store,
        "peek_connection",
        lambda ref, **_kw: {"x": 1} if ref == "microsoft_work" else None,
    )
    screen = ss.start_screen(_Db([]), [{"name": "inbox-triage"}], choosable=True)
    assert "inbox-triage" not in _skills(screen["cards"])


def test_a_second_account_counts_once_the_first_is_removed(monkeypatch, mock_home):
    import gaia.connectors.accounts as accounts
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import

    accounts.record_account(
        "google", "id:bob", account_id="bob", email="bob@example.com", state="ok"
    )
    monkeypatch.setattr(
        accounts,
        "peek_connection",
        lambda ref, slot="default", **_kw: {"x": 1} if slot == "id:bob" else None,
    )
    assert ss._mail_connected() is True


def _refused_keyring(ref, **_kw):
    from gaia.connectors.errors import ConnectorsError

    raise ConnectorsError("plaintext keyring backend refused")


def test_an_unreadable_keyring_only_drops_the_inbox_card(
    monkeypatch, caplog, mock_home
):
    import gaia.connectors.accounts as store
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import

    monkeypatch.setattr(store, "peek_connection", _refused_keyring)
    with caplog.at_level("WARNING"):
        assert ss._mail_connected() is False
    assert "plaintext keyring backend refused" in caplog.text


def test_an_unreadable_keyring_still_serves_the_start_screen(
    monkeypatch, tmp_path, mock_home
):
    import gaia.connectors.accounts as store

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        "gaia.ui.routers.skills.list_skills",
        lambda: {"skills": [{"name": n} for n in STARTER], "invalid": []},
    )
    monkeypatch.setattr(store, "peek_connection", _refused_keyring)
    app = FastAPI()
    app.include_router(onboarding.router)
    app.dependency_overrides[get_db] = lambda: _Db([])
    response = TestClient(app).get("/api/onboarding/start")
    assert response.status_code == 200
    body = response.json()
    assert len(body["cards"]) == ss.MAX_CARDS
    assert body["working_folder"]["name"] == "project"
    assert not body.get("skills_error")


def test_a_keychain_prompt_does_not_hold_the_start_screen(
    monkeypatch, caplog, mock_home
):
    import threading
    import time

    import gaia.connectors.accounts as store
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors import credential_wait

    answered = threading.Event()
    reads = []

    def prompting(ref, **_kw):
        reads.append(ref)
        answered.wait(timeout=30)
        return None

    monkeypatch.setattr(store, "peek_connection", prompting)
    monkeypatch.setattr(credential_wait, "WAIT_SECONDS", 0.2)
    try:
        with caplog.at_level("WARNING"):
            for _ in range(3):
                started = time.monotonic()
                assert ss._mail_connected() is False
                assert time.monotonic() - started < 2
        assert "Look for a system dialog" in caplog.text
        assert len(reads) == 1  # one read in flight, not one per call
    finally:
        answered.set()
    deadline = time.monotonic() + 5
    while credential_wait.in_flight_count() and time.monotonic() < deadline:
        ss._mail_connected()
        time.sleep(0.01)
    assert credential_wait.in_flight_count() == 0


def test_a_non_keyring_error_still_fails_loudly(monkeypatch, mock_home):
    import gaia.connectors.accounts as store
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import

    def boom(ref, **_kw):
        raise RuntimeError("bug")

    monkeypatch.setattr(store, "peek_connection", boom)
    with pytest.raises(RuntimeError):
        ss._mail_connected()


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ss, "_mail_connected", lambda: False)
    monkeypatch.setattr(
        "gaia.ui.routers.skills.list_skills",
        lambda: {"skills": [{"name": n} for n in STARTER], "invalid": []},
    )
    app = FastAPI()
    app.include_router(onboarding.router)
    app.dependency_overrides[get_db] = lambda: _Db([])
    return TestClient(app)


def test_start_endpoint(client):
    body = client.get("/api/onboarding/start").json()
    assert len(body["cards"]) == ss.MAX_CARDS
    assert body["working_folder"]["gaia_folder"] is False


def test_start_endpoint_says_why_when_the_agent_cannot_list_skills(client, monkeypatch):
    from fastapi import HTTPException

    def fail():
        raise HTTPException(
            status_code=503, detail="The GAIA agent could not be started"
        )

    monkeypatch.setattr("gaia.ui.routers.skills.list_skills", fail)
    body = client.get("/api/onboarding/start").json()
    assert body["cards"] == []
    assert body["skills_error"] == "The GAIA agent could not be started"
    assert body["working_folder"]["name"]


def test_start_screen_includes_research_card_on_gaiacpp(monkeypatch, tmp_path):
    import gaia.config as config_mod
    from gaia.daemon.sidecars import fetch

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ss, "_mail_connected", lambda: False)
    config_mod.GaiaConfig.save_key("flagship_agent", fetch.NATIVE_FLAGSHIP)

    result = ss.start_screen(_Db([]), [{"name": n} for n in STARTER], choosable=True)
    assert "research-report" in _skills(result["cards"])

    config_mod.GaiaConfig.save_key("flagship_agent", fetch.PYTHON_FLAGSHIP)
    py_result = ss.start_screen(_Db([]), [{"name": n} for n in STARTER], choosable=True)
    assert "research-report" in _skills(py_result["cards"])
