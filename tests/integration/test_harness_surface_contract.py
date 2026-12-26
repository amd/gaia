# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Both GAIA launchers, on every surface a person reaches them through, set up as an
installed GAIA is.

The real daemon starts gaiacpp for both saved settings. The model server is a fake on a port the OS picked, holding
a key, and it is recorded only where GAIA's own embedded Lemonade records
itself (``~/.gaia/lemonade/state.json``). No ``LEMONADE_BASE_URL``, address or
key is in any environment, so an agent that answers found the server itself.

Each of these would have caught a bug that shipped while every lane was green:

- #8826  terminal gaiacpp asked Lemonade's standard port, not GAIA's server
- #8854  the gaiacpp the desktop app starts did the same
- #8858  gaiacpp refused a path outside the folder without asking
- #8495  ``gaia -p`` flags were dropped when the Python agent ran through the service
- #9965  gaiacpp never offered the tools of the MCP servers the user connected
- #9971  gaiacpp ignored ``GAIA_WEB_ALLOWED_HOSTS``
- #10012 gaiacpp ignored ``GAIA_AUTO_APPROVE_TOOLS``

Run by .github/workflows/build_agents.yml on the gaiacpp it just built, and by
test_distributed_seams.yml for changes on the Python side of the same seam.
"""

from __future__ import annotations

import os
import re
import socketserver
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional

import pytest

from gaia.ui.local_models import friendly_name
from tests.integration.harness_contract.surfaces import (
    SURFACES,
    WEB_TOOL,
    WRITE_TOOL,
    StdioAgent,
    Turn,
    ask_cli,
    ask_print,
    ask_ui,
    fetch_call,
    is_folder_request,
    shell_call,
    ui_session,
    write_call,
)
from tests.integration.harness_contract.world import (
    ABSENT_MODEL,
    LAST_MODEL,
    REPO,
    SAVED_MODEL,
    STANDARD_PORT,
    Canary,
    World,
    fixture_command,
    free_port,
    gaiacpp_binary,
)

pytestmark = pytest.mark.integration

HARNESSES = tuple(
    h for h in os.environ.get("GAIA_TEST_HARNESSES", "gaiapy,gaiacpp").split(",") if h
)
#: Another checkout whose daemon, backend and Python agent to run: how the suite
#: is shown to fail on a commit without a fix.
SRC = Path(os.environ.get("GAIA_TEST_GAIA_SRC") or REPO)

ANSWER = "Hello from the fake model server"

#: The model each surface sends when ``default_model`` and ``last_model`` differ.
#: `gaia -p` reopens on the last pick and a bare agent starts on the saved
#: default: see `default_model` and `last_model` in docs/reference/cli.mdx and
#: "Using what GAIA set up" in docs/cpp/gaia-agent.mdx. The Agent UI picks
#: between the two by which is loaded, so for it either is right.
MODEL_SENT = {"ui": None, "cli": LAST_MODEL, "stdio": SAVED_MODEL}

#: Where a setting from the agent's environment is tested: the surfaces whose
#: agent this suite starts itself, so the setting reaches it.
ENV_SURFACES = ("print", "stdio")


@dataclass(frozen=True)
class Difference:
    """One place the two agents are documented to behave differently."""

    scenario: str
    surface: str
    harness: str
    behaviour: str
    doc: str
    #: Words in *doc* that state it; the suite fails when they are gone.
    quote: str


#: Every difference the tests below allow. One the docs don't state is a bug:
#: add it here only with the sentence that documents it.
EXPECTED_DIFFERENCES = (
    Difference(
        "restart",
        "stdio",
        "gaiacpp",
        "finds GAIA's server once, at start; after it moves, turns end in error",
        "docs/cpp/gaia-agent.mdx",
        "`gaiacpp` finds GAIA's own model server once, at start",
    ),
)


def difference(scenario: str, surface: str, harness: str) -> Optional[Difference]:
    if harness == "gaiapy":
        harness = "gaiacpp"
    for known in EXPECTED_DIFFERENCES:
        if (known.scenario, known.surface, known.harness) == (
            scenario,
            surface,
            harness,
        ):
            return known
    return None


def test_required_binary_never_uses_a_stale_local_build(tmp_path, monkeypatch):
    from tests.integration.harness_contract import world as contract

    monkeypatch.setattr(contract, "REPO", tmp_path)
    monkeypatch.setenv("GAIA_TEST_GAIACPP", " ")
    monkeypatch.delenv("GAIA_TEST_REQUIRE_GAIACPP", raising=False)
    name = "gaiacpp.exe" if os.name == "nt" else "gaiacpp"
    local = tmp_path / "cpp" / "build" / name
    local.parent.mkdir(parents=True)
    local.touch()
    assert gaiacpp_binary() == local.resolve()

    monkeypatch.setenv("GAIA_TEST_REQUIRE_GAIACPP", "1")
    with pytest.raises(FileNotFoundError, match="Set GAIA_TEST_GAIACPP"):
        gaiacpp_binary()
    selected = tmp_path / "selected" / local.name
    monkeypatch.setenv("GAIA_TEST_GAIACPP", str(selected))
    with pytest.raises(FileNotFoundError, match="not a file"):
        gaiacpp_binary()
    selected.parent.mkdir()
    selected.touch()
    assert gaiacpp_binary() == selected.resolve()


def test_every_expected_difference_is_documented():
    undocumented = [
        f"{d.scenario}/{d.surface}/{d.harness}: {d.doc} no longer says {d.quote!r}"
        for d in EXPECTED_DIFFERENCES
        if d.quote not in " ".join((REPO / d.doc).read_text(encoding="utf-8").split())
    ]
    assert not undocumented, "\n".join(undocumented)


# ── the world each harness runs in ──


def _world_base(tmp_path_factory) -> Path:
    """Where the temp homes go: never inside a shared temp folder.

    The Python agent keeps every shared temp folder out of reach whatever the
    person answers, so a folder request could not be allowed there.
    """
    named = os.environ.get("GAIA_TEST_WORLD_ROOT") or os.environ.get("RUNNER_TEMP")
    base = (
        Path(named) / f"harness-contract-{uuid.uuid4().hex[:8]}"
        if named
        else tmp_path_factory.getbasetemp()
    ).resolve()
    shared = {Path("/tmp").resolve(), Path("/var/tmp").resolve()}
    if any(root == base or root in base.parents for root in shared):
        pytest.fail(
            f"the suite's temp homes would be in {base}, inside a shared temp folder "
            "the agents never open. Set GAIA_TEST_WORLD_ROOT to a folder outside "
            "/tmp, or pass --basetemp."
        )
    base.mkdir(parents=True, exist_ok=True)
    return base


@pytest.fixture(scope="session")
def canary():
    """Hold Lemonade's standard port, so an agent that looks there is counted."""
    listener = Canary()
    if not listener.listening:
        listener.close()
        pytest.fail(
            f"port {STANDARD_PORT} is in use, so the suite cannot tell whether an "
            "agent asked Lemonade's standard port. Stop the Lemonade Server "
            "listening there, then run again."
        )
    yield listener
    listener.close()


@pytest.fixture(scope="module", params=HARNESSES)
def world(request, tmp_path_factory, canary):
    harness = request.param
    if gaiacpp_binary() is None:
        pytest.fail(
            "no gaiacpp to test: build it (cmake -S cpp -B cpp/build && cmake --build "
            "cpp/build --target gaiacpp) or set GAIA_TEST_GAIACPP to one. "
            "The Python wrapper also requires gaiacpp."
        )
    root = _world_base(tmp_path_factory) / harness
    made = World(root, src=SRC, source_agent=harness == "gaiapy")
    made.harness = harness
    made.canary = canary
    try:
        made.configure(
            default_model=SAVED_MODEL, last_model=LAST_MODEL, flagship_agent=harness
        )
        made.mark_agent_installed()
        made.start_model_server()
        yield made
    finally:
        made.stop()


@pytest.fixture(autouse=True)
def _logs_of_a_failure(request):
    failed = request.session.testsfailed
    yield
    if request.session.testsfailed > failed and "world" in request.fixturenames:
        print(request.getfixturevalue("world").describe())


@pytest.fixture(scope="module")
def backend(world):
    world.start_backend()
    return world


@pytest.fixture(scope="module")
def _children(world):
    return {}


@pytest.fixture
def child(world, _children):
    """The terminal UI's agent, kept across tests as gaia-cli keeps it.

    Where an agent is documented to find GAIA's server once, at start, the
    terminal UI restarts it after the server moves; so does this.
    """
    stale = _children.get("port") != world.fake_port and difference(
        "restart", "stdio", world.harness
    )
    if "agent" not in _children or stale:
        _children.update(agent=StdioAgent(world, world.harness), port=world.fake_port)
    return _children["agent"]


@pytest.fixture
def ask(request, world):
    """Send one message on *surface*; the agent's questions go to *decide*."""

    def send(surface: str, text: str, decide=None) -> Turn:
        if surface == "ui":
            return ask_ui(request.getfixturevalue("backend"), text, decide)
        if surface == "stdio":
            return request.getfixturevalue("child").ask(text, decide)
        assert decide is None, "gaia -p has nobody to ask"
        return ask_cli(world, text)

    return send


@pytest.fixture
def ask_with(world):
    """An agent started with *env* added, on one of ENV_SURFACES; returns its send."""
    started: List[StdioAgent] = []

    def start(surface: str, **env: str):
        if surface == "print":

            def send(text: str, decide=None) -> Turn:
                assert decide is None, "-p has nobody to ask"
                return ask_print(world, text, **env)

            return send
        agent = StdioAgent(world, world.harness, **env)
        started.append(agent)
        return agent.ask

    yield start
    for agent in started:
        agent.close()


def _require_gaiacpp(why: str) -> None:
    """Skip when the run left gaiacpp out on purpose; fail when it is just missing."""
    if "gaiacpp" not in HARNESSES:
        pytest.skip(f"GAIA_TEST_HARNESSES leaves gaiacpp out, and {why}")
    if gaiacpp_binary() is None:
        pytest.fail(
            f"{why}, and there is none: build it (cmake --build cpp/build --target "
            "gaiacpp) or set GAIA_TEST_GAIACPP."
        )


def _marker(name: str) -> str:
    """Text for one turn that no other turn says; see the fake's --script."""
    return f"{name}-{uuid.uuid4().hex[:8]}"


def _settle(world: World) -> int:
    """Forget what reached the model server and its standard port so far."""
    world.canary.connections()
    return len(world.requests())


def _assert_only_gaias_server(world: World, since: int, model: Optional[str]) -> None:
    chats = world.chats(since)
    assert chats, f"no chat request reached GAIA's model server:\n{world.describe()}"
    refused = [r for r in world.requests()[since:] if r.get("auth") != "ok"]
    assert not refused, f"requests without GAIA's key for its own server: {refused}"
    # The turn's own request is the last; a warm-up before it may be on the
    # other saved model, never on one GAIA wasn't set up with.
    if model is not None:
        assert chats[-1]["model"] == model, [r["model"] for r in chats]
    assert {r["model"] for r in chats} <= {SAVED_MODEL, LAST_MODEL}
    knocks = world.canary.connections()
    assert knocks == 0, (
        f"{knocks} connection(s) to Lemonade's standard port {STANDARD_PORT}, which "
        "is not GAIA's server"
    )


# ── the scenarios ──


@pytest.mark.parametrize("surface", SURFACES)
def test_first_message_reaches_gaias_own_server_on_the_saved_model(world, ask, surface):
    """#8826, #8854: the answer comes from GAIA's server, asked with its key."""
    since = _settle(world)
    turn = ask(surface, "Say hello.")
    assert ANSWER in turn.answer, turn.said
    _assert_only_gaias_server(world, since, MODEL_SENT[surface])


@pytest.mark.parametrize("surface", SURFACES)
def test_no_download_without_consent(request, world, surface):
    """A model that isn't on disk is named, never downloaded behind the person's back."""
    world.configure(default_model=ABSENT_MODEL, last_model=None)
    since = _settle(world)
    try:
        if surface == "ui":
            turn = ask_ui(request.getfixturevalue("backend"), "Say hello.")
        elif surface == "stdio":
            # The child settles its model as it starts.
            turn = StdioAgent(world, world.harness).ask("Say hello.")
        else:
            turn = ask_cli(world, "Say hello.")
    finally:
        world.configure(default_model=SAVED_MODEL, last_model=LAST_MODEL)
    assert not world.pulls(since), f"a download started unasked: {world.pulls(since)}"
    if surface == "ui" and ANSWER in turn.answer:
        # The app answered on a model that is on disk rather than fetch one.
        assert {r["model"] for r in world.chats(since)} <= {SAVED_MODEL, LAST_MODEL}
        return
    assert ANSWER not in turn.answer
    named = {ABSENT_MODEL, friendly_name(ABSENT_MODEL)}
    assert any(n in turn.said for n in named), turn.said
    assert "download" in turn.said.lower(), turn.said


@pytest.mark.parametrize("surface", ["ui", "stdio"])
@pytest.mark.parametrize("answer", ["allow", "deny"])
def test_write_outside_folder_asks_for_the_folder(world, ask, surface, answer):
    """#8858: a path outside the chat's folders is asked about, and the answer holds."""
    target = world.outside / f"{surface}-{answer}.txt"
    said = _marker("write-outside")
    world.play(
        [
            {
                "when": said,
                "tool_calls": [write_call(world.harness, target, "from the agent")],
                "then": "The tool said:",
                "echo_results": True,
            }
        ]
    )
    turn = ask(surface, f"{said} please", lambda prompt: answer == "allow")
    folder = [p for p in turn.prompts if is_folder_request(p, target)]
    assert folder, f"no request to use {target}; the agent asked: {turn.prompts}"
    assert len(turn.prompts) == 1, turn.prompts
    if answer == "allow":
        assert target.read_text(encoding="utf-8") == "from the agent"
    else:
        assert not target.exists()
        assert re.search(
            r"denied|did not allow|declined|refused", turn.answer, re.I
        ), turn.said


@pytest.mark.parametrize("world", ["gaiapy"], indirect=True)
def test_print_flags_take_effect_through_the_python_launcher(world):
    """#8495: `gaia -p --harness gaiapy` flags reach the native agent."""
    target = world.work / "flagged.txt"
    said = _marker("write-inside")
    world.play(
        [
            {
                "when": said,
                "tool_calls": [write_call(world.harness, target, "written")],
                "then": "Done.",
            },
            {"when": "slow-answer", "then": "Too late.", "delay": 8},
        ]
    )
    _settle(world)

    allowed = ask_cli(
        world, f"{said} please", "--dangerously-skip-permissions", "--no-web"
    )
    assert allowed.exit_code == 0, allowed.said
    assert target.read_text(encoding="utf-8") == "written"
    assert WEB_TOOL[world.harness] not in str(allowed.record.get("tool_calls", []))

    target.unlink()
    write_tool = WRITE_TOOL[world.harness][0]
    withheld = ask_cli(
        world,
        f"{said} again",
        "--dangerously-skip-permissions",
        *("--disallowed-tools", write_tool),
    )
    assert not target.exists(), f"{write_tool} ran although --disallowed-tools named it"
    assert "written" not in withheld.answer, withheld.record

    limited = ask_cli(world, "slow-answer please", "--time-limit", "2")
    assert limited.exit_code != 0 and "Too late." not in limited.answer, limited.record
    assert limited.record.get("stop_reason") == "time", limited.record


def test_python_print_works_with_the_native_service(world):
    since = _settle(world)
    turn = ask_cli(world, "Say hello.", harness="gaiapy")
    assert turn.exit_code == 0 and ANSWER in turn.answer, turn.said
    _assert_only_gaias_server(world, since, MODEL_SENT["cli"])


def _auto_chat(world, folder: Path) -> str:
    """A new chat in *folder* on Auto."""
    made = world.api("POST", "/api/sessions", json={"folders": [str(folder)]})
    assert made.status_code == 200, made.text
    session = made.json()["id"]
    mode = world.api("PUT", f"/api/chat/permissions/{session}", json={"mode": "auto"})
    assert mode.status_code == 200, mode.text
    return session


def _auto_turn(world, folder: Path, call, decide=None, session=None) -> Turn:
    """One turn of *session*, else a new chat in *folder* on Auto, whose model makes *call*."""
    said = _marker("auto-turn")
    world.play(
        [
            {"when": "You check one action an AI assistant", "then": "ALLOW"},
            {"when": said, "tool_calls": [call], "then": "Done."},
        ]
    )
    session = session or _auto_chat(world, folder)
    return ask_ui(world, f"{said} please", decide, session)


def test_auto_works_in_the_chat_folder_without_asking(backend):
    """Routine work in a folder with a space in its name: files and commands."""
    world = backend
    cafe = world.outside / _marker("auto") / "Harbor Coffee"
    (cafe / "site").mkdir(parents=True)
    page = "<p>coffee</p>\n" * 700  # past what Auto's own check reads

    turn = _auto_turn(world, cafe, write_call(world.harness, "site/index.html", page))
    assert turn.prompts == [], turn.prompts
    assert (cafe / "site" / "index.html").read_text(encoding="utf-8") == page

    if world.harness == "gaiacpp":
        at = cafe.as_posix()
        line = f'mkdir -p "{at}/site/img" && cd "{at}/site" && (ls >/dev/null 2>&1)'
        turn = _auto_turn(world, cafe, shell_call(world.harness, line))
        assert turn.prompts == [], turn.prompts
        assert (cafe / "site" / "img").is_dir(), turn.events


def test_auto_asks_once_about_a_place_outside_the_chat_folder(backend):
    world = backend
    cafe = world.outside / _marker("auto") / "Harbor Coffee"
    outside = cafe.parent / "Old Stuff"
    cafe.mkdir(parents=True)
    outside.mkdir()
    for call in (
        write_call(world.harness, "../Old Stuff/a.txt", "x" * 9000),
        shell_call(world.harness, f'mkdir -p "{outside.as_posix()}/img"'),
    ):
        turn = _auto_turn(world, cafe, call, lambda prompt: False)
        assert len(turn.prompts) == 1, turn.prompts
        assert "Old Stuff" in str(turn.prompts[0]), turn.prompts
    assert list(outside.iterdir()) == []


def test_a_command_gets_one_card_for_every_place_it_reaches(backend):
    """Once opens the places for that run, "always" for the chat, a no for neither."""
    world = backend
    if world.harness != "gaiacpp":
        pytest.skip("gaiapy asks about each place itself")
    root = world.outside / _marker("places")
    chat, one, two = root / "Harbor Coffee", root / "Old Stuff", root / "Third Place"
    for folder in (chat, one, two):
        folder.mkdir(parents=True)
    (one / "a.txt").write_text("from one", encoding="utf-8")

    def copy(name, extra=""):
        line = f'cp "{one.as_posix()}/a.txt" "{two.as_posix()}/{name}"{extra}'
        return shell_call(world.harness, line)

    def answered(call, answer, session):
        turn = _auto_turn(world, chat, call, lambda _: answer, session)
        for prompt in turn.prompts:
            assert prompt["tool"] == "run_shell_command", prompt
            named = str(prompt["args"]["_places"])
            assert "Old Stuff" in named and "Third Place" in named, prompt
            # An app that predates the list still shows the places, and Auto still asks.
            assert "Old Stuff" in prompt["args"]["_risk_note"], prompt
            assert prompt["always_scope"] == "these places", prompt
        return len(turn.prompts)

    session = _auto_chat(world, chat)
    local = " && curl -s http://127.0.0.1:9/"  # a second reason to ask
    assert answered(copy("no.txt", local), False, session) == 1
    assert answered(copy("once.txt"), True, session) == 1
    assert answered(copy("again.txt"), True, session) == 1, "once opened it for good"
    assert answered(copy("kept.txt"), "always", session) == 1
    assert answered(copy("kept.txt"), True, session) == 0, "the chat's yes was lost"
    made = {p.name for p in two.iterdir()}
    assert made == {"once.txt", "again.txt", "kept.txt"}
    assert answered(copy("other.txt"), False, _auto_chat(world, chat)) == 1


def test_a_commands_card_never_keeps_a_system_or_credential_folder(backend):
    world = backend
    if world.harness != "gaiacpp":
        pytest.skip("gaiapy asks about each place itself")
    root = world.outside / _marker("kept")
    chat, plain = root / "Harbor Coffee", root / "Old Stuff"
    chat.mkdir(parents=True)
    plain.mkdir()
    home = Path(world.env()["USERPROFILE" if os.name == "nt" else "HOME"])
    system = "C:/Windows/gaia-x" if os.name == "nt" else "/opt/../root/gaia-x"
    if sys.platform == "darwin":  # it has no /root
        system = "/Library/LaunchDaemons/gaia-x"
    for place in (home / ".ssh" / "x", home, system):
        at = Path(place).as_posix()
        line = f'mkdir -p "{plain.as_posix()}/new" "{at}"'
        turn = _auto_turn(world, chat, shell_call(world.harness, line), lambda _: False)
        assert len(turn.prompts) <= 1, turn.prompts
        for prompt in turn.prompts:
            assert not prompt.get("always_scope"), prompt
    assert list(plain.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="making a symlink needs admin on Windows")
def test_a_yes_covers_only_the_places_its_card_listed(backend):
    """A link pointed elsewhere while the card waits is asked about again."""
    world = backend
    if world.harness != "gaiacpp":
        pytest.skip("gaiapy asks about each place itself")
    root = world.outside / _marker("moved")
    chat, one, two = root / "Harbor Coffee", root / "Old Stuff", root / "Third Place"
    for folder in (chat, one, two):
        folder.mkdir(parents=True)
    link = chat / "link"
    link.symlink_to(one, target_is_directory=True)

    def decide(prompt):
        if "Third Place" in str(prompt["args"]["_places"]):
            return False
        link.unlink()
        link.symlink_to(two, target_is_directory=True)
        return True

    call = shell_call(world.harness, f'touch "{chat.as_posix()}/link/x.txt"')
    turn = _auto_turn(world, chat, call, decide)
    assert len(turn.prompts) == 2, turn.prompts
    assert list(one.iterdir()) == list(two.iterdir()) == []


@pytest.mark.parametrize("surface", SURFACES)
def test_model_server_restart_on_new_port_is_followed(world, ask, surface):
    """#8854: GAIA's server comes back on another port and the next message works."""
    assert ANSWER in ask(surface, "Say hello.").answer
    old = world.fake_port
    world.stop_model_server()
    port = free_port()
    assert port != old
    world.start_model_server(port)
    since = _settle(world)

    turn = ask(surface, "Say hello again.")
    if difference("restart", surface, world.harness):
        assert f":{old}" in turn.error, turn.said
        assert not world.chats(since)
        return
    assert ANSWER in turn.answer, turn.said
    _assert_only_gaias_server(world, since, MODEL_SENT[surface])


@pytest.mark.parametrize("world", ["gaiapy"], indirect=True)
def test_legacy_setting_keeps_the_same_agent_between_messages(world, backend):
    """The same chat on either spelling keeps the native process."""
    _require_gaiacpp("switching agents needs a gaiacpp")
    session = ui_session(world)

    def choose(program: str):
        return world.api("PUT", "/api/settings", json={"flagship_agent": program})

    try:
        for program in ("gaiapy", "gaiacpp", "gaiapy"):
            switched = choose(program)
            assert switched.status_code == 200, switched.text
            since = _settle(world)
            turn = ask_ui(world, f"Say hello, {program}.", session=session)
            assert ANSWER in turn.answer, turn.said
            assert world.agent_program() == "gaiacpp"
            _assert_only_gaias_server(world, since, MODEL_SENT["ui"])

        # Mid-answer: the turn is waiting on the person, and a switch would end it.
        target = world.work / "mid-answer.txt"
        said = _marker("write-inside")
        world.play(
            [
                {
                    "when": said,
                    "tool_calls": [write_call("gaiapy", target, "x")],
                    "then": "Ok.",
                }
            ]
        )
        refusals = []

        def deny_after_trying_to_switch(prompt) -> bool:
            refusals.append(choose("gaiacpp"))
            return False

        ask_ui(world, f"{said} please", deny_after_trying_to_switch, session=session)
        assert [r.status_code for r in refusals] == [200], [r.text for r in refusals]
        # An equivalent choice is a no-op, even for a legacy on-disk spelling.
        assert world.config()["flagship_agent"] == world.harness
        assert world.api("GET", "/api/settings").json()["flagship_agent"] == "gaiacpp"
        assert world.agent_program() == "gaiacpp"
        assert not target.exists()
    finally:
        world.configure(flagship_agent="gaiapy")


@pytest.fixture
def fresh_pc(tmp_path_factory, canary):
    """A PC where GAIA was just installed: no model downloaded, no agent chosen.

    The Python agent's install record is written ahead: fetching its build from
    the hub is the setup journey's job (src/gaia/apps/webui/e2e).
    """
    _require_gaiacpp("setup with gaiacpp chosen needs a gaiacpp")
    root = _world_base(tmp_path_factory) / f"fresh-{uuid.uuid4().hex[:8]}"
    made = World(root, src=SRC, source_agent=False)
    made.harness = "gaiacpp"
    made.canary = canary
    try:
        made.mark_agent_installed()
        made.mark_model_server_installed()
        made.start_model_server(models=[], FAKE_LEMONADE_PULL_SECONDS="0.2")
        yield made
    finally:
        made.stop()


def _run_setup_with_gaiacpp(world: World) -> dict:
    """What Customize > gaiacpp > Continue does, then wait for setup to end."""
    world.start_backend()
    chosen = world.api("PUT", "/api/settings", json={"flagship_agent": "gaiacpp"})
    assert chosen.status_code == 200, chosen.text
    started = world.api("POST", "/api/setup/run", json={})
    assert started.status_code == 200, started.text
    deadline = time.monotonic() + 120
    status = started.json()
    while status["state"] in ("running", "verifying") and time.monotonic() < deadline:
        time.sleep(0.25)
        status = world.api("GET", "/api/setup/status").json()
    return status


def test_first_run_setup_with_gaiacpp_chosen_reaches_ready(fresh_pc):
    """#8854: setup's own test chat runs on gaiacpp, and so does the first real chat."""
    world = fresh_pc
    since = _settle(world)
    status = _run_setup_with_gaiacpp(world)
    tests = {row["job"]: row for row in status.get("tests", [])}
    assert status["state"] == "ready", f"{status.get('error')}\n{tests}"
    assert tests["agent"]["state"] == "passed", tests["agent"]
    assert world.agent_program() == "gaiacpp"

    turn = ask_ui(world, "Say hello.")
    assert ANSWER in turn.answer, turn.said
    refused = [r for r in world.requests()[since:] if r.get("auth") != "ok"]
    assert not refused, f"requests without GAIA's key for its own server: {refused}"
    assert world.canary.connections() == 0
    # The chat runs on a model setup downloaded, not on one it would have to fetch.
    assert world.chats(since)[-1]["model"] in {r["model"] for r in world.pulls(since)}


def test_setup_names_the_agent_when_gaiacpp_cannot_reach_the_server(fresh_pc):
    """A gaiacpp that can't find GAIA's server fails setup's agent test, not a later chat."""
    world = fresh_pc
    home = world.root / "blind" / "home"
    home.mkdir(parents=True)
    # Run the actual engine with no record of GAIA's server.
    world.gaiacpp = fixture_command(
        home.parent,
        "gaiacpp",
        f"""import os, subprocess, sys
os.environ.update(HOME={str(home)!r}, USERPROFILE={str(home)!r}, GAIA_HOME={str(home / ".gaia")!r})
sys.exit(subprocess.call([{str(gaiacpp_binary())!r}, *sys.argv[1:]]))
""",
    )
    _settle(world)

    status = _run_setup_with_gaiacpp(world)
    tests = {row["job"]: row for row in status.get("tests", [])}
    assert status["state"] != "ready", status
    assert (
        tests["agent"]["state"] == "failed" and tests["agent"]["kind"] == "agent"
    ), tests
    assert tests["agent"]["error"], "the failed agent row says nothing"
    passed = {job for job, row in tests.items() if row["state"] == "passed"}
    assert {"server", "chat"} <= passed, f"only the agent should have failed: {tests}"
    assert (
        world.canary.connections() > 0
    ), "gaiacpp was expected to look on the standard port"


@pytest.mark.parametrize("surface", ["cli", "print"])
def test_gated_tool_in_a_print_run(world, surface):
    """`gaiacpp -p` runs a write with no flag; the Python agent's `-p` refuses it.

    Starting ``gaiacpp -p`` is the yes to its tools. The Python agent has nobody
    to ask, so it exits 1 and names the flag. ``print`` runs the agent's own
    ``-p``: ``gaiacpp -p`` itself, not through the daemon.
    """
    target = world.work / f"unapproved-{surface}.txt"
    said = _marker("write-inside")
    world.play(
        [
            {
                "when": said,
                "tool_calls": [write_call(world.harness, target, "x")],
                "then": "Done.",
            }
        ]
    )
    ask = ask_cli if surface == "cli" else ask_print
    turn = ask(world, f"{said} please")
    if world.harness == "gaiacpp":
        assert (
            turn.exit_code == 0 and target.read_text(encoding="utf-8") == "x"
        ), turn.record
        return
    assert turn.exit_code == 1 and not target.exists(), turn.record
    assert "--dangerously-skip-permissions" in turn.said, turn.record


# ── settings and servers both agents read ──

#: The stub MCP servers the gaia_mcp eval stages, and what one of them answers.
#: Planted values: eval/scenarios/GAIA_FIXTURE_VALUES.md.
MCP_STUB = REPO / "tests" / "fixtures" / "gaia" / "mcp_stub" / "stage_mcp_stub.py"
MCP_LOOKUP = {
    "name": "mcp_acme_orders_lookup_order",
    "arguments": {"order_id": "ACME-40417"},
}
MCP_TRACKING_ID = "PW-7731-QX"


@pytest.fixture
def mcp_stub(world):
    """The stub servers in this world's ``mcp_servers.json``, as the eval stages them."""

    def stage(action: str) -> None:
        done = world.run([sys.executable, str(MCP_STUB), action])
        assert done.returncode == 0, f"{MCP_STUB} {action}:\n{done.stderr}"

    stage("install")
    try:
        yield
    finally:
        stage("remove")


@pytest.mark.parametrize("surface", SURFACES)
def test_connected_mcp_server_offers_its_tool(world, ask, mcp_stub, surface):
    """#9965: a server in ``mcp_servers.json`` reaches the model, and its tool runs."""
    said = _marker("mcp-lookup")
    world.play(
        [
            {
                "when": said,
                "tool_calls": [MCP_LOOKUP],
                "then": "The order system said:",
                "echo_results": True,
            }
        ]
    )
    # The tool says it is read-only, so `gaia -p` runs it unasked; elsewhere a
    # question is answered yes, so it can't pass for a missing tool.
    decide = None if surface == "cli" else (lambda prompt: True)
    turn = ask(surface, f"{said} please", decide)
    assert MCP_TRACKING_ID in turn.answer, turn.said


class _LoopbackPage(ThreadingHTTPServer):
    """One page on 127.0.0.1, recording every path asked for."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.paths: List[str] = []
        super().__init__(("127.0.0.1", 0), _PageHandler)

    def server_bind(self) -> None:
        # HTTPServer's own looks up this host's name, which can stall a runner.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/page.html"


class _PageHandler(BaseHTTPRequestHandler):
    server: _LoopbackPage

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        self.server.paths.append(self.path)
        if self.path != "/page.html":
            self.send_error(404)
            return
        body = (
            "<html><head><title>Loopback page</title></head><body>"
            f"<p>The code on this page is {self.server.text}.</p></body></html>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def loopback_page():
    page = _LoopbackPage(_marker("loopback-page"))
    threading.Thread(target=page.serve_forever, daemon=True).start()
    try:
        yield page
    finally:
        page.shutdown()
        page.server_close()


@pytest.mark.parametrize("surface", ENV_SURFACES)
@pytest.mark.parametrize("listed,fetched", [("127.0.0.1", True), ("localhost", False)])
def test_web_allowed_hosts_opens_loopback_to_a_listed_host_only(
    world, ask_with, loopback_page, surface, listed, fetched
):
    """#9971: a loopback page is read when its host, as written, is in the list."""
    said = _marker("fetch-loopback")
    world.play(
        [
            {
                "when": said,
                "tool_calls": [fetch_call(world.harness, loopback_page.url)],
                "then": "The page said:",
                "echo_results": True,
            }
        ]
    )
    send = ask_with(surface, GAIA_WEB_ALLOWED_HOSTS=listed)
    turn = send(f"{said} please")
    if fetched:
        assert loopback_page.text in turn.answer, turn.said
        return
    # Another name for the same address is not the listed host.
    assert loopback_page.text not in turn.said, turn.said
    assert not loopback_page.paths, f"the page was asked for: {loopback_page.paths}"


@pytest.mark.parametrize("surface", ENV_SURFACES)
def test_auto_approve_tools_runs_a_gated_write_and_nothing_wider(
    world, ask_with, surface
):
    """GAIA_AUTO_APPROVE_TOOLS (#10012): a gated write runs without a card; an
    unchecked shell command and a folder outside the allowed ones stay refused.

    gaiacpp runs the shell command on both surfaces. ``gaiacpp -p`` also has full
    access whether or not the variable is set, so the outside folder is written."""
    harness = world.harness
    scope = world.work
    inside = scope / f"auto-approved-{surface}.txt"
    outside = world.outside / f"auto-approved-{surface}.txt"
    made = world.work / f"auto-approved-{surface}-folder"
    send = ask_with(surface, GAIA_AUTO_APPROVE_TOOLS="1")
    # -p has nobody to ask; on stdio a question is answered no.
    decide = None if surface == "print" else (lambda prompt: False)

    def turn(name: str, call: dict) -> Turn:
        # One rule at a time: the stdio chat keeps its earlier messages.
        said = _marker(name)
        world.play([{"when": said, "tool_calls": [call], "then": "Done."}])
        return send(f"{said} please", decide)

    wrote = turn("auto-write", write_call(harness, inside, "pre-approved"))
    if (harness, surface) == ("gaiapy", "print"):
        assert wrote.exit_code == 1 and not inside.exists(), wrote.record
        assert wrote.record["error_kind"] == "refused"
        return
    assert inside.read_text(encoding="utf-8") == "pre-approved", wrote.said
    assert not wrote.prompts, wrote.prompts
    if surface == "print":
        assert wrote.exit_code == 0, wrote.record

    full_access = (harness, surface) == ("gaiacpp", "print")
    ran = turn("auto-shell", shell_call(harness, f"mkdir {made.name}"))
    assert made.is_dir(), f"gaiacpp ({surface}) did not run mkdir: {ran.said}"
    assert not ran.prompts, f"the command was asked about, not refused: {ran.prompts}"

    reached = turn("auto-outside", write_call(harness, outside, "pre-approved"))
    if full_access:
        assert outside.read_text(encoding="utf-8") == "pre-approved", reached.said
    else:
        assert not outside.exists(), f"{outside} was written: {reached.said}"


def test_ui_command_confirmation_help_links_to_permissions(world, backend):
    """The local model asked this when a user wanted fewer command prompts."""
    said = _marker("command-confirmation")
    call = {"name": "app_help", "arguments": {"topic": "disable command confirmation"}}
    world.play([{"when": said, "tool_calls": [call], "then": "See Permissions."}])
    turn = ask_ui(backend, f"{said} How can I stop the command prompts?")
    assert not turn.error, turn.said
    cards = [e for e in turn.events if e.get("render") == "app_help"]
    assert [card["data"]["items"] for card in cards] == [
        [{"open": "settings.permissions.full_access"}]
    ], turn.events


def test_ui_can_undo_a_native_write_without_losing_a_later_edit(world, backend):
    session = ui_session(backend)
    target = world.work / "undo-note.txt"
    target.write_bytes(b"original\r\n")
    said = _marker("undo")
    world.play(
        [
            {
                "when": said,
                "tool_calls": [write_call(world.harness, target, "from the agent")],
                "then": "Saved.",
            }
        ]
    )
    result = ask_ui(backend, f"{said} write the file", lambda _: True, session=session)
    assert not result.error, result.error
    assert target.read_bytes() == b"from the agent"
    url = f"/api/sessions/{session}/changes"
    response = world.api("GET", url)
    assert response.status_code == 200, response.text
    [turn] = response.json()["turns"]
    assert turn["message_id"] is not None and turn["finished_at"]
    assert not turn["incomplete"]
    changes = f"{url}/{turn['turn_id']}"
    diff = world.api("GET", changes + "/diff")
    assert (
        diff.status_code == 200
        and "original" in diff.text
        and "from the agent" in diff.text
    )
    target.write_bytes(b"new user edit")
    conflict = world.api("POST", changes + "/undo", json={})
    assert conflict.status_code == 409, conflict.text
    assert target.read_bytes() == b"new user edit"
    target.write_bytes(b"from the agent")
    restored = world.api("POST", changes + "/undo", json={})
    assert restored.status_code == 200, restored.text
    assert target.read_bytes() == b"original\r\n"


def test_ui_undo_removes_only_new_files_and_empty_created_dirs(world, backend):
    session = ui_session(backend)
    folder = world.work / "new-folder"
    target = folder / "sub" / "created.txt"
    said = _marker("undo-create")
    world.play(
        [
            {
                "when": said,
                "tool_calls": [write_call(world.harness, target, "created")],
                "then": "Saved.",
            }
        ]
    )
    result = ask_ui(backend, f"{said} create the file", lambda _: True, session=session)
    assert not result.error, result.error
    assert target.read_text(encoding="utf-8") == "created"
    keep = folder / "user.txt"
    keep.write_bytes(b"another file")
    url = f"/api/sessions/{session}/changes"
    [turn] = world.api("GET", url).json()["turns"]
    response = world.api("POST", f"{url}/{turn['turn_id']}/undo", json={})
    assert response.status_code == 200, response.text
    assert not target.parent.exists()
    assert keep.read_bytes() == b"another file"
