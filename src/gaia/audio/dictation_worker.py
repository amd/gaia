# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One local recording for the terminal composer. Only an explicit stop submits."""

import json
import os
import sys
import threading
import wave


def _emit(**event):
    print(json.dumps(event), flush=True)


def _record(stream, read_stop):
    stopped = threading.Event()
    submit = False

    def wait_for_stop():
        nonlocal submit
        submit = read_stop() == b"s"
        stopped.set()

    pcm = bytearray()
    with stream:
        _emit(listening=True)
        threading.Thread(target=wait_for_stop, daemon=True).start()
        while not stopped.is_set():
            block, overflow = stream.read(800)
            if overflow:
                raise ValueError("The microphone dropped audio. Please try again.")
            pcm.extend(block)
            if len(pcm) >= 60 * 32000:
                raise ValueError("Recording reached 60 seconds. Try a shorter request.")
    if not submit:
        raise ValueError("Dictation cancelled.")
    return bytes(pcm)


def _wav(path):
    with wave.open(path, "rb") as src:
        if src.getparams()[:3] != (1, 2, 16000):
            raise ValueError("Use a mono 16 kHz, 16-bit PCM WAV file.")
        if src.getnframes() > 60 * 16000:
            raise ValueError("Choose a recording up to 60 seconds long.")
        pcm = src.readframes(src.getnframes())
        if len(pcm) != src.getnframes() * 2:
            raise ValueError("Incomplete recording.")
        return pcm


def serve():
    from fastapi import HTTPException

    from gaia.ui.routers.speech import _dictate

    try:
        request = json.loads(sys.stdin.buffer.readline())
        if request == {"record": True}:
            import sounddevice as sd

            try:
                stream = sd.RawInputStream(samplerate=16000, channels=1, dtype="int16")
                pcm = _record(stream, lambda: os.read(sys.stdin.fileno(), 1))
            except sd.PortAudioError as exc:
                raise ValueError("Check microphone access and input device.") from exc
        elif isinstance(request, dict) and isinstance(request.get("wav"), str):
            pcm = _wav(request["wav"])
        else:
            raise ValueError("Invalid dictation request.")
        if len(pcm) < 6400:
            raise ValueError("Recording too short. Please try again.")
        text = _dictate(pcm)
        if not text.strip():
            raise ValueError("No speech detected.")
        _emit(text=text)
    except HTTPException as exc:
        _emit(error=exc.detail)
    except ValueError as exc:
        _emit(error=str(exc))
    except (OSError, ImportError, EOFError, wave.Error):
        _emit(error="Could not read audio. Check the recording or microphone.")
    return 0
