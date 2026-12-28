# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Acoustic speaker diarization — who spoke when, from the audio itself.

Text alone cannot tell one voice from another. Asked to segment a transcript by
speaker, a language model guesses: sixty labels in a four-person meeting, and no
way to know that the person talking at minute 2 is the same one at minute 40.
Pauses narrow it down but do not identify anyone.

This runs the real thing locally: pyannote's segmentation network and a
WeSpeaker embedding model, both exported to ONNX and executed by sherpa-onnx.
No PyTorch, no HuggingFace token, no gated licence — the models are plain
GitHub release downloads, redistributed under their original MIT terms.

Everything is fetched on first use, never at import or startup.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, List, Optional

from gaia.env import child_env
from gaia.home import gaia_home
from gaia.logger import get_logger
from gaia.tool_cancellation import ToolCancelled, current_cancel_event
from gaia.utils.archive import ArchiveError, safe_extract

log = get_logger(__name__)

DOCS_URL = "https://amd-gaia.ai/docs/guides/transcription"

#: Where the models live once fetched.
MODEL_DIR = gaia_home() / "models" / "diarization"

_SEGMENTATION_ARCHIVE = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
)
# The release tag really is spelled "recongition" upstream.
_EMBEDDING_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
)

_SEGMENTATION_MODEL = MODEL_DIR / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
_EMBEDDING_MODEL = MODEL_DIR / "wespeaker_en_voxceleb_resnet34_LM.onnx"

#: Measured on a 46-minute 4-speaker meeting: 0.50 over-split to 10 clusters and
#: 0.75 collapsed to 2, while 0.65 gave 5. Tuned on one recording, so it is a
#: sensible default rather than a universal constant — pass ``num_speakers``
#: when the count is actually known.
DEFAULT_CLUSTER_THRESHOLD = 0.65

#: Thread oversubscription measurably hurts: 16 and 32 threads ran 1.5-4x
#: SLOWER than 8 on the same file.
NUM_THREADS = 8

REQUIRED_SAMPLE_RATE = 16000

#: How to install the system ALSA library the Linux binary loads sherpa-onnx
#: against. Ubuntu 24.04 renamed the package, and apt refuses the old name there.
ALSA_INSTALL_HINT = (
    "sudo apt install libasound2 (libasound2t64 on Ubuntu 24.04 and newer), "
    "or sudo dnf install alsa-lib"
)


class DiarizationError(RuntimeError):
    """Diarization could not run. The message says what to do about it."""


@dataclass(frozen=True)
class SpeakerSpan:
    """A stretch of audio attributed to one voice."""

    start: float
    end: float
    speaker: str


def is_available() -> bool:
    """Whether diarization can run right now without downloading anything."""
    if not (_SEGMENTATION_MODEL.is_file() and _EMBEDDING_MODEL.is_file()):
        return False
    return _package_installed()


def ensure_ready(progress: Optional[Callable[[str], None]] = None) -> None:
    """Install sherpa-onnx and fetch the models, if they are not here yet.

    Roughly 40 MB of wheel and 33 MB of models, once. Raises
    :class:`DiarizationError` with the manual command when it cannot.
    """
    _say = progress or (lambda _m: None)
    _ensure_package(_say)
    if getattr(sys, "frozen", False):
        # The engine is bundled, so a broken one fails before the model download.
        load_engine()
    _ensure_models(_say)


def load_engine():
    """Import sherpa-onnx, or raise :class:`DiarizationError` naming the fix.

    The Linux binary does not ship ALSA, so its sherpa-onnx loads the system
    ``libasound.so.2``; on a machine without it the import itself fails.
    """
    try:
        import sherpa_onnx
    except ImportError as e:
        if "libasound" in str(e):
            raise DiarizationError(
                "Speaker identification needs the system ALSA library "
                f"(libasound.so.2), which this machine is missing ({e}). "
                f"Install it with: {ALSA_INSTALL_HINT}. See {DOCS_URL}"
            ) from e
        raise DiarizationError(
            f"Could not load sherpa-onnx, which provides speaker identification: "
            f"{e}. See {DOCS_URL}"
        ) from e
    return sherpa_onnx


def diarize(
    wav_path: os.PathLike | str,
    num_speakers: Optional[int] = None,
    cluster_threshold: float = DEFAULT_CLUSTER_THRESHOLD,
    progress: Optional[Callable[[str], None]] = None,
) -> List[SpeakerSpan]:
    """Return who spoke when, in order.

    Args:
        wav_path: 16 kHz mono WAV — the same file transcription reads.
        num_speakers: Exact speaker count when known. Far more accurate than
            letting the clustering decide; leave ``None`` to auto-detect.
        cluster_threshold: Auto-detect sensitivity. Lower splits more.
        progress: Called with human-readable status while it runs.

    Raises:
        DiarizationError: components or a system library missing, or the audio
            is the wrong shape.
    """
    sherpa_onnx = load_engine()

    path = Path(wav_path).expanduser()
    if not path.is_file():
        raise DiarizationError(f"No such audio file: {path}")

    samples, sample_rate = _read_wav(path)
    if sample_rate != REQUIRED_SAMPLE_RATE:
        raise DiarizationError(
            f"{path.name} is {sample_rate} Hz; diarization needs "
            f"{REQUIRED_SAMPLE_RATE} Hz mono. Decode it with "
            "gaia.audio.media.to_wav16k_mono() first."
        )

    return _cluster_samples(
        sherpa_onnx, samples, num_speakers, cluster_threshold, progress
    )


def diarize_pcm(stream, num_speakers: Optional[int] = None) -> List[SpeakerSpan]:
    """Identify voices across a complete seekable 16 kHz mono s16le recording."""
    import numpy as np

    stream.seek(0)
    samples = np.fromfile(stream, dtype="<i2").astype(np.float32)
    samples /= 32768.0
    return _cluster_samples(
        load_engine(), samples, num_speakers, DEFAULT_CLUSTER_THRESHOLD, None
    )


def _cluster_samples(sherpa_onnx, samples, num_speakers, cluster_threshold, progress):
    import numpy as np

    clustering = (
        sherpa_onnx.FastClusteringConfig(num_clusters=int(num_speakers))
        if num_speakers
        else sherpa_onnx.FastClusteringConfig(
            num_clusters=-1, threshold=cluster_threshold
        )
    )
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(_SEGMENTATION_MODEL)
            ),
            num_threads=NUM_THREADS,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(_EMBEDDING_MODEL), num_threads=NUM_THREADS
        ),
        clustering=clustering,
    )
    if not config.validate():
        raise DiarizationError(
            "The diarization models failed validation. Delete "
            f"{MODEL_DIR} and run this again to re-download them."
        )

    if progress:
        minutes = len(samples) / REQUIRED_SAMPLE_RATE / 60
        progress(
            f"Identifying speakers in {minutes:.0f}m of audio "
            f"— around {minutes * 0.09:.0f}m to go"
        )

    result = sherpa_onnx.OfflineSpeakerDiarization(config).process(
        np.asarray(samples, dtype="float32")
    )
    return [
        SpeakerSpan(start=s.start, end=s.end, speaker=f"Speaker {s.speaker + 1}")
        for s in result.sort_by_start_time()
    ]


def diarize_in_child(
    wav_path: os.PathLike | str,
    num_speakers: Optional[int] = None,
    cluster_threshold: float = DEFAULT_CLUSTER_THRESHOLD,
) -> List[SpeakerSpan]:
    """:func:`diarize` in its own process, ended at once on Stop.

    sherpa-onnx holds the GIL for its whole run: in the Agent UI server that
    froze every request, keepalives included, for minutes on a long recording.
    A frozen binary is its own interpreter: its entry runs ``-m gaia.*``.

    Raises:
        DiarizationError: the child failed; its message says why.
        ToolCancelled: the agent stopped waiting.
    """
    with tempfile.TemporaryDirectory(prefix="gaia-diarize-") as scratch:
        spans_file = Path(scratch) / "spans.json"
        errors_file = Path(scratch) / "errors.txt"
        with errors_file.open("w", encoding="utf-8") as errors:
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "gaia.audio.diarize",
                    str(Path(wav_path).expanduser()),
                    str(spans_file),
                    str(num_speakers or 0),
                    str(cluster_threshold),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                env=_child_env_with_this_gaia(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                cancel = current_cancel_event()
                while True:
                    try:
                        child.wait(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        if cancel is not None and cancel.is_set():
                            raise ToolCancelled() from None
            finally:
                # Any way out of the wait (Stop, Ctrl-C, an error) ends the child.
                if child.poll() is None:
                    child.kill()
                    child.wait()
        if child.returncode != 0:
            said = errors_file.read_text(encoding="utf-8", errors="replace").strip()
            raise DiarizationError(
                said.splitlines()[-1]
                if said
                else f"Speaker identification exited with code {child.returncode}."
            )
        if not spans_file.is_file():
            raise DiarizationError(
                f"Speaker identification ran in {sys.executable} but returned "
                "no result. That interpreter may import a different GAIA "
                f"install than {Path(__file__).parents[2]}."
            )
        return [
            SpeakerSpan(**span)
            for span in json.loads(spans_file.read_text(encoding="utf-8"))
        ]


def _child_env_with_this_gaia() -> dict:
    """The child must import this copy of GAIA, not another install."""
    if getattr(sys, "frozen", False):
        # The binary's -m runner puts PYTHONPATH ahead of its own bundle.
        return child_env(relaunch_self=True, extra={"PYTHONPATH": ""})
    here = str(Path(__file__).resolve().parents[2])
    inherited = os.environ.get("PYTHONPATH")
    return child_env(
        extra={
            "PYTHONPATH": os.pathsep.join([here, inherited] if inherited else [here])
        }
    )


def _read_wav(path: Path):
    """Read a mono WAV as float32 samples in -1..1."""
    import numpy as np

    with wave.open(str(path)) as handle:
        if handle.getnchannels() != 1:
            raise DiarizationError(
                f"{path.name} has {handle.getnchannels()} channels; "
                "diarization needs mono."
            )
        if handle.getsampwidth() != 2:
            raise DiarizationError(
                f"{path.name} is not 16-bit PCM, which diarization requires."
            )
        frames = handle.readframes(handle.getnframes())
        rate = handle.getframerate()
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return samples, rate


def _package_installed() -> bool:
    """Whether sherpa-onnx can be imported, without importing it."""
    return importlib.util.find_spec("sherpa_onnx") is not None


def _ensure_package(say: Callable[[str], None]) -> None:
    if _package_installed():
        return

    if getattr(sys, "frozen", False):
        # pip cannot help here: sys.executable is this .exe, not an
        # interpreter, and a frozen app does not import from the system's
        # site-packages either. The engine has to be bundled at build time.
        raise DiarizationError(
            "Speaker identification is missing from this build of GAIA. It "
            "has to be bundled when the binary is built, not installed "
            "afterwards. Rebuild with the 'diarize' extra installed "
            "(pip install -e '.[api,rag,diarize]' before running freeze.py), "
            f"or use a source checkout. See {DOCS_URL}"
        )

    from gaia.agents.install_hints import (
        PackageInstallerUnavailableError,
        format_command,
        resolve_pip_frontend,
    )

    # GAIA's installer builds its venv with uv, which has no pip in it.
    try:
        frontend = resolve_pip_frontend()
    except PackageInstallerUnavailableError as e:
        raise DiarizationError(f"{e} See {DOCS_URL}") from e
    manual = format_command([*frontend.display, "sherpa-onnx"])

    say("Installing the speaker-identification engine (about 40 MB, once)...")
    try:
        subprocess.run(
            [*frontend.argv, "--quiet", "sherpa-onnx"],
            check=True,
            capture_output=True,
            text=True,
            timeout=900,
            # Never inherit our stdin: on the TUI's subprocess transport it is
            # a pipe fed one line per turn, so a child that reads it blocks
            # forever waiting for input that cannot arrive until this call
            # returns.
            stdin=subprocess.DEVNULL,
            env=child_env(),
        )
    except subprocess.CalledProcessError as e:
        raise DiarizationError(
            "Could not install sherpa-onnx, which provides speaker "
            f"identification: {(e.stderr or e.stdout or '').strip()[:400]}\n"
            f"Install it manually with: {manual}\nSee {DOCS_URL}"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise DiarizationError(
            "Installing sherpa-onnx timed out. Install it manually with: "
            f"{manual}\nSee {DOCS_URL}"
        ) from e

    importlib.invalidate_caches()
    if not _package_installed():
        raise DiarizationError(
            "sherpa-onnx installed but cannot be imported. If GAIA is running "
            "from a different environment than the one just installed into, "
            "install it there instead. "
            f"See {DOCS_URL}"
        )


def _ensure_models(say: Callable[[str], None]) -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    if not _SEGMENTATION_MODEL.is_file():
        say("Downloading the speaker-segmentation model (7 MB, once)...")
        archive = MODEL_DIR / "segmentation.tar.bz2"
        _download(_SEGMENTATION_ARCHIVE, archive)
        try:
            _unpack_models(archive, MODEL_DIR)
        finally:
            archive.unlink(missing_ok=True)

    if not _EMBEDDING_MODEL.is_file():
        say("Downloading the voice-embedding model (26 MB, once)...")
        _download(_EMBEDDING_URL, _EMBEDDING_MODEL)

    missing = [p for p in (_SEGMENTATION_MODEL, _EMBEDDING_MODEL) if not p.is_file()]
    if missing:
        raise DiarizationError(
            "The diarization models are still missing after download: "
            + ", ".join(p.name for p in missing)
            + f". Check network access to github.com, or see {DOCS_URL}"
        )


def _download(url: str, destination: Path) -> None:
    """Fetch to a temp file first so an interrupted download is not mistaken
    for a complete one on the next run."""
    import requests

    partial = destination.with_suffix(destination.suffix + ".part")
    try:
        with requests.get(url, stream=True, timeout=120) as response:
            # raise_for_status() lets odd codes like GitHub's 618 through.
            if not 200 <= response.status_code < 300:
                raise DiarizationError(
                    f"Could not download {url}: the server answered HTTP "
                    f"{response.status_code}. Try again; diarization needs "
                    f"one-time access to github.com. See {DOCS_URL}"
                )
            with partial.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    handle.write(chunk)
        partial.replace(destination)
    except requests.RequestException as e:
        partial.unlink(missing_ok=True)
        raise DiarizationError(
            f"Could not download {url}: {e}. Diarization needs one-time "
            f"access to github.com. See {DOCS_URL}"
        ) from e


def _unpack_models(archive: Path, target: Path) -> None:
    """Extract a model archive, refusing any member that would escape *target*."""
    try:
        safe_extract(archive, target, kind="tar")
    except ArchiveError as e:
        raise DiarizationError(
            f"Refusing to unpack the segmentation model: {e}. Delete {target} "
            f"and try again. See {DOCS_URL}"
        ) from e
    except (tarfile.TarError, OSError) as e:
        raise DiarizationError(
            f"Could not unpack the segmentation model: {e}. Delete "
            f"{target} and try again."
        ) from e


def _child_main(argv: List[str]) -> int:
    wav_path, spans_file, speakers, threshold = argv
    try:
        spans = diarize(
            wav_path,
            num_speakers=int(speakers) or None,
            cluster_threshold=float(threshold),
        )
    except DiarizationError as e:
        print(e, file=sys.stderr)
        return 3
    Path(spans_file).write_text(
        json.dumps([asdict(span) for span in spans]), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    sys.exit(_child_main(sys.argv[1:]))
