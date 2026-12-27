# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for AudioRecorder with mocked sounddevice."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest


def test_voice_modules_never_load_a_local_model_runtime():
    """Speech runs in Lemonade, so the voice modules never import torch."""
    src = Path(__file__).resolve().parents[2] / "src"
    probe = (
        "import sys, gaia.audio.whisper_asr, gaia.audio.kokoro_tts, "
        "gaia.audio.audio_client; "
        "print(sorted(m for m in ('torch', 'whisper', 'kokoro', 'transformers') "
        "if m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONPATH": str(src)},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


@pytest.fixture
def mock_sd():
    """Mock sounddevice module."""
    with patch("gaia.audio.audio_recorder.sd") as mock:
        # Mock query_devices for default device
        mock.query_devices.return_value = {
            "name": "Test Microphone",
            "index": 0,
            "max_input_channels": 2,
            "default_samplerate": 16000.0,
        }

        # Mock InputStream
        mock_stream = MagicMock()
        # Return (frames, overflowed) where frames is (CHUNK, channels) shape
        chunk_size = 2048
        silence = np.zeros((chunk_size, 1), dtype=np.float32)
        mock_stream.read.return_value = (silence, False)
        mock.InputStream.return_value = mock_stream

        yield mock


@pytest.fixture
def recorder(mock_sd):
    """Create an AudioRecorder with mocked sounddevice."""
    from gaia.audio.audio_recorder import AudioRecorder

    return AudioRecorder(device_index=0)


class TestAudioRecorderInit:
    def test_default_init(self, recorder):
        assert recorder.RATE == 16000
        assert recorder.CHANNELS == 1
        assert recorder.DTYPE == "float32"
        assert recorder.CHUNK == 2048
        assert recorder.device_index == 0
        assert not recorder.is_recording

    def test_custom_device_index(self, mock_sd):
        from gaia.audio.audio_recorder import AudioRecorder

        rec = AudioRecorder(device_index=3)
        assert rec.device_index == 3

    def test_default_device_index(self, mock_sd):
        from gaia.audio.audio_recorder import AudioRecorder

        mock_sd.query_devices.return_value = {
            "name": "Default Mic",
            "index": 2,
            "max_input_channels": 1,
            "default_samplerate": 16000.0,
        }
        rec = AudioRecorder()
        assert rec.device_index == 2

    def test_missing_sounddevice_raises(self):
        with patch("gaia.audio.audio_recorder.sd", None):
            import gaia.audio.audio_recorder as mod

            # Re-assign sd to None to simulate missing import
            original_sd = mod.sd
            mod.sd = None
            try:
                with pytest.raises(ImportError, match="sounddevice"):
                    mod.AudioRecorder()
            finally:
                mod.sd = original_sd

    @pytest.mark.parametrize(
        "module, cls",
        [
            ("gaia.audio.audio_recorder", "AudioRecorder"),
            ("gaia.audio.kokoro_tts", "KokoroTTS"),
        ],
    )
    def test_frozen_build_never_offers_pip(self, module, cls, monkeypatch):
        import importlib

        mod = importlib.import_module(module)
        monkeypatch.setattr(mod, "sd", None)
        monkeypatch.setattr(mod, "_SD_IMPORT_ERROR", ImportError("sounddevice"))
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        with pytest.raises(ImportError) as exc:
            if cls == "AudioRecorder":
                mod.AudioRecorder()
            else:
                mod.KokoroTTS._require_sounddevice()
        message = str(exc.value)
        assert "isn't bundled in this GAIA build" in message
        assert "pip install" not in message

    def test_import_survives_sounddevice_without_portaudio(self, monkeypatch):
        """sounddevice raises OSError at import when PortAudio is absent (Linux)."""
        import importlib
        import importlib.abc

        import gaia.audio.audio_recorder as mod

        class _NoPortAudio(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name == "sounddevice":
                    raise OSError("PortAudio library not found")
                return None

        monkeypatch.delitem(sys.modules, "sounddevice", raising=False)
        monkeypatch.setattr(sys, "meta_path", [_NoPortAudio(), *sys.meta_path])
        try:
            importlib.reload(mod)
            assert mod.sd is None
            assert isinstance(mod._SD_IMPORT_ERROR, OSError)
        finally:
            monkeypatch.undo()
            importlib.reload(mod)

    def test_portaudio_missing_names_the_system_package(self, monkeypatch):
        import gaia.audio.audio_recorder as mod

        monkeypatch.setattr(mod, "sd", None)
        monkeypatch.setattr(
            mod, "_SD_IMPORT_ERROR", OSError("PortAudio library not found")
        )
        with pytest.raises(ImportError) as exc:
            mod.AudioRecorder()
        message = str(exc.value)
        assert "PortAudio library not found" in message
        assert "libportaudio2" in message
        assert "pip install" not in message


class TestListDevices:
    def test_list_audio_devices(self, recorder, mock_sd):
        mock_sd.query_devices.return_value = [
            {"name": "Mic 1", "index": 0, "max_input_channels": 2},
            {"name": "Speaker", "index": 1, "max_input_channels": 0},
            {"name": "Mic 2", "index": 2, "max_input_channels": 1},
        ]
        devices = recorder.list_audio_devices()
        assert len(devices) == 2
        assert devices[0]["name"] == "Mic 1"
        assert devices[1]["name"] == "Mic 2"


class TestGetDeviceName:
    def test_get_device_name(self, recorder, mock_sd):
        mock_sd.query_devices.return_value = {
            "name": "Test Microphone",
            "index": 0,
        }
        assert recorder.get_device_name() == "Test Microphone"

    def test_get_device_name_error(self, recorder, mock_sd):
        mock_sd.query_devices.side_effect = Exception("Device error")
        name = recorder.get_device_name()
        assert "Error" in name


CHUNK = 2048
LOUD_CHUNKS = 15
#: The recorder queues a phrase after this many quiet chunks.
QUIET_CHUNKS = 10


def _speak_once(mock_stream):
    """Feed the recorder one loud phrase, then silence for good."""
    loud = np.full((CHUNK, 1), 0.1, dtype=np.float32)
    silence = np.zeros((CHUNK, 1), dtype=np.float32)
    phrase = iter([loud] * LOUD_CHUNKS)
    mock_stream.read.side_effect = lambda _: (next(phrase, silence), False)


class TestRecording:
    def test_start_stop_recording(self, recorder, mock_sd):
        """Test that start/stop recording works without errors."""
        # Make the stream read return silence quickly
        mock_stream = mock_sd.InputStream.return_value
        silence = np.zeros((2048, 1), dtype=np.float32)
        mock_stream.read.return_value = (silence, False)

        recorder.start_recording()
        assert recorder.is_recording
        time.sleep(0.3)
        recorder.stop_recording()
        assert not recorder.is_recording

    def test_stop_recording_leaves_no_orphaned_threads(self, recorder, mock_sd):
        mock_stream = mock_sd.InputStream.return_value
        mock_stream.read.return_value = (
            np.zeros((2048, 1), dtype=np.float32),
            False,
        )

        recorder.start_recording()
        record_thread = recorder.record_thread
        process_thread = recorder.process_thread
        # stop_recording joins its workers without a timeout, so bound it here or a hang stalls the suite instead of failing.
        stopper = threading.Thread(target=recorder.stop_recording, daemon=True)
        stopper.start()
        stopper.join(timeout=2.0)
        assert not stopper.is_alive(), "stop_recording hung joining a worker thread"

        record_thread.join(timeout=2.0)
        process_thread.join(timeout=2.0)
        assert not record_thread.is_alive()
        assert not process_thread.is_alive()
        assert not recorder.is_recording
        assert mock_stream.stop.call_count >= 1
        assert mock_stream.close.call_count >= 1

    def test_stop_recording_is_idempotent(self, recorder, mock_sd):
        mock_stream = mock_sd.InputStream.return_value
        mock_stream.read.return_value = (
            np.zeros((2048, 1), dtype=np.float32),
            False,
        )

        recorder.stop_recording()  # never started: a quiet no-op, not an error
        recorder.start_recording()
        recorder.stop_recording()
        recorder.stop_recording()  # second stop joins dead threads and returns

        assert not recorder.is_recording
        assert not recorder.record_thread.is_alive()
        assert not recorder.process_thread.is_alive()

    def test_process_thread_drains_the_audio_queue(self, recorder, mock_sd):
        mock_stream = mock_sd.InputStream.return_value
        mock_stream.read.return_value = (
            np.zeros((2048, 1), dtype=np.float32),
            False,
        )

        recorder.start_recording()
        try:
            recorder.audio_queue.put(np.zeros(16, dtype=np.float32))
            deadline = time.monotonic() + 30.0
            while not recorder.audio_queue.empty() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert recorder.audio_queue.empty()
        finally:
            recorder.stop_recording()

        assert not recorder.process_thread.is_alive()

    def test_double_start_warning(self, recorder, mock_sd):
        """Test that starting recording twice logs a warning."""
        mock_stream = mock_sd.InputStream.return_value
        silence = np.zeros((2048, 1), dtype=np.float32)
        mock_stream.read.return_value = (silence, False)

        recorder.start_recording()
        recorder.start_recording()  # Should warn, not error
        time.sleep(0.2)
        recorder.stop_recording()

    def test_speech_detection_queues_audio(self, recorder, mock_sd):
        """Test that speech above threshold gets queued."""
        _speak_once(mock_sd.InputStream.return_value)

        # Only start the record thread (not the process thread which drains the queue)
        recorder.is_recording = True
        recorder.record_thread = threading.Thread(target=recorder._record_audio)
        recorder.record_thread.start()
        try:
            phrase = recorder.audio_queue.get(timeout=30.0)
        finally:
            recorder.is_recording = False
            recorder.record_thread.join(timeout=30.0)

        assert len(phrase) == (LOUD_CHUNKS + QUIET_CHUNKS) * CHUNK

    def test_pause_resume(self, recorder, mock_sd):
        """Test pause and resume functionality."""
        mock_stream = mock_sd.InputStream.return_value
        silence = np.zeros((2048, 1), dtype=np.float32)
        mock_stream.read.return_value = (silence, False)

        recorder.start_recording()
        time.sleep(0.2)

        recorder.pause_recording()
        assert recorder.is_paused

        recorder.resume_recording()
        assert not recorder.is_paused

        recorder.stop_recording()


class TestPauseAndCaptureFailure:
    def test_pause_discards_mic_audio_but_keeps_draining(self, recorder, mock_sd):
        """While paused the device is read and thrown away, never queued."""
        mock_stream = mock_sd.InputStream.return_value
        _speak_once(mock_stream)

        recorder.pause_recording()
        recorder.is_recording = True
        recorder.record_thread = threading.Thread(target=recorder._record_audio)
        recorder.record_thread.start()
        # One read more than a whole phrase, which would be queued by then.
        enough = LOUD_CHUNKS + QUIET_CHUNKS + 1
        deadline = time.monotonic() + 30.0
        try:
            while mock_stream.read.call_count < enough and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            recorder.is_recording = False
            recorder.record_thread.join(timeout=30.0)

        assert mock_stream.read.call_count >= enough
        assert recorder.audio_queue.empty()

    def test_dead_capture_thread_reads_as_not_recording(self, recorder, mock_sd):
        """A device error must not leave callers waiting on 'Listening...'."""
        mock_stream = mock_sd.InputStream.return_value
        mock_stream.read.side_effect = OSError("device unplugged")

        recorder.start_recording()
        try:
            recorder.record_thread.join(timeout=2.0)
            assert not recorder.is_recording
            assert recorder.capture_failed
        finally:
            recorder.stop_recording()  # also ends the non-daemon process thread
        # Cleanup must leave the original error visible to the supervisor.
        assert recorder.capture_failed
        assert "device unplugged" in recorder.mic_error
