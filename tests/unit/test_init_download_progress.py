"""`gaia init` shows a model pull as it happens, and says why it failed."""

from unittest.mock import MagicMock, patch

import pytest

from gaia.installer.init_command import _DownloadProgress
from gaia.llm.lemonade_client import (
    LemonadeClient,
    LemonadeClientError,
    ModelDownloadCancelledError,
)


@pytest.fixture
def client():
    c = LemonadeClient(base_url="http://127.0.0.1:1/api/v1", verbose=False)
    c.list_models = MagicMock(return_value={"data": []})
    c.pull_model = MagicMock()
    return c


def test_streams_events_to_the_caller_instead_of_blocking(client):
    events = [
        {"event": "progress", "percent": 40, "bytes_downloaded": 4, "bytes_total": 10},
        {"event": "complete", "percent": 100},
    ]
    client.pull_model_stream = MagicMock(return_value=iter(events))
    seen = []
    assert client.ensure_model_downloaded(
        "Gemma-4-E4B-it-GGUF", on_progress=seen.append
    )
    assert seen == events
    client.pull_model.assert_not_called()


def test_a_failed_stream_is_reported_once_with_its_reason(client):
    def stream(*_a, **_k):
        yield {"event": "progress", "percent": 0}
        raise LemonadeClientError("Read timed out")

    client.pull_model_stream = stream
    seen = []
    with pytest.raises(
        LemonadeClientError, match="Failed to download model 'm': Read timed out"
    ):
        client.ensure_model_downloaded("m", on_progress=seen.append)
    assert seen[-1] == {"event": "error", "error": "Read timed out"}


def test_a_server_error_event_is_not_reported_twice(client):
    def stream(*_a, **_k):
        yield {"event": "error", "error": "Failed to open file for writing"}
        raise LemonadeClientError("Failed to open file for writing")

    client.pull_model_stream = stream
    seen = []
    with pytest.raises(
        LemonadeClientError,
        match="Failed to download model 'm': Failed to open file for writing",
    ):
        client.ensure_model_downloaded("m", on_progress=seen.append)
    assert [e["event"] for e in seen] == ["error"]


def test_already_downloaded_streams_nothing(client):
    client.list_models.return_value = {"data": [{"id": "m", "downloaded": True}]}
    client.pull_model_stream = MagicMock()
    seen = []
    assert client.ensure_model_downloaded("m", on_progress=seen.append)
    assert seen == []
    client.pull_model_stream.assert_not_called()


@pytest.mark.parametrize(
    "kwargs, forbidden, required",
    [
        ({}, {"recipe", "checkpoint", "embedding"}, set()),
        (
            {
                "checkpoint": "ggml-org/embeddinggemma-300M-GGUF:Q8_0",
                "recipe": "llamacpp",
                "embedding": True,
            },
            set(),
            {"recipe", "checkpoint", "embedding"},
        ),
    ],
)
def test_the_streamed_pull_request_is_valid(client, kwargs, forbidden, required):
    """A built-in pulls by name only (#1655); a user. model registers itself."""
    response = MagicMock(status_code=200)
    response.iter_lines.return_value = [b"event: complete", b'data: {"percent": 100}']
    with patch("gaia.llm.lemonade_client.requests.post", return_value=response) as post:
        assert client.ensure_model_downloaded("m", on_progress=lambda e: None, **kwargs)
    body = post.call_args.kwargs["json"]
    assert body["stream"] is True
    assert not forbidden & body.keys()
    assert required <= body.keys()


def test_progress_redraws_are_throttled_and_skip_empty_files():
    console = MagicMock()
    now = [100.0]
    progress = _DownloadProgress(console, "m", clock=lambda: now[0])
    for n in range(500):
        progress({"event": "progress", "percent": 0, "bytes_total": 0})
        progress({"event": "progress", "bytes_downloaded": n, "bytes_total": 999})
    assert console.print_download_progress.call_count == 1

    now[0] += 60
    progress({"event": "progress", "bytes_downloaded": 500, "bytes_total": 999})
    assert console.print_download_progress.call_count == 2


def test_progress_draws_a_bar_and_prints_the_error_reason():
    console = MagicMock()
    progress = _DownloadProgress(console, "user.embeddinggemma-300m-GGUF")
    progress(
        {"event": "progress", "percent": 12, "bytes_downloaded": 1, "bytes_total": 9}
    )
    console.print_download_progress.assert_called_once()
    progress({"event": "error", "error": "disk full"})
    console.print_download_error.assert_called_once_with(
        "disk full", "user.embeddinggemma-300m-GGUF"
    )
    assert progress.reported_error and progress.events == 2


def test_a_pull_outlasts_the_servers_silent_hash_check(client):
    """Lemonade sends nothing while it hashes a finished file; hanging up then
    cancels the rest of the pull (seen on the 22 GB Qwen3.6 at the 2-minute
    limit this replaced)."""
    response = MagicMock(status_code=200)
    response.iter_lines.return_value = [b"event: complete", b'data: {"percent": 100}']
    with patch("gaia.llm.lemonade_client.requests.post", return_value=response) as post:
        list(client.pull_model_stream("Qwen4-35B-A3B-GGUF"))
    _connect, idle = post.call_args.kwargs["timeout"]
    assert idle >= 15 * 60


def test_polling_timeout_raises_with_the_model_name(client):
    client.list_models.return_value = {"data": []}
    with patch("gaia.llm.lemonade_client.time.sleep"):
        with pytest.raises(
            LemonadeClientError,
            match="Download of 'm' did not finish within 1 seconds",
        ):
            client._wait_for_model_download("m", timeout=1, show_progress=False)


def test_a_stream_that_ends_without_complete_raises(client):
    client.pull_model_stream = MagicMock(
        return_value=iter([{"event": "progress", "percent": 99}])
    )
    with pytest.raises(
        LemonadeClientError, match="Download did not complete for model 'm'"
    ):
        client.ensure_model_downloaded("m", on_progress=lambda _e: None)


def test_an_unexpected_error_raises_with_its_cause(client):
    client.list_models.side_effect = KeyError("data")
    with pytest.raises(LemonadeClientError, match="Failed to ensure model 'm'") as info:
        client.ensure_model_downloaded("m", show_progress=False)
    assert isinstance(info.value.__cause__, KeyError)


def test_a_failed_non_streamed_pull_raises_instead_of_returning_false(client):
    client.pull_model.side_effect = ConnectionError("Connection refused")
    with pytest.raises(LemonadeClientError, match="Connection refused"):
        client.ensure_model_downloaded("m", show_progress=False)


def test_a_status_check_blip_keeps_polling_until_downloaded(client):
    client.list_models.side_effect = [
        ConnectionError("blip"),
        {"data": [{"id": "m", "downloaded": True}]},
    ]
    with patch("gaia.llm.lemonade_client.time.sleep"):
        assert client._wait_for_model_download("m", timeout=120, show_progress=False)


def test_a_cancelled_stream_is_not_converted_to_a_failed_download(client):
    def stream(*_args, **_kwargs):
        yield {"event": "progress", "percent": 10}
        raise ModelDownloadCancelledError("Download stopped at your request.")

    client.pull_model_stream = stream
    seen = []
    with pytest.raises(ModelDownloadCancelledError):
        client.ensure_model_downloaded("m", on_progress=seen.append)
    assert seen == [{"event": "progress", "percent": 10}]


def test_a_progress_redraw_keeps_its_carriage_return_under_rich():
    """Setup splits gaia init's output on \r; without it the redraws pile up."""
    import io

    from rich.console import Console

    from gaia.installer.init_command import InitCommand

    out = io.StringIO()
    cmd = InitCommand(profile="gaia", yes=True)
    cmd.console = Console(file=out, width=1000, force_terminal=False)
    cmd._download_progress(1, 4)
    cmd._download_progress(4, 4)

    assert out.getvalue().count("\r") == 2
    assert out.getvalue().endswith("100% (0.0 MB/0.0 MB)")


def test_the_header_box_fits_its_text_at_setups_width():
    import io

    from rich.console import Console

    from gaia.installer.init_command import InitCommand

    out = io.StringIO()
    cmd = InitCommand(profile="gaia", yes=True)
    cmd.console = Console(file=out, width=1000, force_terminal=False)
    cmd._print_header()

    assert max(len(line) for line in out.getvalue().splitlines()) < 40


# ── the network drops mid-download (#11198) ─────────────────────────────────


class _Clock:
    now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def stalling():
    """A bar with recorded output and a clock the test moves."""
    clock, said, console = _Clock(), [], MagicMock()
    bar = _DownloadProgress(
        console, "m", warn=said.append, success=said.append, clock=clock
    )

    def at(seconds, done=None, total=1000, file="model.gguf"):
        clock.now = seconds
        if done is not None:
            bar(
                {
                    "event": "progress",
                    "file": file,
                    "percent": done // 10,
                    "bytes_downloaded": done,
                    "bytes_total": total,
                }
            )
        bar.check_stall()
        return list(said)

    return bar, console, at


def test_a_silent_download_says_so_once_and_drops_the_old_speed(stalling):
    _bar, console, at = stalling
    at(0, 100_000_000, 1_000_000_000)
    at(1, 200_000_000, 1_000_000_000)
    assert console.print_download_progress.call_args.kwargs["speed_mbps"] > 0
    assert at(15) == []
    said = at(17)
    assert len(said) == 1
    assert "connection seems to have dropped" in said[0]
    assert "keeps trying" in said[0] and "resumes" in said[0]
    assert "Ctrl+C is safe" in said[0]
    assert console.print_download_progress.call_args.kwargs["speed_mbps"] == 0
    assert at(300) == said


def test_lemonades_empty_retry_events_do_not_count_as_data(stalling):
    """While the network is down Lemonade repeats the last byte count, total 0."""
    _bar, _console, at = stalling
    at(0, 200)
    at(4, 200, 0)
    at(12, 200, 0)
    said = at(16)
    assert len(said) == 1
    assert at(28, 200, 0) == said


def test_a_stalled_download_says_when_it_moves_again(stalling):
    _bar, console, at = stalling
    at(0, 200)
    at(16)
    said = at(70, 201)
    assert len(said) == 2 and "resumed" in said[1]
    # The outage is not averaged into the new speed.
    assert console.print_download_progress.call_args.kwargs["speed_mbps"] == 0
    assert at(71, 300) == said
    # A flaky link repeats this, so only the first one explains.
    assert at(90)[2:] == ["No data for 15 seconds. Still trying…"]


def test_a_resume_does_not_flash_a_full_bar(stalling):
    """Lemonade opens a resume with the partial file's size as the total."""
    _bar, console, at = stalling
    at(0, 200)
    at(16)
    drawn = console.print_download_progress.call_count
    at(40, 201, 201)
    assert console.print_download_progress.call_count == drawn
    at(41, 210)
    assert console.print_download_progress.call_args.kwargs["bytes_total"] == 1000


def test_checking_a_finished_file_is_not_a_dropped_connection(stalling):
    """Lemonade is silent for minutes while it hashes a finished file."""
    _bar, _console, at = stalling
    at(0, 0)
    at(1, 1000)
    assert at(600) == []
    # The next file is a download again.
    at(601, 0, file="mmproj.gguf")
    assert len(at(620)) == 1


def test_the_stall_line_appears_while_the_pull_sends_nothing(monkeypatch):
    """No event arrives to trigger it, so the bar must watch on its own."""
    import threading

    monkeypatch.setattr(_DownloadProgress, "STALL_NOTICE_S", 0.05)
    monkeypatch.setattr(_DownloadProgress, "STALL_CHECK_S", 0.01)
    warned = threading.Event()
    with _DownloadProgress(MagicMock(), "m", warn=lambda _m: warned.set()) as bar:
        bar({"event": "progress", "bytes_downloaded": 1, "bytes_total": 9})
        assert warned.wait(10)
    assert not bar.watching


def test_the_stall_rule_matches_the_apps():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    web = (root / "src/gaia/apps/webui/src/components/setup/format.ts").read_text(
        encoding="utf-8"
    )
    tui = (root / "tui/internal/ui/modelsetup/rate.go").read_text(encoding="utf-8")
    seconds = str(_DownloadProgress.STALL_NOTICE_S)
    assert re.search(r"STALL_NOTICE_S = (\d+)", web)[1] == seconds
    assert re.search(r"stallNotice\s+= (\d+) \* time\.Second", tui)[1] == seconds
