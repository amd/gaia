# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Fetch or decode one approved recording for gaiacpp. Optional local speaker separation."""

import base64
import os
import subprocess
import tempfile
from pathlib import Path

from gaia.native_service import run_service, serve_requests

# Five minutes of mono 16 kHz PCM, well under the transport's line limit.
_CHUNK = 300 * 16000 * 2
# Match the media containers offered by the Agent UI. Deliberately exclude
# playlist and concatenation demuxers that could open secondary inputs.
_FORMATS = (
    "wav,mp3,mov,ogg,flac,matroska,webm,avi,asf,aac,mpeg,mpegts,aiff,flv,"
    "mpegvideo,mxf,rm,ac3,amr,ape,au,caf,dts,eac3,wv"
)


def _ffmpeg():
    # Never consult the open project or search a relative PATH entry.
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for entry in os.get_exec_path():
        folder = Path(entry)
        if not folder.is_absolute() or folder.resolve() == Path.cwd():
            continue
        program = folder / name
        if program.is_file() and os.access(program, os.X_OK):
            return str(program)
    raise RuntimeError("Install FFmpeg on PATH to decode video or long recordings.")


class Decoder:
    def __init__(self):
        self.process = None
        self.source = None
        self.initial = None
        self.recording = None
        self.speakers = None
        self.finished = False
        self.download = None

    def _start(self, params):
        path = Path(params["path"])
        if not path.is_absolute() or not path.is_file() or path.is_symlink():
            raise ValueError("Expected a local recording at an absolute path")
        count = params.get("speakers", 1)
        if type(count) is not int or count < 0:
            raise ValueError("Expected a nonnegative speaker count")
        if count != 1:
            from gaia.audio import diarize

            if not diarize.is_available():
                raise RuntimeError(
                    "Local speaker separation requires sherpa-onnx and its speaker models."
                )
            self.speakers = count or None
            # Unnamed scratch storage disappears even if the native caller
            # cancels or the optional audio library terminates this process.
            self.recording = tempfile.TemporaryFile()
        self.source = path
        self.initial = path.stat()
        if self.initial.st_size != params["bytes"]:
            raise ValueError("Recording size changed before decoding")
        # No playlists, external protocols, generated output paths or command
        # fragments from the caller. Only the first audio stream is decoded.
        self.process = subprocess.Popen(
            [
                _ffmpeg(),
                "-nostdin",
                "-loglevel",
                "error",
                "-xerror",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                _FORMATS,
                "-i",
                str(path),
                "-map",
                "0:a:0",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "s16le",
                "pipe:1",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def dispatch(self, method, params):
        if (
            method == "fetch_recording"
            and self.source is None
            and self.download is None
        ):
            from gaia.audio.media_url import fetch_media

            _ffmpeg()
            self.download = tempfile.TemporaryDirectory(prefix="gaia-recording-")
            root = Path(self.download.name).resolve()
            try:
                media = fetch_media(
                    params["url"], root, lambda _line: None, install_downloader=False
                )
                file = media.path.resolve(strict=True)
                if (
                    not file.is_relative_to(root)
                    or not file.is_file()
                    or media.path.is_symlink()
                ):
                    raise ValueError(
                        "The downloader returned a file outside its private directory"
                    )
                return {"path": str(file), "bytes": file.stat().st_size}
            except Exception:
                self.close()
                raise
        if method == "speaker_status":
            from gaia.audio import diarize

            if not diarize.is_available():
                return {
                    "reason": "Local speaker separation needs sherpa-onnx and the GAIA speaker models."
                }
            try:
                _ffmpeg()
            except RuntimeError as exc:
                return {"reason": str(exc)}
            return {"reason": ""}
        if method == "speaker_spans" and self.finished and self.recording is not None:
            from gaia.audio import diarize

            try:
                spans = diarize.diarize_pcm(self.recording, self.speakers)
                return [
                    {"start": s.start, "end": s.end, "speaker": s.speaker}
                    for s in spans
                ]
            finally:
                self.close()
        if method == "decode_audio" and self.source is None:
            try:
                self._start(params)
            except Exception:
                self.close()
                raise
        elif method != "next_audio" or self.process is None:
            raise ValueError(
                "Expected one decode_audio followed by next_audio requests"
            )
        try:
            data = self.process.stdout.read(_CHUNK)
            current = self.source.stat()
            if any(
                getattr(current, field) != getattr(self.initial, field)
                for field in ("st_size", "st_mtime_ns", "st_ino", "st_dev")
            ):
                raise RuntimeError("Recording changed during decoding")
            if self.recording is not None:
                self.recording.write(data)
            done = len(data) < _CHUNK
            if done:
                code = self.process.wait(timeout=10)
                if code or len(data) % 2:
                    raise RuntimeError(
                        f"FFmpeg could not decode this recording (exit {code}). Check the audio stream."
                    )
                self.process.stdout.close()
                self.process = None
                self.finished = True
                self._remove_download()
            return {"pcm": base64.b64encode(data).decode("ascii"), "done": done}
        except Exception:
            self.close()
            raise

    def _remove_download(self):
        if self.download is not None:
            self.download.cleanup()
            self.download = None

    def close(self):
        if self.recording is not None:
            self.recording.close()
            self.recording = None
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            self.process.stdout.close()
            self.process = None
        self._remove_download()


def serve(reader, writer):
    decoder = Decoder()
    try:
        serve_requests(reader, writer, decoder.dispatch)
    finally:
        decoder.close()


if __name__ == "__main__":
    run_service(serve)
