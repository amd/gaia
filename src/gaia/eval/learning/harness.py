# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The real gaiacpp sidecar with learning on, in a throwaway home.

gaiacpp talks to a relay here, never straight to a model server. The relay sends
each request where the run wants it: a chat turn to a scripted model (or the
real one), an idle review to the real model (or a scripted answer). So judging
the reviewer on a case costs one real request, yet the request, the checks on
the reply and the stored suggestion are all the shipped program's own.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import psutil
import requests

from gaia.eval.bench.gateway import response_usage
from gaia.eval.learning.cases import SKILLS_DIR, CaseError, Change, section_text
from gaia.this_pc import proxies_for

#: How a review's user message opens (SkillLearner::userPrompt).
REVIEW_OPENING = "USER MESSAGE:\n<<<\n"
#: What the sidecar logs when a review ends (learnLoop in sidecar.cpp).
_OUTCOMES = (
    ("suggested", re.compile(r"learning: suggestion (\S+) is waiting")),
    ("refused", re.compile(r"learning: a proposed correction was not kept: (.*)")),
    ("nothing", re.compile(r"learning: read a turn; it was not a correction()")),
    ("failed", re.compile(r"learning: review failed: (.*)")),
    ("paused", re.compile(r"learning: review paused for a chat turn()")),
    ("dropped", re.compile(r"learning: a turn was not reviewed: (.*)")),
)
_READY = re.compile(r"sidecar \(api [0-9.]+\) on http://127\.0\.0\.1:([0-9]+)\r?\n")
#: A failed review is tried once more before it is given up (kMaxFailures).
_TRIES = 2
_API_PREFIX = re.compile(r"^(/api)?/v[0-9]+(?=/)")
_SCRUBBED = re.compile(r"^(GAIA|LEMONADE)_|^(all|http|https|no)_proxy$", re.IGNORECASE)

#: What a scripted reviewer answers for a message: a change to a skill, or None.
Reviewer = Callable[[str], Optional[Dict[str, str]]]


class HarnessError(RuntimeError):
    """The eval could not be run; says what failed and what to do."""


@dataclass(frozen=True)
class Upstream:
    """A real model server: its OpenAI base URL and its key, if it has one."""

    base_url: str
    api_key: Optional[str] = None


def lesson(skill: str, change: Change) -> Dict[str, str]:
    return {
        "skill": skill,
        "section": change.section,
        "replaces": change.replaces,
        "corrected_text": change.corrected_text,
    }


class Relay:
    """Stands between gaiacpp and the model servers, and keeps every chat request."""

    def __init__(self, scripted_url: str) -> None:
        self.scripted_url = scripted_url
        self.reviews_to: Optional[Upstream] = None
        self.chats_to: Optional[Upstream] = None
        self.reviewer: Reviewer = lambda _message: None
        self.requests: List[Dict[str, Any]] = []
        self.review_started = threading.Event()
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - stdlib name
                # Which model is loaded must be the real server's word: a review
                # gives up when it is not the chat's.
                relay._forward(self, b"", relay.reviews_to or relay.chats_to)

            def do_POST(self) -> None:  # noqa: N802 - stdlib name
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                relay._post(self, raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _post(self, handler: BaseHTTPRequestHandler, raw: bytes) -> None:
        if not handler.path.endswith("/chat/completions"):
            self._forward(handler, raw, self.chats_to)
            return
        body = json.loads(raw)
        last = (body.get("messages") or [{}])[-1].get("content")
        review = isinstance(last, str) and last.startswith(REVIEW_OPENING)
        upstream = self.reviews_to if review else self.chats_to
        entry = {"review": review, "body": body, "upstream": upstream is not None}
        self.requests.append(entry)
        if review:
            # This wakes the concurrent chat. Keep our own entry instead of
            # looking at the tail of the request list again after the signal.
            self.review_started.set()
        if upstream is not None or not review:
            self._forward(
                handler, raw, upstream, entry if upstream is not None else None
            )
            return
        message = last[len(REVIEW_OPENING) :].split("\n>>>\n\nSKILLS IN USE:", 1)[0]
        self._say(handler, json.dumps({"lesson": self.reviewer(message)}))

    def said(self, since: int) -> str:
        """What the model answered the last review asked after *since*."""
        replies = [
            r["reply"] for r in self.requests[since:] if r["review"] and r.get("reply")
        ]
        return _content(replies[-1]) if replies else ""

    def model_usage(self) -> Dict[str, Dict[str, float]]:
        """Count real attempts, even a review interrupted before any usage arrived."""
        totals = {}
        for review, kind in ((False, "chat"), (True, "review")):
            calls = [
                r.get("measurement")
                for r in self.requests[:]
                if r["upstream"] and r["review"] == review
            ]
            if not calls:
                continue
            ended = [m for m in calls if m is not None]
            measured = [
                u
                for _, u in ended
                if u.get("prompt_tokens", 0) > 0 and u.get("completion_tokens", -1) >= 0
            ]
            row = {
                "calls": len(calls),
                "finished": len(ended),
                "metered": len(measured),
                "request_seconds": round(sum(seconds for seconds, _ in ended), 3),
            }
            if measured:
                for key in ("prompt_tokens", "completion_tokens"):
                    row[key] = sum(u[key] for u in measured)
            totals[kind] = row
        return totals

    def _forward(
        self,
        handler: BaseHTTPRequestHandler,
        raw: bytes,
        to: Optional[Upstream],
        keep: Optional[Dict[str, Any]] = None,
    ) -> None:
        headers = {"Content-Type": handler.headers.get("Content-Type", "")}
        if to is None:
            url = self.scripted_url + handler.path
        else:
            url = to.base_url.rstrip("/") + _API_PREFIX.sub("", handler.path)
            if to.api_key:
                headers["Authorization"] = f"Bearer {to.api_key}"
        started = False
        received = bytearray()
        counts = {}
        begin = time.monotonic()
        try:
            with requests.request(
                handler.command,
                url,
                data=raw or None,
                headers=headers,
                stream=True,
                timeout=(10, 600),
                proxies=proxies_for(url),
            ) as reply:
                started = True
                handler.send_response(reply.status_code)
                handler.send_header(
                    "Content-Type", reply.headers.get("Content-Type", "")
                )
                handler.send_header("Connection", "close")
                handler.end_headers()
                for chunk in reply.iter_content(chunk_size=None):
                    if keep is not None:
                        received.extend(chunk)
                        if keep["review"]:
                            keep["reply"] = received
                    handler.wfile.write(chunk)
                    handler.wfile.flush()
                if keep is not None and 200 <= reply.status_code < 300:
                    counts = response_usage(
                        bytes(received).lstrip(), require_finished=True
                    )
        except requests.RequestException as e:
            # Once the reply has begun, a second status line would corrupt it: hang up instead.
            if not started:
                handler.send_error(502, f"relay: {type(e).__name__}")
        except (BrokenPipeError, ConnectionError):
            pass  # gaiacpp hung up on a review a chat turn interrupted
        finally:
            if keep is not None:
                keep["measurement"] = (time.monotonic() - begin, counts)
            handler.close_connection = True

    @staticmethod
    def _say(handler: BaseHTTPRequestHandler, text: str) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        for choice in (
            {"index": 0, "delta": {"content": text}, "finish_reason": None},
            {"index": 0, "delta": {}, "finish_reason": "stop"},
        ):
            chunk = {"object": "chat.completion.chunk", "choices": [choice]}
            handler.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.close_connection = True


def _content(reply: bytes) -> str:
    """The answer's text in a model server's reply, streamed or whole."""
    text = reply.decode("utf-8", errors="replace")
    # A stream may open with a keep-alive comment (": ping") before its first event.
    if not any(line.startswith("data:") for line in text.splitlines()):
        try:
            return json.loads(text)["choices"][0]["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError):
            return text
    parts = []
    for line in text.splitlines():
        data = line[5:].strip() if line.startswith("data:") else ""
        if not data or data == "[DONE]":
            continue
        try:
            choices = json.loads(data).get("choices") or [{}]
        except ValueError:
            continue
        parts.append((choices[0].get("delta") or {}).get("content") or "")
    return "".join(parts)


@dataclass
class Turn:
    answer: str
    events: List[Dict[str, Any]]
    seconds: float
    cards: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def review_queued(self) -> Optional[bool]:
        """Older sidecars report skill loads but do not say which turns enter the queue."""
        last = self.events[-1] if self.events else {}
        if "learning_review_queued" not in last:
            return None
        value = last["learning_review_queued"]
        if not isinstance(value, bool):
            raise HarnessError("learning_review_queued must be a boolean")
        return value

    @property
    def error(self) -> str:
        last = self.events[-1] if self.events else {}
        if last.get("type") == "final":
            if last.get("time_limit_reached"):
                return "the turn hit its time limit"
            if last.get("failed"):
                return str(last.get("failure") or "the chat failed")[:300]
            return ""
        return f"the turn ended with {json.dumps(last)[:300]}"


@dataclass(frozen=True)
class Review:
    outcome: str  # suggested | refused | nothing | failed | dropped
    detail: str
    paused: int = 0


class LearningWorld:
    """One gaiacpp sidecar, its home, its relay and a scripted model server."""

    def __init__(self, binary: Path, model: str, repo: Path) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="gaia-learning-eval-"))
        self.home = self.root / "home"
        self.model = model
        self.binary = binary
        self.token = secrets.token_hex(16)
        self.sidecar: Optional[subprocess.Popen] = None
        self.port = 0
        self._log = self.root / "sidecar.log"
        self._script = self.root / "script.json"
        self._read = 0
        self._fake: Optional[subprocess.Popen] = None
        self.relay: Optional[Relay] = None
        #: Chats given a skill: only their turns are reviewed.
        self.skilled: set = set()
        shutil.copytree(SKILLS_DIR, self.home / "skills")
        self._installed = {p.name for p in SKILLS_DIR.iterdir() if p.is_dir()}
        try:
            self._start_fake(repo)
            self.start()
        except BaseException:
            self.close()
            raise

    # ---- processes ----

    def _start_fake(self, repo: Path) -> None:
        server = repo / "installer" / "headless" / "fake_model_server.py"
        if not server.is_file():
            raise HarnessError(
                f"{server} is missing: the learning eval needs a GAIA repo checkout. "
                "Run it from one, or set GAIA_REPO_ROOT."
            )
        port_file = self.root / "fake.port"
        argv = [sys.executable, str(server), "--port-file", str(port_file)]
        argv += ["--script", str(self._script), "--model", self.model]
        with (self.root / "fake.log").open("ab") as log:
            self._fake = subprocess.Popen(argv, stdout=log, stderr=log)
        self._until(
            lambda: port_file.is_file() and bool(port_file.read_text("utf-8")),
            "the scripted model server",
            self._fake,
            self.root / "fake.log",
        )
        self.relay = Relay(f"http://127.0.0.1:{port_file.read_text('utf-8')}")

    def start(self) -> None:
        """Start the sidecar, as the daemon does, with learning on."""
        assert self.relay is not None
        env = {k: v for k, v in os.environ.items() if not _SCRUBBED.match(k)}
        env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            GAIA_HOME=str(self.home),
            GAIACPP_CONFIG=str(self.root / "no-config.json"),
            GAIA_GAIA_SIDECAR_TOKEN=self.token,
            GAIA_MODEL_ID=self.model,
            LEMONADE_BASE_URL=f"{self.relay.url}/api/v1",
            GAIA_LEARNING="1",
            GAIA_LEARNING_IDLE_SECONDS="1",
            # Compact models are kept from learning until this eval says otherwise.
            GAIA_FEATURE_TIER="full",
        )
        work = self.home.parent / "work"
        work.mkdir(exist_ok=True)
        start = self._log.stat().st_size if self._log.is_file() else 0
        with self._log.open("ab") as log:
            self.sidecar = subprocess.Popen(
                [str(self.binary), "--host", "127.0.0.1", "--port", "0"],
                env=env,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        self._until(
            lambda: _READY.search(self._logged(start)) is not None,
            "the gaiacpp sidecar",
            self.sidecar,
            self._log,
        )
        match = _READY.search(self._logged(start))
        assert match is not None
        self.port = int(match.group(1))
        self._read = self._log.stat().st_size

    def fresh_home(self) -> None:
        """Give the next journey its own skills, conversations, facts and work folder."""
        _stop(self.sidecar)
        self.home = self.root / uuid.uuid4().hex[:8] / "home"
        shutil.copytree(SKILLS_DIR, self.home / "skills")
        self.skilled.clear()
        self.start()

    def restart(self) -> None:
        """What is on disk is all that survives, as after the app is closed."""
        _stop(self.sidecar)
        self.start()

    def close(self, keep: bool = False) -> None:
        _stop(self.sidecar)
        if self.relay is not None:
            self.relay.close()
        _stop(self._fake)
        if not keep:
            shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def _until(ready: Callable, what: str, proc: subprocess.Popen, log: Path) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if ready():
                return
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        tail = log.read_text("utf-8", errors="replace")[-2000:]
        raise HarnessError(f"{what} did not start:\n{tail}")

    def _logged_bytes(self, start: int) -> bytes:
        with self._log.open("rb") as f:
            f.seek(start)
            return f.read()

    def _logged(self, start: int) -> str:
        return self._logged_bytes(start).decode("utf-8", errors="replace")

    # ---- what the scripted model says ----

    def script(
        self, when: str, calls: Sequence[Dict[str, Any]], then: str = "Done."
    ) -> None:
        rule: Dict[str, Any] = {"when": when, "then": then}
        if calls:
            rule["tool_calls"] = list(calls)
        self.script_rules([rule])

    def script_rules(self, rules: Sequence[Dict[str, Any]]) -> None:
        """The scripted server takes the first rule that matches the user's text."""
        self._script.write_text(json.dumps(rules), encoding="utf-8")

    @staticmethod
    def loads(skills: Sequence[str]) -> List[Dict[str, Any]]:
        return [{"name": "load_skill", "arguments": {"name": s}} for s in skills]

    # ---- chat ----

    def ask(
        self,
        chat: str,
        text: str,
        decide: Optional[Callable[[Dict[str, Any]], bool]] = None,
        timeout: float = 600,
    ) -> Turn:
        """One turn. *decide* answers each approval card; without it a card is refused."""
        run = f"run-{uuid.uuid4().hex[:12]}"
        headers = {"Authorization": f"Bearer {self.token}"}
        base = f"http://127.0.0.1:{self.port}/v1/gaia/query"
        body = {"query": text, "run_id": run, "session_id": chat, "context": []}
        started = time.monotonic()
        events: List[Dict[str, Any]] = []
        cards: List[Dict[str, Any]] = []
        with requests.post(
            base,
            json=body,
            headers=headers,
            stream=True,
            timeout=(10, timeout),
            proxies=proxies_for(base),
        ) as reply:
            if reply.status_code != 200:
                raise HarnessError(
                    f"gaiacpp refused a turn ({reply.status_code}): {reply.text[:300]}"
                )
            reply.encoding = "utf-8"
            for line in reply.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                events.append(event)
                if self._names_a_skill(event):
                    self.skilled.add(chat)
                if event.get("type") != "needs_confirmation":
                    continue
                cards.append(event)
                yes = decide is not None and decide(event)
                requests.post(
                    f"{base}/{run}/tool_decision",
                    headers=headers,
                    json={
                        "decision": "allow" if yes else "deny",
                        "confirm_id": event.get("confirm_id", ""),
                    },
                    timeout=30,
                    proxies=proxies_for(base),
                ).raise_for_status()
        last = events[-1] if events else {}
        return Turn(
            answer=str(last.get("answer", "")),
            events=events,
            seconds=time.monotonic() - started,
            cards=cards,
        )

    def _names_a_skill(self, event: Dict[str, Any]) -> bool:
        """Whether *event* loads a skill that exists: only those get a review."""
        if event.get("type") != "tool_call" or event.get("tool") != "load_skill":
            return False
        name = (event.get("args") or {}).get("name")
        return isinstance(name, str) and name in self._installed

    # ---- reviews ----

    def next_review(self) -> Review:
        """Wait for the next review to end, through any pause and one retry."""
        assert self.relay is not None
        # A scripted review takes a second or two; a real model may take minutes.
        timeout = 30 if self.relay.reviews_to is None else 600
        deadline = time.monotonic() + timeout
        paused = failures = 0
        while time.monotonic() < deadline:
            raw, newline, _ = self._logged_bytes(self._read).partition(b"\n")
            if not newline:
                if self.sidecar is not None and self.sidecar.poll() is not None:
                    raise HarnessError(
                        f"gaiacpp exited with {self.sidecar.returncode}:\n"
                        + self._logged(0)[-2000:]
                    )
                time.sleep(0.05)
                continue
            self._read += len(raw) + 1
            line = raw.decode("utf-8", errors="replace")
            for outcome, pattern in _OUTCOMES:
                match = pattern.search(line)
                if not match:
                    continue
                if outcome == "paused":
                    paused += 1
                elif outcome == "failed" and failures + 1 < _TRIES:
                    failures += 1
                else:
                    return Review(outcome, match.group(1).strip(), paused)
        raise HarnessError(
            f"no review ended within {timeout} s. Is learning on? The sidecar's "
            "last lines:\n" + self._logged(0)[-2000:]
        )

    # ---- what was learned ----

    def facts(self) -> tuple:
        """Only compare stored facts. Reading them may change their usage counters."""
        path = self.home / "memory.db"
        if not path.is_file():
            return ()
        db = sqlite3.connect(path, timeout=10)
        try:
            return tuple(db.execute("SELECT id, content FROM knowledge ORDER BY id"))
        finally:
            db.close()

    def rows(self, status: str) -> List[Dict[str, Any]]:
        path = self.home / "memory.db"
        if not path.is_file():
            return []
        db = sqlite3.connect(path, timeout=10)
        try:
            found = db.execute(
                "SELECT id, base_name, anchor_section, payload FROM skill_deltas "
                "WHERE status = ? AND superseded_by IS NULL ORDER BY created_at",
                (status,),
            ).fetchall()
        finally:
            db.close()
        out = []
        for row_id, skill, section, payload in found:
            try:
                words = json.loads(payload)
            except (TypeError, ValueError) as e:
                raise HarnessError(f"unreadable change to {skill}/{section}") from e
            if not isinstance(words, dict):
                raise HarnessError(f"invalid change to {skill}/{section}")
            if "body" in words:
                # Each journey starts fresh. Check the card against the written
                # section, never against an old value supplied by the model.
                if (
                    skill not in self._installed
                    or not isinstance(words["body"], str)
                    or not words["body"].strip()
                ):
                    raise HarnessError(f"invalid whole section for {skill}/{section}")
                try:
                    original = section_text(skill, section, heading=True)
                except CaseError as e:
                    raise HarnessError(
                        f"unknown whole section for {skill}/{section}"
                    ) from e
                change = Change(section, original, words["body"], whole_section=True)
            elif all(
                isinstance(words.get(k), str) and words[k] for k in ("old", "new")
            ):
                change = Change(section, words["old"], words["new"])
            else:
                raise HarnessError(f"incomplete change to {skill}/{section}")
            out.append({"id": row_id, "skill": skill, "change": change})
        return out

    def forget_lessons(self) -> None:
        """Leave the next case a skill as written."""
        path = self.home / "memory.db"
        if not path.is_file():
            return
        db = sqlite3.connect(path, timeout=10)
        try:
            with db:
                db.execute("DELETE FROM skill_deltas")
        finally:
            db.close()


def _stop(proc: Optional[subprocess.Popen]) -> None:
    """Kill *proc* and its children: a venv's python.exe on Windows is a launcher."""
    if proc is None or proc.poll() is not None:
        return
    try:
        children = psutil.Process(proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    for victim in [*children, proc]:
        try:
            victim.kill()
        except psutil.NoSuchProcess:
            pass
    proc.wait(timeout=15)
