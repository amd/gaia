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
