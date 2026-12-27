# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Documents are read and chunked in a child process, not on a server thread.

Cutting an 18 MB CSV into chunks is pure Python holding the GIL, so done on
a thread of the Agent UI server it stalled every request for minutes
(#10930). The worker does it in its own process and hands the chunks back.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gaia.rag import extraction_worker as ew
from gaia.rag.sdk import RAGSDK, IndexingStopped, RAGConfig


def _config(tmp_path: Path) -> RAGConfig:
    return RAGConfig(
        cache_dir=str(tmp_path / "cache"),
        allowed_paths=[str(tmp_path)],
        show_stats=False,
    )


def _csv(path: Path, megabytes: float) -> Path:
    with open(path, "w", encoding="utf-8") as f:
        f.write("id,station,litres,note\n")
        i = 0
        while f.tell() < megabytes * 1024 * 1024:
            f.write(f"{i},Station {i % 97},{i * 7 % 1000},reading at hour {i % 24}\n")
            i += 1
    return path


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    # Every child process inherits the environment, so none may find the real home.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("GAIA_HOME", str(home / ".gaia"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture
def worker():
    w = ew.ExtractionWorker(idle_stop_s=60)
    yield w
    w.stop()


def test_a_document_is_read_and_chunked_in_another_process(worker, tmp_path):
    doc = _csv(tmp_path / "readings.csv", 0.05)

    text, metadata, chunks = worker.run(_config(tmp_path), str(doc))

    assert worker.pid not in (None, os.getpid())
    assert "id: 0 | station: Station 0" in text
    assert chunks and all(isinstance(c, str) for c in chunks)
    assert metadata["num_pages"] is None


def test_the_child_s_error_is_raised_here_with_its_type(worker, tmp_path):
    broken = tmp_path / "report.docx"
    broken.write_bytes(b"PK\x03\x04 not a real word file" * 50)

    with pytest.raises(ValueError, match="corrupt") as exc_info:
        worker.run(_config(tmp_path), str(broken))

    # The same class, so the SDK's per-format handlers still match it.
    assert type(exc_info.value).__name__ == "WordReadError"
    assert exc_info.value.status == "corrupted"

    # The worker is still up for the next document.
    assert worker.pid is not None


def test_a_spreadsheet_error_keeps_its_kind_across_the_trip(worker, tmp_path):
    # SpreadsheetReadError takes two arguments, which a plain pickle of an
    # exception loses; the status is what the library row shows.
    legacy = tmp_path / "budget.xlsx"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600)

    with pytest.raises(ValueError, match="not in the .xlsx format") as exc_info:
        worker.run(_config(tmp_path), str(legacy))

    assert type(exc_info.value).__name__ == "SpreadsheetReadError"
    assert exc_info.value.status == "unsupported_workbook"


def test_a_request_waiting_for_a_busy_worker_can_still_be_stopped(worker, tmp_path):
    doc = _csv(tmp_path / "later.csv", 0.01)
    stop = threading.Event()
    stop.set()
    worker._lock.acquire()  # another document holds the worker
    try:
        started = time.monotonic()
        with pytest.raises(IndexingStopped):
            worker.run(_config(tmp_path), str(doc), stop=stop)
        assert time.monotonic() - started < 5
    finally:
        worker._lock.release()


def test_a_stop_kills_the_child_and_the_next_document_gets_a_fresh_one(
    worker, tmp_path, monkeypatch
):
    doc = _csv(tmp_path / "big.csv", 2)
    stop = threading.Event()
    real_start = worker._start
    children = []

    def start_then_stop_once_sent():
        # A timer raced the child: a fast runner chunked the file first.
        real_start()
        children.append(worker._proc)
        conn = worker._conn
        real_send = conn.send

        def send(obj):
            real_send(obj)
            stop.set()

        conn.send = send

    monkeypatch.setattr(worker, "_start", start_then_stop_once_sent)

    with pytest.raises(IndexingStopped):
        worker.run(_config(tmp_path), str(doc), stop=stop)
    assert worker.pid is None
    assert not children[0].is_alive()

    small = _csv(tmp_path / "small.csv", 0.01)
    text, _, chunks = worker.run(_config(tmp_path), str(small))
    assert chunks and text
    assert worker.pid is not None
    assert len(children) == 2 and children[1].pid != children[0].pid


def test_an_idle_worker_stops_itself(tmp_path):
    w = ew.ExtractionWorker(idle_stop_s=0.3)
    try:
        w.run(_config(tmp_path), str(_csv(tmp_path / "small.csv", 0.01)))
        assert w.pid is not None
        deadline = time.monotonic() + 10
        while w.pid is not None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert w.pid is None
    finally:
        w.stop()


def test_only_text_formats_of_some_size_offload(tmp_path):
    small = _csv(tmp_path / "small.csv", 0.01)
    big = _csv(tmp_path / "big.csv", 1.1)
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4" + b"0" * (2 * 1024 * 1024))

    assert ew.offloads(str(big))
    assert not ew.offloads(str(small))
    assert ew.offloads(str(small), min_bytes=0)
    # Images and PDFs need the vision model and its slot: they stay in-process.
    assert not ew.offloads(str(pdf))
    assert not ew.offloads(str(tmp_path / "missing.csv"))


def test_the_sdk_sends_offloadable_formats_through_its_runner(tmp_path):
    with patch("gaia.rag.sdk.AgentSDK"):
        rag = RAGSDK(_config(tmp_path))
    doc = _csv(tmp_path / "readings.csv", 0.01)
    seen = []

    def runner(config, file_path, beat):
        seen.append((config, file_path, beat))
        return "text", {"num_pages": None}, ["text"]

    rag.extraction_runner = runner
    assert rag._extract_and_chunk(str(doc), ".csv") == (
        "text",
        {"num_pages": None},
        ["text"],
    )
    assert seen[0][0] is rag.config and seen[0][1] == str(doc)

    # A PDF reads images with the vision model, so it is read here.
    with patch.object(
        rag, "_extract_text_from_file", return_value=("a page", {})
    ) as here:
        text, _, chunks = rag._extract_and_chunk(str(tmp_path / "x.pdf"), ".pdf")
    assert here.called and text == "a page" and chunks == ["a page"]
    assert len(seen) == 1


def test_blank_text_gives_no_chunks_here(tmp_path):
    with patch("gaia.rag.sdk.AgentSDK"):
        rag = RAGSDK(_config(tmp_path))
    blank = tmp_path / "blank.txt"
    blank.write_text("   \n\n", encoding="utf-8")

    text, _, chunks = rag._extract_and_chunk_here(str(blank), ".txt")

    assert not text.strip() and chunks == []


# ── The child's loop, run here so its paths are covered ─────────────────────


class _ChildEnd:
    """The child's end of the pipe: hands out *requests*, records what it sends."""

    def __init__(self, *requests):
        self._requests = list(requests)
        self.sent = []

    def recv(self):
        if not self._requests:
            raise EOFError
        return self._requests.pop(0)

    def send(self, message):
        self.sent.append(message)


def test_the_child_answers_each_request_until_the_pipe_closes(tmp_path):
    doc = _csv(tmp_path / "readings.csv", 0.01)
    conn = _ChildEnd((_config(tmp_path), str(doc)))

    with patch("gaia.rag.sdk.AgentSDK"):
        ew._worker_main(conn)

    assert [m[0] for m in conn.sent] == ["result"]
    text, _, chunks = conn.sent[0][1]
    assert "id: 0 | station: Station 0" in text and chunks


def test_the_child_sends_heartbeats_and_clears_them_after(tmp_path, monkeypatch):
    from gaia.rag import sdk as rag_sdk

    def chunk_with_a_beat(self, file_path, file_type):
        rag_sdk._beat()
        return "text", {}, ["text"]

    monkeypatch.setattr(RAGSDK, "_extract_and_chunk_here", chunk_with_a_beat)
    conn = _ChildEnd((_config(tmp_path), str(tmp_path / "a.txt")), None)

    with patch("gaia.rag.sdk.AgentSDK"):
        ew._worker_main(conn)

    assert conn.sent == [("beat",), ("result", ("text", {}, ["text"]))]
    assert getattr(rag_sdk._HEARTBEAT, "fn", None) is None


def test_the_child_sends_its_error_with_its_own_type(tmp_path):
    broken = tmp_path / "report.docx"
    broken.write_bytes(b"PK\x03\x04 not a real word file" * 50)
    conn = _ChildEnd((_config(tmp_path), str(broken)))

    with patch("gaia.rag.sdk.AgentSDK"):
        ew._worker_main(conn)

    kind, error, trace = conn.sent[0]
    assert kind == "error" and type(error).__name__ == "WordReadError"
    assert "Traceback" in trace


class _NeedsTwoArgs(Exception):
    def __init__(self, message, extra):
        super().__init__(message)
        self.extra = extra


def test_an_error_that_cannot_be_pickled_arrives_as_a_runtime_error(
    tmp_path, monkeypatch
):
    def fail(self, file_path, file_type):
        raise _NeedsTwoArgs("the sheet is locked", "extra")

    monkeypatch.setattr(RAGSDK, "_extract_and_chunk_here", fail)
    conn = _ChildEnd((_config(tmp_path), str(tmp_path / "a.txt")))

    with patch("gaia.rag.sdk.AgentSDK"):
        ew._worker_main(conn)

    kind, error, _ = conn.sent[0]
    assert kind == "error" and type(error) is RuntimeError
    assert "_NeedsTwoArgs: the sheet is locked" in str(error)
    assert "did not survive" in str(error)


# ── The parent's side when the child misbehaves ─────────────────────────────


class _FakeProc:
    def __init__(self, alive=True, exitcode=None):
        self.alive = alive
        self.exitcode = exitcode
        self.pid = 4242
        self.killed = False

    def is_alive(self):
        return self.alive

    def kill(self):
        self.killed = True
        self.alive = False

    def join(self, timeout=None):
        pass


class _FakeConn:
    """The parent's end of the pipe; each step raises or answers as told."""

    def __init__(self, send_error=None, poll=(), messages=()):
        self._send_error = send_error
        self._poll = list(poll)
        self._messages = list(messages)
        self.closed = False

    def send(self, obj):
        if self._send_error is not None:
            raise self._send_error

    def poll(self, timeout):
        step = self._poll.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step

    def recv(self):
        step = self._messages.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step

    def close(self):
        self.closed = True


@pytest.fixture
def faked():
    """A worker wired to a fake child, so no process starts."""
    w = ew.ExtractionWorker(idle_stop_s=60)

    def wire(proc, conn):
        w._proc, w._conn = proc, conn
        return proc

    yield w, wire
    w.stop()


def _run(worker, tmp_path, **kwargs):
    return worker.run(_config(tmp_path), str(tmp_path / "a.csv"), **kwargs)


def test_a_child_that_will_not_take_the_request_is_replaced(faked, tmp_path):
    worker, wire = faked
    proc = wire(_FakeProc(), _FakeConn(send_error=BrokenPipeError("pipe closed")))

    with pytest.raises(ew.ExtractionWorkerError, match="would not take"):
        _run(worker, tmp_path)
    assert proc.killed and worker._proc is None


@pytest.mark.parametrize(
    "conn",
    [
        _FakeConn(poll=[EOFError("gone")]),
        _FakeConn(poll=[True], messages=[OSError("reset")]),
    ],
    ids=["poll", "recv"],
)
def test_a_pipe_that_breaks_mid_read_is_a_worker_error(faked, tmp_path, conn):
    worker, wire = faked
    proc = wire(_FakeProc(), conn)

    with pytest.raises(ew.ExtractionWorkerError, match="ended while reading"):
        _run(worker, tmp_path)
    assert proc.killed and worker._proc is None


def test_a_child_that_dies_names_its_exit_code(faked, tmp_path):
    worker, wire = faked
    proc = _FakeProc()

    def poll_then_die(timeout):
        proc.alive, proc.exitcode = False, -9
        return False

    conn = _FakeConn()
    conn.poll = poll_then_die
    wire(proc, conn)

    with pytest.raises(ew.ExtractionWorkerError, match=r"exit code -9"):
        _run(worker, tmp_path)
    assert worker._proc is None


def test_beats_reach_the_heartbeat_then_the_result_returns(faked, tmp_path):
    worker, wire = faked
    result = ("text", {}, ["text"])
    wire(
        _FakeProc(),
        _FakeConn(
            poll=[True, True, True], messages=[("beat",), ("beat",), ("result", result)]
        ),
    )
    beats = []

    assert _run(worker, tmp_path, heartbeat=lambda: beats.append(1)) == result
    assert beats == [1, 1]
    # The child stays for the next document, on an idle timer.
    assert worker._proc is not None and worker._idle_timer is not None


def test_a_beat_with_no_heartbeat_is_ignored(faked, tmp_path):
    worker, wire = faked
    result = ("text", {}, ["text"])
    wire(
        _FakeProc(),
        _FakeConn(poll=[True, True], messages=[("beat",), ("result", result)]),
    )

    assert _run(worker, tmp_path) == result


def test_a_heartbeat_that_raises_kills_the_child_on_that_file(faked, tmp_path):
    worker, wire = faked
    proc = wire(_FakeProc(), _FakeConn(poll=[True], messages=[("beat",)]))

    def heartbeat():
        raise IndexingStopped("a.csv")

    with pytest.raises(IndexingStopped):
        _run(worker, tmp_path, heartbeat=heartbeat)
    # Its answer must not reach the next document.
    assert proc.killed and worker._proc is None


def test_the_process_wide_worker_is_made_once(monkeypatch):
    monkeypatch.setattr(ew, "_DEFAULT", None)

    first = ew.default_worker()
    try:
        assert ew.default_worker() is first
        assert isinstance(first, ew.ExtractionWorker)
    finally:
        first.stop()
