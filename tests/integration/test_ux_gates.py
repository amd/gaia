# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""How long GAIA itself makes a person wait, on every pull request, with no GPU.

The real Agent UI backend, daemon and gaiacpp talk to a fake model server that
keeps a prompt cache per slot, as the real engines do. So this counts what a
model would have to read again, how many requests a message costs, and GAIA's own
time around them. Every limit is in ``eval/ux_gates.json``; none is here.

v0.28.2-rc8 shipped 13-second follow-ups on Loom (#11257) and 85-second waits on
large command output (#11248) with every lane green. Both show up here as counts.

Times are GAIA's own overhead only, and each is the best of many turns spread over
the run, with more taken before one fails: a busy runner slows some of them, a
regression slows all.

Run by build_agents.yml on the gaiacpp it built, and by test_distributed_seams.yml
for changes on the Python side.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

import pytest

from gaia.harness_modes import MODES, gaiacpp_flags, resolve
from tests.integration.harness_contract.surfaces import (
    StdioAgent,
    ask_print,
    shell_call,
    ui_session,
)
from tests.integration.harness_contract.world import (
    _TITLE_PROMPT,
    World,
    gaiacpp_binary,
    sse_events,
)
from util.ux_gates import UxGateFailure, gate

pytestmark = pytest.mark.integration

FULL_MODEL = "Qwen4-35B-A3B-GGUF"
SMALL_MODEL = "Gemma-4-E4B-it-GGUF"
#: Engine -> the model GAIA offers on it. At Light and Balanced, which is every PC
#: with up to 32 GB, GAIA loads llama.cpp with one slot; at Full, with three. The
#: server takes the number from that load. Loom and FastFlowLM keep several prompts
#: but continue only from a whole one.
ENGINES = {
    "llamacpp": FULL_MODEL,
    "loom": "Qwen4-35B-A3B-Loom",
    "flm": "gemma4-it-e4b-FLM",
}
#: Every size on the engine most people run, and the largest on the others.
CHATS = [("llamacpp", size) for size in MODES] + [("loom", "full"), ("flm", "full")]
#: What Loom thinks before it answers; its next prompt has to carry it.
LOOM_REASONING = "The user wants a short reply, so I will give one."
FOLLOW_UPS = (2, 3, 4)
REPLY = " ".join(f"word{i}" for i in range(20))
WORD_SECONDS = 0.02
#: No request for this long means GAIA has finished its background work.
QUIET_SECONDS = 1.0
SLOW_READ_SECONDS = 20


def case(metric: str, name: str):
    """A parameter for *name*, expected to fail while the table names an open issue."""
    issue = gate(metric).known_issue(name)
    marks = []
    if issue:
        reason = f"#{issue}: once this passes, delete its expected_failures entry"
        marks = [pytest.mark.xfail(strict=True, raises=UxGateFailure, reason=reason)]
    return pytest.param(name, marks=marks, id=name)


@dataclass
class Message:
    """One message through the app, on one clock with the model server's log."""

    sent: float
    ended: float = 0.0
    events: List[Dict[str, Any]] = field(default_factory=list)
    requests: List[Dict[str, Any]] = field(default_factory=list)

    def at(self, kind: str) -> float:
        """When the first event of *kind* reached the app."""
        found = [e["at"] for e in self.events if e["type"] == kind]
        assert found, f"no {kind!r} event; got {[e['type'] for e in self.events]}"
        return found[0]

    @property
    def chats(self) -> List[Dict[str, Any]]:
        return [r for r in self.requests if "reread_tokens" in r]

    @property
    def turns(self) -> List[Dict[str, Any]]:
        """The chat's own requests: they carry the tools, side questions don't."""
        found = [r for r in self.chats if r["tools"]]
        assert found, f"the chat's own request never came: {self.requests}"
        return found

    def replied(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """The times of the reply to *request*."""
        return next(
            r
            for r in self.requests
            if r["method"] == "SENT" and r["received"] == request["received"]
        )


def _settled(world: World) -> int:
    """Wait for background requests to stop, as they do while a person reads."""
    seen = -1
    while seen != (now := len(world.requests())):
        seen = now
        time.sleep(QUIET_SECONDS)
    return seen


def _send(world: World, session: str, text: str, stop_at: str = "") -> Message:
    since = len(world.requests())
    message = Message(sent=time.time())
    body = {"session_id": session, "message": text, "stream": True}
    with world.api(
        "POST", "/api/chat/send", json=body, stream=True, timeout=90
    ) as reply:
        assert reply.status_code == 200, reply.text
        for event in sse_events(reply):
            message.events.append({**event, "at": time.time()})
            assert event["type"] != "agent_error", f"{event}\n{world.describe()}"
            if stop_at == "chunk" and event["type"] == "chunk":
                stop_at = _stop(world, session, message)
            elif stop_at == "step" and "Step 1" in str(event.get("message")):
                # Sent as the request goes out; the reply is seconds away.
                time.sleep(0.5)
                stop_at = _stop(world, session, message)
    message.ended = time.time()
    settled = _settled(world)
    message.requests = world.requests()[since:settled]
    return message


def _stop(world: World, session: str, message: Message) -> str:
    message.events.append({"type": "stop_pressed", "at": time.time()})
    reply = world.api("POST", "/api/chat/cancel", json={"session_id": session})
    assert reply.status_code == 200, reply.text
    return ""


def _new_world(root: Path, engine: str, size: str) -> World:
    if gaiacpp_binary() is None:
        pytest.fail(
            "no gaiacpp to measure: build it (cmake -S cpp -B cpp/build && cmake --build "
            "cpp/build --target gaiacpp) or set GAIA_TEST_GAIACPP to one."
        )
    model = ENGINES[engine]
    world = World(root / uuid.uuid4().hex[:8], source_agent=False)
    world.harness = "gaiacpp"
    world.configure(
        default_model=model,
        last_model=model,
        flagship_agent="gaiacpp",
        harness_mode=size,
    )
    world.mark_agent_installed()
    # On Loom the title comes back empty, as it did in #11257.
    title = "" if engine == "loom" else "One Word Replies"
    rules = [{"when": _TITLE_PROMPT, "then": title}, *_script(world)]
    if engine == "loom":
        rules = [{**rule, "reasoning": LOOM_REASONING} for rule in rules]
    world.play(rules)
    world.start_model_server(
        models=[model, SMALL_MODEL],
        FAKE_LEMONADE_PROMPT_CACHE="1",
        FAKE_LEMONADE_TOKEN_SECONDS=str(WORD_SECONDS),
        FAKE_LEMONADE_LOG_SYSTEM="1",
        **({"FAKE_LEMONADE_NPU": "1"} if engine == "flm" else {}),
    )
    return world


#: Prints about the named number of characters of log lines, then notes the time.
_BIG_OUTPUT = """import random, sys, time
random.seed(1)
lines, size = [], 0
while size < int(sys.argv[1]):
    lines.append("%06d ERROR %f 0x%x" % (size, random.random(), random.getrandbits(60)))
    size += len(lines[-1]) + 1
sys.stdout.write("\\n".join(lines) + "\\n")
sys.stdout.flush()
open(sys.argv[2], "w").write(repr(time.time()))
"""
#: 80 KB is what #11248 summarized for 85 seconds; 1 MB is a whole build log.
BIG_OUTPUTS = {"80KB": 80_000, "1MB": 1_000_000}


def _script(world: World) -> List[Dict[str, Any]]:
    program = world.work / "big_output.py"
    program.write_text(_BIG_OUTPUT, encoding="utf-8")
    python = Path(sys.executable).as_posix()

    def run(name: str, size: int) -> Dict[str, Any]:
        done = (world.work / f"{name}.time").as_posix()
        command = f'"{python}" "{program.as_posix()}" {size} "{done}"'
        call = shell_call("gaiacpp", command)
        return {"when": f"print {name}", "tool_calls": [call], "then": REPLY}

    return [
        *(run(name, size) for name, size in BIG_OUTPUTS.items()),
        run("little", 20),
        {"when": "count slowly", "then": " ".join(["counting"] * 80)},
        {"when": "read slowly", "then": REPLY, "delay": SLOW_READ_SECONDS},
        {"when": "write slowly", "then": " ".join(["word"] * 2000)},
        {"when": "Reply", "then": REPLY},
    ]


@pytest.fixture(scope="module")
def root(tmp_path_factory) -> Path:
    named = os.environ.get("GAIA_TEST_WORLD_ROOT") or os.environ.get("RUNNER_TEMP")
    return Path(named) / "ux-gates" if named else tmp_path_factory.mktemp("ux-gates")


def _measure_chat(world: World, messages: int) -> Dict[int, Message]:
    """A new chat of *messages* short messages, by number."""
    # The agent repeats its folder listing when it changes. Unrelated writes to
    # the checkout during a build would look like a prompt cache regression.
    world.start_backend(working_dir=world.work)
    session = ui_session(world)
    _settled(world)
    return {
        n: _send(world, session, f"Reply with only the word number{n}")
        for n in range(1, messages + 1)
    }


@pytest.fixture(scope="module")
def app(root):
    """The app on llama.cpp at full size. Its times count, so it runs alone."""
    world = _new_world(root, "llamacpp", "full")
    try:
        world.chat = _measure_chat(world, FOLLOW_UPS[-1])
        yield world
    finally:
        world.stop()


@pytest.fixture(scope="module")
def other_chats(root):
    """The rest of CHATS, at the same time: only their counts are read."""

    def measure(chat):
        world = _new_world(root, *chat)
        try:
            return chat, _measure_chat(world, 3)
        finally:
            world.stop()

    rest = [chat for chat in CHATS if chat != ("llamacpp", "full")]
    with ThreadPoolExecutor(len(rest)) as pool:
        return dict(pool.map(measure, rest))


@pytest.fixture
def chat(request):
    """``ui/<engine>/<size>/...`` -> that chat's messages."""

    def find(name: str) -> Dict[int, Message]:
        key = tuple(name.split("/")[1:3])
        if key == ("llamacpp", "full"):
            return request.getfixturevalue("app").chat
        return request.getfixturevalue("other_chats")[key]

    return find


def _full_access_session(world: World) -> str:
    session = ui_session(world)
    allowed = world.api(
        "PUT", f"/api/chat/permissions/{session}", json={"mode": "full_access"}
    )
    assert allowed.status_code == 200, allowed.text
    return session


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


# ── what the model has to read again ──


def test_short_replies_need_just_one_answer_call(chat):
    """The request counts on either side would miss two calls in the middle."""
    for engine, size in CHATS:
        case_name = f"ui/{engine}/{size}/message-1"
        for n, message in chat(case_name).items():
            assert len(message.turns) == 1, (engine, size, n, len(message.turns))


def test_follow_ups_use_the_isolated_working_folder(app):
    """A build writing to the checkout must not change the next chat prompt."""
    system = app.chat[1].turns[0]["system"]
    assert app.work.resolve().as_posix() in system.replace("\\", "/")


@pytest.mark.parametrize(
    "name",
    [
        case("reread_tokens", f"ui/{engine}/{size}/message-{n}")
        for engine, size in CHATS
        for n in (2, 3)
    ],
)
def test_a_follow_up_is_not_read_from_the_start(chat, name):
    turn = chat(name)[int(name[-1])].turns[0]
    gate("reread_tokens").check(name, turn["reread_tokens"])


@pytest.mark.parametrize(
    "name", [case("reread_tokens", f"stdio/llamacpp/full/message-{n}") for n in (2, 3)]
)
def test_a_follow_up_in_the_terminal_is_not_read_from_the_start(terminal, name):
    turn = [r for r in terminal[int(name[-1])] if r.get("tools")][0]
    gate("reread_tokens").check(name, turn["reread_tokens"])


@pytest.fixture(scope="module")
def terminal(root) -> Dict[int, List[Dict[str, Any]]]:
    """Three messages to gaiacpp as the terminal UI runs it: each one's requests."""
    world = _new_world(root, "llamacpp", "full")
    found = {}
    try:
        agent = StdioAgent(world, "gaiacpp")
        since = _settled(world)
        for n in (1, 2, 3):
            turn = agent.ask(f"Reply with only the word number{n}")
            assert "word0" in turn.answer, turn.said
            ended = _settled(world)
            found[n], since = world.requests()[since:ended], ended
    finally:
        world.stop()
    return found


def test_a_resumed_print_run_is_not_read_from_the_start(root):
    name = "print/llamacpp/full/message-2"
    world = _new_world(root, "llamacpp", "full")
    try:
        first = ask_print(world, "Reply with only the word number1")
        since = len(world.requests())
        resumed = first.record["session_id"]
        ask_print(world, "Reply with only the word number2", "--resume", resumed)
        turn = [r for r in world.requests()[since:] if r.get("tools")][0]
    finally:
        world.stop()
    gate("reread_tokens").check(name, turn["reread_tokens"])


# ── how many model requests a message costs ──


@pytest.mark.parametrize(
    "name",
    [
        case("requests_before_answer", f"ui/{engine}/{size}/message-{n}")
        for engine, size in CHATS
        for n in (1, 2)
    ],
)
def test_requests_that_make_the_message_wait(chat, name):
    measured = chat(name)[int(name[-1])]
    own = measured.turns[0]["received"]
    before = [r for r in measured.chats if r["received"] < own]
    gate("requests_before_answer").check(name, len(before))


@pytest.mark.parametrize(
    "name",
    [
        case("requests_after_answer", f"ui/{engine}/{size}/message-{n}")
        for engine, size in CHATS
        for n in (1, 2)
    ],
)
def test_requests_after_the_answer(chat, name):
    """Background work after a reply: on a one-slot engine it pushes the chat out."""
    measured = chat(name)[int(name[-1])]
    own = measured.turns[-1]["received"]
    after = [r for r in measured.chats if r["received"] > own]
    gate("requests_after_answer").check(name, len(after))


# ── tool results, small and large ──


def _output_turn(app: World, name: str):
    """A turn whose command prints *name*'s output: the message, and its end."""
    done = app.work / f"{name}.time"
    done.unlink(missing_ok=True)
    message = _send(app, _full_access_session(app), f"print {name} now")
    assert done.is_file(), f"the command never ran: {message.events}\n{app.describe()}"
    return message, float(done.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def big_outputs(app):
    """Size -> three turns that printed it, with when each command finished."""
    found: Dict[str, Any] = {name: [] for name in ("little", *BIG_OUTPUTS)}
    for _ in range(3):
        # In rounds, so one busy moment can't slow every turn of a size.
        for name, done in found.items():
            done.append(_output_turn(app, name))
    return found


#: How many more times to measure before a slow time counts.
EXTRA_TRIES = 6


def _check_time(metric: str, name: str, waits: List[float], again) -> None:
    """Gate the fastest of *waits*, first taking more with *again* if it is slow."""
    limit = gate(metric).limit(name)
    for _ in range(EXTRA_TRIES):
        if _ms(min(waits)) <= limit:
            break
        waits.append(again())
    gate(metric).check(name, _ms(min(waits)))


def _after_the_command(turn) -> float:
    """Seconds from the turn's command finishing to the next model request."""
    message, finished = turn
    return message.turns[1]["received"] - finished


def _check_after_the_command(app, metric, name, turns, output: str) -> None:
    waits = [_after_the_command(turn) for turn in turns[output]]
    again = lambda: _after_the_command(_output_turn(app, output))  # noqa: E731
    _check_time(metric, name, waits, again)


def test_tool_result_to_next_request(app, big_outputs):
    name = "ui/llamacpp/full"
    _check_after_the_command(app, "tool_to_request_ms", name, big_outputs, "little")


@pytest.mark.parametrize(
    "name",
    [case("large_result_requests", f"ui/llamacpp/full/{n}") for n in BIG_OUTPUTS],
)
def test_a_large_result_adds_no_model_requests(big_outputs, name):
    def requests(size: str) -> int:
        return len(big_outputs[size][0][0].chats)

    added = requests(name.rsplit("/", 1)[1]) - requests("little")
    gate("large_result_requests").check(name, added)


@pytest.mark.parametrize(
    "name",
    [case("large_result_tokens", f"ui/llamacpp/full/{n}") for n in BIG_OUTPUTS],
)
def test_a_large_result_is_not_all_sent_to_the_model(big_outputs, name):
    message, _ = big_outputs[name.rsplit("/", 1)[1]][0]
    first = message.turns[0]["received"]
    read = sum(r["reread_tokens"] for r in message.chats if r["received"] > first)
    gate("large_result_tokens").check(name, read)


@pytest.mark.parametrize(
    "name", [case("large_result_ms", f"ui/llamacpp/full/{n}") for n in BIG_OUTPUTS]
)
def test_a_large_result_is_handled_quickly(app, big_outputs, name):
    output = name.rsplit("/", 1)[1]
    _check_after_the_command(app, "large_result_ms", name, big_outputs, output)


# ── GAIA's own time around every turn so far ──


@pytest.fixture(scope="module")
def turns(app, big_outputs) -> List[Message]:
    """Every whole turn of the run but the chat's first, which starts the agent."""
    found = [app.chat[n] for n in FOLLOW_UPS]
    return found + [m for turns in big_outputs.values() for m, _ in turns]


def _until_the_model_is_asked(m: Message) -> float:
    return m.chats[0]["received"] - m.sent


def _first_word_in_gaia(m: Message) -> float:
    return m.at("chunk") - m.replied(m.turns[-1])["first_token"]


def _last_word_in_gaia(m: Message) -> float:
    return m.at("done") - m.replied(m.turns[-1])["last_token"]


@pytest.mark.parametrize(
    "metric, wait",
    [
        ("send_to_request_ms", _until_the_model_is_asked),
        ("first_word_ms", _first_word_in_gaia),
        ("last_word_to_done_ms", _last_word_in_gaia),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_gaias_own_time_in_a_turn(app, turns, metric, wait):
    waits = [wait(m) for m in turns]
    again = lambda: wait(_output_turn(app, "little")[0])  # noqa: E731
    _check_time(metric, "ui/llamacpp/full", waits, again)


def test_the_app_streams_before_the_model_finishes(app):
    """A buffered short reply can still beat the first-word limit."""
    turn = _send(app, ui_session(app), "count slowly please")
    times = turn.replied(turn.turns[-1])
    assert times["first_token"] < times["last_token"]
    visible = [
        e["at"]
        for e in turn.events
        if e["type"] == "chunk" and "counting" in (e.get("content") or "")
    ]
    assert (
        visible and visible[0] < times["last_token"]
    ), "The app did not show any of the reply until the model was finished"


# ── Stop ──


@pytest.fixture
def stop_app(root):
    world = _new_world(root, "llamacpp", "full")
    try:
        world.start_backend(working_dir=world.work)
        yield world
    finally:
        world.stop()


@pytest.mark.parametrize(
    "name", [case("stop_ms", f"ui/llamacpp/full/{when}") for when in ("read", "write")]
)
def test_stop_ends_the_turn(stop_app, name):
    """Pressed while the model reads the message, and while its reply streams."""
    when = name.rsplit("/", 1)[1]

    # A cancelled slow read can still log its request 20 seconds later.
    # Keep Stop on its own backend so counts in other checks stay independent.
    def stop() -> float:
        stop_at = "step" if when == "read" else "chunk"
        message = _send(
            stop_app, ui_session(stop_app), f"{when} slowly please", stop_at
        )
        done = [e for e in message.events if e["type"] == "done"]
        assert (
            len(done) == 1 and done[0].get("cancelled") is True
        ), f"Stop during {when} did not confirm cancellation"
        return message.ended - message.at("stop_pressed")

    _check_time("stop_ms", name, [stop() for _ in range(3)], stop)


# ── the size of the prompt ──


@pytest.mark.parametrize(
    "name",
    [
        case("prompt_chars", f"{model}/{size}")
        for model in (FULL_MODEL, SMALL_MODEL)
        for size in MODES
    ],
)
def test_prompt_and_tool_list_size(root, name):
    """What every new chat reads first, at each size, on a large and a small model."""
    model, size = name.split("/")
    world = _new_world(root, "llamacpp", size)
    world.configure(default_model=model, last_model=model)
    try:
        flags = gaiacpp_flags(resolve(size, {}))
        ask_print(world, "Reply with only the word hi", "-m", model, *flags)
        turn = [r for r in world.requests() if r.get("tools")][0]
    finally:
        world.stop()
    assert turn["model"] == model
    # The environment block names this run's folders, so it is left out of the count.
    fixed = turn["system"].index("## Environment")
    gate("prompt_chars").check(name, fixed + turn["tools_chars"])
