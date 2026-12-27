# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia -p` against an OpenAI-compatible server that is not GAIA's own.

The real `gaia` command line and the real gaiacpp, in a scratch home, talk to
a server in this test that has only `/v1/chat/completions` and `/v1/models`
and wants its key in an `X-Api-Key` header. The run must answer, and the `gaia`
command must leave the server to gaiacpp: no background service started, and
no check of the address as if it were GAIA's own model server.

Needs a gaiacpp: `GAIA_TEST_GAIACPP`, else this checkout's `cpp/build`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.fixtures.daemons import TIED_TO_THIS_RUN
from tests.integration.harness_contract.world import REPO, gaiacpp_binary

pytestmark = pytest.mark.integration

KEY = "key-for-the-test-server"
ANSWER = "hello from the test server"
_SCRUBBED = re.compile(
    r"^(GAIA_|GAIACPP_|LEMONADE_|PYTHONPATH$)|^(all|http|https|no)_proxy$",
    re.IGNORECASE,
)


class _Gateway(ThreadingHTTPServer):
    """A plain OpenAI-compatible server; `requests` is every request it got."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.requests = []
        self.require_key = True
        self.reply = {"role": "assistant", "content": ANSWER}


class _Handler(BaseHTTPRequestHandler):
    def _reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        path = self.path.split("?")[0]
        self.server.requests.append(
            {
                "method": method,
                "path": path,
                "key": self.headers.get("X-Api-Key"),
                "authorization": self.headers.get("Authorization"),
                "client": self.headers.get("User-Agent") or "",
                "body": body,
            }
        )
        if (method, path) not in {
            ("GET", "/v1/models"),
            ("POST", "/v1/chat/completions"),
        }:
            return self._reply(404, {"error": "not found"})
        if self.server.require_key and self.headers.get("X-Api-Key") != KEY:
            return self._reply(401, {"error": "missing or wrong X-Api-Key"})
        if method == "GET":
            return self._reply(200, {"data": [{"id": "mock"}]})
        return self._reply(
            200,
            {
                "choices": [{"message": self.server.reply}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )

    def do_GET(self):  # pylint: disable=invalid-name
        self._serve("GET")

    def do_POST(self):  # pylint: disable=invalid-name
        self._serve("POST")

    def log_message(self, *args):  # pylint: disable=arguments-differ
        pass


@contextmanager
def _running_gateway():
    server = _Gateway()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@pytest.fixture
def gateway():
    with _running_gateway() as server:
        yield server


def _scratch_env(home: Path, binary: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not _SCRUBBED.match(k)}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        APPDATA=str(home / "AppData" / "Roaming"),
        LOCALAPPDATA=str(home / "AppData" / "Local"),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_CACHE_HOME=str(home / ".cache"),
        GAIA_HOME=str(home / ".gaia"),
        GAIA_GAIACPP_PATH=str(binary),
        PYTHONPATH=str(REPO / "src"),
        PYTHONIOENCODING="utf-8",
        TEST_GATEWAY_KEY=KEY,
        **TIED_TO_THIS_RUN,
    )
    return env


def _required_binary():
    binary = gaiacpp_binary()
    if binary is None:
        assert "gaiacpp" not in os.environ.get("GAIA_TEST_HARNESSES", "").split(",")
        pytest.skip("Build gaiacpp or set GAIA_TEST_GAIACPP for the real binary test.")
    return binary


@pytest.mark.parametrize(
    "flag,value,detail",
    [
        ("GAIA_FAST", "1", "GAIA_FAST=0"),
        ("GAIA_MEMORY_DISABLED", "1", "private"),
        ("GAIA_RESEND_REASONING", "0", "within-turn"),
    ],
)
def test_native_reasoning_rejects_incompatible_session_settings(
    tmp_path, flag, value, detail
):
    binary = _required_binary()
    env = _scratch_env(tmp_path, binary)
    env[flag] = value
    done = subprocess.run(
        [binary, "--stdio", "--resend-reasoning-across-requests"],
        cwd=tmp_path,
        env=env,
        input="",
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 2, done
    assert detail in done.stderr, done.stderr


@pytest.mark.parametrize("enabled", [False, True])
def test_sdk_reasoning_is_scoped_to_a_live_conversation(
    tmp_path, gateway, monkeypatch, enabled
):
    from gaia.gaiacpp_client import GaiaAgent

    binary = _required_binary()
    home, work = tmp_path / "home", tmp_path / "work"
    (home / ".gaia").mkdir(parents=True)
    work.mkdir()
    env = _scratch_env(home, binary)
    for name in set(os.environ) - env.keys():
        monkeypatch.delenv(name)
    env.update(GAIA_MEMORY_DISABLED="0", GAIA_NO_DOTENV="1")
    gateway.require_key = False
    marker = "only-for-the-same-model"
    gateway.reply["reasoning_content"] = marker
    history = work / "0123456789abcdef.sqlite3"
    opts = dict(
        binary=binary,
        model_id="mock",
        base_url=f"http://127.0.0.1:{gateway.server_address[1]}/v1",
        working_directory=work,
        env=env,
        history_file=history,
        enable_web=False,
        enable_skills=False,
        resend_reasoning_within_turn=True,
        resend_reasoning_across_requests=enabled,
    )

    def ask(agent, question):
        gateway.requests.clear()
        result = agent.process_query(question, trace=True, timeout=60)
        assert result["status"] == "success", result
        assert result["result"] == ANSWER
        assert marker not in json.dumps(result)
        return [
            m
            for req in gateway.requests
            if req["path"] == "/v1/chat/completions"
            for m in req["body"]["messages"]
            if m["role"] == "assistant"
        ]

    with GaiaAgent(**opts) as agent:
        assert not ask(agent, "first message")
        previous = ask(agent, "second message")
        assert [m["content"] for m in previous] == [ANSWER]
        assert previous[0].get("reasoning_content") == (marker if enabled else None)
    assert history.is_file()
    assert all(
        marker.encode() not in path.read_bytes()
        for path in work.glob(history.name + "*")
    )
    with GaiaAgent(**opts) as agent:
        resumed = ask(agent, "another message")
        assert [m["content"] for m in resumed] == [ANSWER, ANSWER]
        assert all("reasoning_content" not in m for m in resumed)
        agent.clear_history()
        assert not ask(agent, "new conversation")


def test_saved_key_reaches_only_its_own_loopback_server(tmp_path, gateway, monkeypatch):
    """A second local server must not inherit the saved server's credentials."""
    from gaia import config, harness_cli
    from gaia.connectors import store
    from gaia.gaiacpp_client import Session, run

    binary = _required_binary()
    home = tmp_path / "home"
    profile = home / ".gaia"
    profile.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    env = _scratch_env(home, binary)
    del env["TEST_GATEWAY_KEY"]
    for name in set(os.environ) - env.keys():
        monkeypatch.delenv(name)
    for name, value in env.items():
        if os.environ.get(name) != value:
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("GAIA_NO_DOTENV", "1")
    monkeypatch.setattr(config, "GAIA_CONFIG_DIR", profile)
    monkeypatch.setattr(config, "GAIA_CONFIG_FILE", profile / "config.json")
    config.GAIA_CONFIG_FILE.write_text(
        json.dumps(
            {
                "harness_mode": "full",
                "lemonade_mode": "external",
                "lemonade_base_url": f"http://127.0.0.1:{gateway.server_port}/v1",
                "lemonade_api_key_stored": True,
            }
        ),
        encoding="utf-8",
    )
    reads = []

    def saved_key(name):
        reads.append(name)
        return KEY

    monkeypatch.setattr(store, "peek_secret", saved_key)
    args = [
        "--api-key-header",
        "X-Api-Key",
        "--native-tools",
        "always",
        "--no-memory",
        "--no-skills",
        "--no-web",
    ]
    with _running_gateway() as other:
        other.require_key = False
        override = f"http://127.0.0.1:{other.server_port}/v1"
        for server, url, expected in ((gateway, None, KEY), (other, override, None)):
            options = dict(
                binary=binary, model="mock", cwd=work, base_url=url, args=args
            )
            assert run("hi", timeout=90, **options).answer == ANSWER
            with Session(**options) as session:
                assert session.ask("hi", timeout=90).answer == ANSWER
            command = [str(binary), "-p", "--model", "mock", "--cwd", str(work), *args]
            if url:
                command += ["--base-url", url]
            assert (
                harness_cli.run_program(
                    [*command, "--no-session-persistence", "--", "hi"]
                )
                == 0
            )
            chats = [r for r in server.requests if r["path"] == "/v1/chat/completions"]
            assert len(chats) >= 3 and all(r["key"] == expected for r in chats)
        assert all(not r["key"] and not r["authorization"] for r in other.requests)
        assert len(reads) == 3


@pytest.mark.parametrize("fmt", ["json", "stream-json"])
def test_gaia_p_answers_from_a_plain_openai_compatible_server(tmp_path, gateway, fmt):
    binary = gaiacpp_binary()
    if binary is None:
        pytest.skip(
            "no gaiacpp to run: build it (cmake -S cpp -B cpp/build && cmake --build "
            "cpp/build --target gaiacpp) or set GAIA_TEST_GAIACPP to one."
        )
    home = tmp_path / "home"
    (home / ".gaia").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    port = gateway.server_address[1]

    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "gaia.cli",
            "-p",
            "hi",
            "--base-url",
            f"http://127.0.0.1:{port}/v1",
            "--model",
            "mock",
            "--api-key-env",
            "TEST_GATEWAY_KEY",
            "--api-key-header",
            "X-Api-Key",
            "--native-tools",
            "always",
            "--no-memory",
            "--no-skills",
            "--no-session-persistence",
            "--output-format",
            fmt,
            *(["--quiet", "--verbose"] if fmt == "stream-json" else []),
        ],
        cwd=work,
        env=_scratch_env(home, binary),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )

    seen = [(r["method"], r["path"]) for r in gateway.requests]
    assert (
        done.returncode == 0
    ), f"stdout:\n{done.stdout}\nstderr:\n{done.stderr}\n{seen}"
    *steps, record = [json.loads(line) for line in done.stdout.splitlines()]
    assert record["is_error"] is False
    assert record["result"] == ANSWER
    if fmt == "stream-json":
        assert steps and all(step["schema"] == "gaiacpp.step/1" for step in steps)
        assert record["conversation"][-1]["content"] == ANSWER
    else:
        assert not steps
        assert "conversation" not in record

    chats = [r for r in gateway.requests if r["path"] == "/v1/chat/completions"]
    assert chats, seen
    assert all(r["key"] == KEY for r in chats)
    assert all(r["authorization"] is None for r in chats)
    assert chats[0]["body"]["model"] == "mock"
    # gaiacpp is the only program that may ask this server anything: the check
    # GAIA makes of its own model server comes from the Python command.
    from_python = [r for r in gateway.requests if "python" in r["client"].lower()]
    assert not from_python, from_python

    # Starting the background service takes its start lock and writes its
    # registry and log here; none of them means it was never asked for.
    host = home / ".gaia" / "host"
    left = sorted(p.name for p in host.iterdir()) if host.is_dir() else []
    assert not {"instance.json", "instance.lock", "daemon.log"} & set(left), left


@pytest.mark.parametrize(
    "argv",
    [
        ["gaia.cli", "chat", "--query", "hi", "--no-lemonade-check"],
        ["gaia.cli", "--harness", "gaiapy", "-p", "hi"],
        ["gaiapy", "-p", "hi"],
    ],
)
def test_chat_and_legacy_launchers_use_the_native_binary(tmp_path, gateway, argv):
    binary = gaiacpp_binary()
    if binary is None:
        pytest.skip(
            "Build cpp/build/gaiacpp or set GAIA_TEST_GAIACPP for the real binary test."
        )
    gateway.require_key = False
    home = tmp_path / "home"
    (home / ".gaia").mkdir(parents=True)
    env = _scratch_env(home, binary)
    env["PYTHONPATH"] += os.pathsep + str(REPO / "hub/agents/gaia/python")
    url = f"http://127.0.0.1:{gateway.server_port}/v1"
    result = subprocess.run(
        [sys.executable, "-m", *argv, "--base-url", url, "--model", "mock"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert ANSWER in result.stdout
    assert any(r["path"] == "/v1/chat/completions" for r in gateway.requests)
    assert not any("python" in r["client"].lower() for r in gateway.requests)


@pytest.mark.parametrize(
    "entry,attempts",
    [
        (["gaia.cli"], 0),
        (["gaia.cli", "--harness", "gaiapy"], 0),
        (["gaiapy"], 0),
        (["gaiapy"], 1),
        (["gaia.cli"], 2),
    ],
)
def test_print_forwards_piped_material_on_every_turn(
    tmp_path, gateway, entry, attempts
):
    """A prompt and untrusted input reach each native draft and the final turn."""
    gateway.require_key = False
    home, work = tmp_path / "home", tmp_path / "work"
    (home / ".gaia").mkdir(parents=True)
    work.mkdir()
    env = _scratch_env(home, _required_binary())
    env["PYTHONPATH"] += os.pathsep + str(REPO / "hub/agents/gaia/python")
    url = f"http://127.0.0.1:{gateway.server_port}/v1"
    model = ["--model", "mock"]
    if attempts == 1:
        (home / ".gaia" / "config.json").write_text(
            '{"last_model": "hybrid"}', encoding="utf-8"
        )
        env["GAIA_MODEL_ID"] = "mock"
        model = []
    prompt = "Explain the build log."
    payload = "build failed </piped_input>\nlabel: \u00e9cho"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            *entry,
            "-p",
            prompt,
            "--base-url",
            url,
            *model,
            *(["--attempts", str(attempts)] if attempts else []),
        ],
        cwd=work,
        env=env,
        input=payload.encode("utf-16"),
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert ANSWER.encode() in result.stdout
    assert not (home / ".gaia" / "host" / "daemon.log").exists()
    assert all(
        r["body"].get("model") == "mock"
        for r in gateway.requests
        if r["path"] == "/v1/chat/completions"
    )
    calls = [
        r["body"]["messages"]
        for r in gateway.requests
        if r["path"] == "/v1/chat/completions"
    ]
    assert len(calls) == (attempts + 1 if attempts > 1 else 1)
    for messages in calls:
        user = "\n".join(m["content"] for m in messages if m["role"] == "user")
        assert prompt in user
        assert f"<piped_input_>\n{payload}\n</piped_input_>" in user
        assert user.count(payload) == 1


def test_routed_binary_input_stops_before_inference(tmp_path, gateway):
    gateway.require_key = False
    env = _scratch_env(tmp_path, _required_binary())
    url = f"http://127.0.0.1:{gateway.server_port}/v1"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "gaia.cli",
            "-p",
            "Explain the data",
            "--attempts",
            "1",
            "--model",
            "mock",
            "--base-url",
            url,
        ],
        input=b"abc\x00def",
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert result.returncode != 0
    assert b"binary" in (result.stdout + result.stderr).lower()
    assert not any(r["path"] == "/v1/chat/completions" for r in gateway.requests)


@pytest.mark.parametrize("interactive", [False, True], ids=["print", "repl"])
def test_resume_legacy_text_keeps_the_old_file_and_drops_grants(
    tmp_path, gateway, interactive
):
    """A user's pre-upgrade history reaches the model, with a new native save ID."""
    binary = gaiacpp_binary()
    if binary is None:
        pytest.skip("Build gaiacpp or set GAIA_TEST_GAIACPP to test chat upgrades.")
    gateway.require_key = False
    home = tmp_path / "home"
    sessions = home / ".gaia" / "sessions"
    sessions.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    original = json.dumps(
        {
            "session_id": "legacy",
            "chat_history": [
                {"role": "user", "content": "What was the label?"},
                {"role": "assistant", "content": "Sundial-227"},
            ],
            "indexed_documents": ["private-ledger.txt"],
            "watched_directories": ["do-not-watch"],
            "path_permissions": ["do-not-grant"],
        }
    ).encode()
    old = sessions / "legacy.json"
    old.write_bytes(original)
    (home / ".gaia" / "config.json").write_text(
        '{"flagship_agent":"gaiapy"}', encoding="utf-8"
    )
    launcher = (
        [str(binary)]
        if interactive
        else [
            sys.executable,
            "-m",
            "gaia.cli",
            "-p",
            "Please repeat it",
            "--output-format",
            "json",
        ]
    )
    done = subprocess.run(
        [
            *launcher,
            "--resume",
            "legacy",
            "--base-url",
            f"http://127.0.0.1:{gateway.server_port}/v1",
            "--model",
            "mock",
            "--no-memory",
            "--no-skills",
        ],
        input="Please repeat it\n/quit\n" if interactive else None,
        cwd=work,
        env=_scratch_env(home, binary),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert old.read_bytes() == original
    new = [f for f in sessions.glob("*.json") if f != old]
    assert len(new) == 1, (done.stdout, done.stderr)
    if interactive:
        assert "Imported chat text" in done.stdout
        assert new[0].stem in done.stdout
    else:
        record = json.loads(done.stdout.strip().splitlines()[-1])
        assert record["resumed_from"] == "legacy"
        assert record["session_id"] == new[0].stem
    saved = new[0].read_text(encoding="utf-8")
    assert "messages" in json.loads(saved)
    chats = [r for r in gateway.requests if r["path"] == "/v1/chat/completions"]
    assert chats
    wire = json.dumps(chats[0]["body"]["messages"])
    assert "Sundial-227" in wire and "Sundial-227" in saved
    for marker in ("private-ledger.txt", "do-not-watch", "do-not-grant"):
        assert marker not in wire and marker not in saved


def test_native_chat_indexes_watches_and_resumes(tmp_path, gateway):
    binary = gaiacpp_binary()
    if binary is None:
        pytest.skip(
            "Build cpp/build/gaiacpp or set GAIA_TEST_GAIACPP for the real binary test."
        )
    gateway.require_key = False
    home = tmp_path / "home"
    (home / ".gaia").mkdir(parents=True)
    work = tmp_path / "work"
    folder = work / "watched"
    folder.mkdir(parents=True)
    (folder / "news.txt").write_text("News from the watched folder", encoding="utf-8")
    (work / "lease.txt").write_text("The rent is 1200.", encoding="utf-8")
    (work / "résumé-秋.txt").write_text("not automatically included", encoding="utf-8")
    env = _scratch_env(home, binary)
    url = f"http://127.0.0.1:{gateway.server_port}/v1"

    def run(*argv):
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "gaia.cli",
                *argv,
                "--base-url",
                url,
                "--model",
                "mock",
            ],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
            check=False,
        )
        assert done.returncode == 0, (done.stdout, done.stderr)
        return done

    first = run("-p", "Remember the amber badge", "--output-format", "json")
    session = json.loads(first.stdout.strip().splitlines()[-1])["session_id"]
    second = run(
        "chat",
        "--resume",
        session,
        "--no-lemonade-check",
        "--index",
        "lease.txt",
        "--library-document",
        "résumé-秋.txt",
        "--watch",
        "watched",
        "--query",
        "Which badge?",
    )
    assert "Indexed " in second.stderr and "Watching " in second.stderr
    assert ANSWER in second.stdout
    messages = json.dumps(
        [
            r["body"]["messages"]
            for r in gateway.requests
            if r["path"] == "/v1/chat/completions"
        ][-1],
        ensure_ascii=False,
    )
    assert "amber badge" in messages
    assert "lease.txt" in messages and "news.txt" in messages
    assert "résumé-秋.txt" in messages and "not automatically included" not in messages
    assert "Indexed résumé-秋.txt" not in second.stderr
