# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import base64
import io
from unittest.mock import MagicMock

import pytest

from gaia import media_service


@pytest.fixture
def decoder(tmp_path, monkeypatch):
    path = tmp_path / "movie.mkv"
    path.write_bytes(b"input")
    proc = MagicMock()
    proc.stdout = io.BytesIO(b"123456")
    proc.wait.return_value = 0
    launch = MagicMock(return_value=proc)
    monkeypatch.setattr(media_service, "_CHUNK", 4)
    monkeypatch.setattr(media_service, "_ffmpeg", lambda: "test-ffmpeg")
    monkeypatch.setattr(media_service.subprocess, "Popen", launch)
    return media_service.Decoder(), {"path": str(path), "bytes": 5}, launch


def test_stream_is_bounded_and_uses_only_local_demuxers(decoder):
    service, params, launch = decoder
    first = service.dispatch("decode_audio", params)
    assert base64.b64decode(first["pcm"]) == b"1234"
    assert not first["done"]
    command = launch.call_args.args[0]
    assert command[command.index("-protocol_whitelist") + 1] == "file"
    assert "concat" not in command[command.index("-format_whitelist") + 1]
    assert command[command.index("-i") + 1] == params["path"]
    last = service.dispatch("next_audio", {})
    assert base64.b64decode(last["pcm"]) == b"56"
    assert last["done"]
    assert launch.return_value.stdout.closed
    with pytest.raises(ValueError):
        service.dispatch("next_audio", {})


def test_failed_conversion_does_not_return_tail(decoder):
    service, params, launch = decoder
    service.dispatch("decode_audio", params)
    launch.return_value.wait.return_value = 1
    with pytest.raises(RuntimeError, match="FFmpeg"):
        service.dispatch("next_audio", {})
    assert launch.return_value.stdout.closed


def test_changed_source_aborts_conversion(decoder):
    from pathlib import Path

    service, params, launch = decoder
    service.dispatch("decode_audio", params)
    Path(params["path"]).write_bytes(b"edited")
    with pytest.raises(RuntimeError, match="changed"):
        service.dispatch("next_audio", {})
    assert launch.return_value.stdout.closed


def test_reject_before_launch(decoder):
    service, params, launch = decoder
    for bad in (
        dict(params, bytes=0),
        dict(params, path="https://example.org/audio.mp3"),
    ):
        with pytest.raises(ValueError):
            media_service.Decoder().dispatch("decode_audio", bad)
    with pytest.raises(ValueError):
        service.dispatch("next_audio", {})
    launch.assert_not_called()


@pytest.mark.parametrize("count", [0, 2])
def test_local_speaker_separation_sees_one_complete_recording(
    decoder, monkeypatch, count
):
    from gaia.audio import diarize

    service, params, _ = decoder
    monkeypatch.setattr(diarize, "is_available", lambda: True)
    monkeypatch.setattr(diarize, "load_engine", lambda: object())
    seen = []

    def cluster(engine, samples, requested, threshold, progress):
        seen.append((samples.tolist(), requested))
        return [diarize.SpeakerSpan(start=0, end=0.1, speaker="Speaker 1")]

    monkeypatch.setattr(diarize, "_cluster_samples", cluster)
    assert service.dispatch("speaker_status", {}) == {"reason": ""}
    service.dispatch("decode_audio", dict(params, speakers=count))
    with pytest.raises(ValueError):
        service.dispatch("speaker_spans", {})
    recording = service.recording
    assert service.dispatch("next_audio", {})["done"]
    spans = service.dispatch("speaker_spans", {})
    assert spans == [{"start": 0, "end": 0.1, "speaker": "Speaker 1"}]
    assert seen == [([n / 32768 for n in (0x3231, 0x3433, 0x3635)], count or None)]
    assert recording.closed


def test_unavailable_speaker_models_do_not_start_a_download(decoder, monkeypatch):
    from gaia.audio import diarize

    service, params, launch = decoder
    monkeypatch.setattr(diarize, "is_available", lambda: False)
    monkeypatch.setattr(
        diarize, "ensure_ready", lambda: pytest.fail("unexpected installer")
    )
    assert "sherpa" in service.dispatch("speaker_status", {})["reason"]
    with pytest.raises(RuntimeError, match="speaker"):
        service.dispatch("decode_audio", dict(params, speakers=2))
    launch.assert_not_called()


def test_failed_separation_removes_the_recording(decoder, monkeypatch):
    from gaia.audio import diarize

    service, params, _ = decoder
    monkeypatch.setattr(diarize, "is_available", lambda: True)
    monkeypatch.setattr(
        diarize, "diarize_pcm", MagicMock(side_effect=RuntimeError("engine failed"))
    )
    service.dispatch("decode_audio", dict(params, speakers=2))
    service.dispatch("next_audio", {})
    recording = service.recording
    with pytest.raises(RuntimeError, match="engine failed"):
        service.dispatch("speaker_spans", {})
    assert recording.closed


def test_public_recording_stays_private_and_is_deleted_after_decoding(
    decoder, monkeypatch
):
    from gaia.audio import media_url

    service, _, _ = decoder
    url = "https://example.org/audio.mp3"

    def fetch(address, root, progress, *, install_downloader):
        assert address == url and not install_downloader
        source = root / "episode.mp3"
        source.write_bytes(b"audio")
        return media_url.DownloadedMedia(source, url, False)

    monkeypatch.setattr(media_url, "fetch_media", fetch)
    downloaded = service.dispatch("fetch_recording", {"url": url})
    assert downloaded["bytes"] == 5
    folder = service.download.name
    service.dispatch("decode_audio", downloaded)
    service.dispatch("next_audio", {})
    assert not media_service.Path(folder).exists()


def test_private_address_never_reaches_downloader(decoder, monkeypatch):
    from gaia.audio import media_url

    service, _, launch = decoder
    monkeypatch.setattr(
        media_url, "_fetch_direct", lambda *_: pytest.fail("unexpected fetch")
    )
    with pytest.raises(media_url.MediaUrlError, match="Cannot fetch"):
        service.dispatch("fetch_recording", {"url": "http://127.0.0.1/audio.mp3"})
    assert service.download is None
    launch.assert_not_called()


def test_site_needing_downloader_never_installs_it_during_chat(decoder, monkeypatch):
    from gaia.audio import media_url

    service, _, launch = decoder
    monkeypatch.setattr(media_url, "_validated", lambda url: url)
    monkeypatch.setattr(media_url, "_package_installed", lambda: False)
    monkeypatch.setattr(
        media_url, "ensure_downloader", lambda *_: pytest.fail("unexpected installer")
    )
    with pytest.raises(media_url.MediaUrlError, match="yt-dlp"):
        service.dispatch("fetch_recording", {"url": "https://example.org/video"})
    assert service.download is None
    launch.assert_not_called()


def test_interrupted_transcription_resumes_exact_chunks_and_clears_after_publication(
    decoder, tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    identity = {
        "path": "private-name.wav",
        "model": "model-A",
        "server": "local",
        "language": "en",
    }
    rows = {"segments": [{"start": 0, "end": 0.01, "text": "Saved speech"}]}
    service, params, launch = decoder
    service.dispatch("decode_audio", params)
    assert service.dispatch("resume_audio", identity) is None
    service.dispatch("save_audio", rows)
    service.close()
    (path,) = (tmp_path / "home" / "transcripts" / ".partial" / "native").glob("*.json")
    assert "private-name" not in path.read_text()
    assert "1234" not in path.read_text()

    retry = media_service.Decoder()
    launch.return_value.stdout = io.BytesIO(b"123456")
    retry.dispatch("decode_audio", params)
    for field in identity:
        assert retry.dispatch("resume_audio", {**identity, field: "changed"}) is None
    assert retry.dispatch("resume_audio", identity) == rows
    retry.dispatch("next_audio", {})
    assert retry.dispatch("resume_audio", identity) is None
    assert path.exists()
    retry.dispatch("clear_audio", {})
    assert not path.exists()


def test_checkpoint_rejects_different_audio_at_the_same_position(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    cache = media_service.Recovery()
    assert cache.resume({}, 8, "aaa") is None
    cache.save({"segments": []})
    assert cache.resume({}, 8, "bbb") is None
    assert cache.resume({}, 16, "aaa") is None
    assert cache.resume({}, 8, "aaa") == {"segments": []}
    cache.current.write_text("not valid JSON")
    with pytest.raises(ValueError, match="Invalid transcript recovery"):
        cache.resume({}, 8, "aaa")


def test_recovery_prunes_only_stale_native_files(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    root = media_service.Recovery().root
    stale, other = root / ("f" * 64 + ".json"), root / "notes.json"
    for item in (stale, other):
        item.write_text("old")
        os.utime(item, (0, 0))
    media_service.Recovery()
    assert not stale.exists()
    assert other.exists()
