# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tests for acoustic speaker diarization."""

import subprocess
import sys
import tarfile
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gaia.audio import diarize
from gaia.audio.diarize import DiarizationError


def _write_wav(path: Path, seconds=1.0, rate=16000, channels=1, width=2):
    import struct

    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(
            struct.pack(f"<{frames * channels}h", *([0] * frames * channels))
        )
    return path


class TestAudioValidation:
    """Bad audio must be named precisely, not fail deep inside the model."""

    @pytest.fixture(autouse=True)
    def _engine_importable(self, monkeypatch):
        # Validation runs before the engine is used; the [diarize] extra is optional.
        monkeypatch.setitem(sys.modules, "sherpa_onnx", MagicMock())

    def test_missing_file(self, tmp_path):
        with pytest.raises(DiarizationError, match="No such audio file"):
            diarize.diarize(tmp_path / "nope.wav")

    def test_wrong_sample_rate_names_the_fix(self, tmp_path):
        wav = _write_wav(tmp_path / "a.wav", rate=44100)
        with pytest.raises(DiarizationError) as e:
            diarize.diarize(wav)
        assert "44100" in str(e.value)
        assert "to_wav16k_mono" in str(e.value)

    def test_stereo_is_rejected(self, tmp_path):
        wav = _write_wav(tmp_path / "s.wav", channels=2)
        with pytest.raises(DiarizationError, match="mono"):
            diarize.diarize(wav)


class TestAvailability:
    def test_unavailable_without_models(self, tmp_path):
        with patch.object(diarize, "_SEGMENTATION_MODEL", tmp_path / "nope.onnx"):
            assert diarize.is_available() is False

    def test_setup_is_lazy(self):
        """Nothing may install or download at import time."""
        source = Path(diarize.__file__).read_text(encoding="utf-8")
        body = source.split("def ensure_ready")[0]
        assert "pip install" not in body.replace('"pip", "install"', "")
        assert "requests.get" not in body


@pytest.mark.usefixtures("pip_available")
class TestInstallFailures:
    """A failed setup must say what to run by hand."""

    def test_pip_failure_gives_the_manual_command(self):
        error = subprocess.CalledProcessError(1, "pip", stderr="no network")
        with patch.object(diarize, "_package_installed", return_value=False):
            with patch("subprocess.run", side_effect=error):
                with pytest.raises(DiarizationError) as e:
                    diarize._ensure_package(lambda _m: None)
        assert "pip install" in str(e.value)
        assert "sherpa-onnx" in str(e.value)

    def test_an_environment_without_pip_installs_with_uv(self):
        """GAIA's installer builds its venv with uv, which has no pip in it.

        Regression: every installed copy failed first-run speaker
        identification with "No module named pip".
        """
        with (
            patch.object(diarize, "_package_installed", side_effect=[False, True]),
            patch("gaia.agents.install_hints._pip_available", return_value=False),
            patch("gaia.agents.install_hints._find_uv", return_value=("uv", "uv")),
            patch("subprocess.run") as run,
        ):
            diarize._ensure_package(lambda _m: None)

        assert run.call_args.args[0] == [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--quiet",
            "sherpa-onnx",
        ]

    def test_no_way_to_install_is_reported(self):
        with (
            patch.object(diarize, "_package_installed", return_value=False),
            patch("gaia.agents.install_hints._pip_available", return_value=False),
            patch("gaia.agents.install_hints._find_uv", return_value=None),
            patch("subprocess.run") as run,
        ):
            with pytest.raises(DiarizationError, match="uv"):
                diarize._ensure_package(lambda _m: None)
        run.assert_not_called()

    def test_install_that_does_not_take_is_reported(self):
        """pip returning 0 while the module still cannot be imported."""
        with patch.object(diarize, "_package_installed", return_value=False):
            with patch("subprocess.run"):
                with pytest.raises(DiarizationError, match="cannot be imported"):
                    diarize._ensure_package(lambda _m: None)

    def test_already_installed_does_not_shell_out(self):
        with patch.object(diarize, "_package_installed", return_value=True):
            with patch("subprocess.run") as run:
                diarize._ensure_package(lambda _m: None)
        run.assert_not_called()

    def test_pip_install_does_not_inherit_stdin(self):
        """The child must not inherit the host's stdin. Over the TUI's
        subprocess transport, the agent's own stdin is a pipe fed one line
        per turn — a child that reads it blocks forever waiting for input
        that cannot arrive until this very call returns."""
        with patch.object(diarize, "_package_installed", side_effect=[False, True]):
            with patch("subprocess.run") as run:
                diarize._ensure_package(lambda _m: None)
        assert run.call_args.kwargs.get("stdin") == subprocess.DEVNULL

    def test_a_frozen_build_refuses_to_pip_install(self):
        """Regression: the shipped binary silently had no speaker ID.

        Inside PyInstaller, sys.executable is the .exe — so `sys.executable -m
        pip install` can never work, and the frozen app would not import from
        site-packages anyway. It must say the engine has to be bundled.
        """
        with patch.object(diarize, "_package_installed", return_value=False):
            with patch.object(diarize.sys, "frozen", True, create=True):
                with patch("subprocess.run") as run:
                    with pytest.raises(DiarizationError) as e:
                        diarize._ensure_package(lambda _m: None)
        run.assert_not_called()
        assert "bundled" in str(e.value)
        assert "diarize" in str(e.value)

    def test_download_failure_is_actionable(self, tmp_path):
        """The message must say what failed and where to read more."""
        import requests

        with patch("requests.get", side_effect=requests.ConnectionError("dns")):
            with pytest.raises(DiarizationError) as e:
                diarize._download("https://example.invalid/m.onnx", tmp_path / "m.onnx")
        message = str(e.value)
        assert "Could not download" in message
        assert diarize.DOCS_URL in message
        assert not (tmp_path / "m.onnx").exists()

    @pytest.mark.parametrize("status", [404, 503, 618])
    def test_non_2xx_status_is_a_failed_download(self, tmp_path, status):
        """GitHub's 618 (jwt:expired) passed raise_for_status and saved the
        error page as the model archive."""
        response = MagicMock()
        response.status_code = status
        response.iter_content.return_value = [b"<html>error</html>"]
        response.__enter__.return_value = response
        target = tmp_path / "m.onnx"
        url = "https://example.invalid/m.onnx"
        with patch("requests.get", return_value=response):
            with pytest.raises(DiarizationError) as e:
                diarize._download(url, target)
        message = str(e.value)
        assert url in message
        assert str(status) in message
        assert diarize.DOCS_URL in message
        assert not target.exists()
        assert not target.with_suffix(".onnx.part").exists()

    def test_partial_download_is_not_left_behind(self, tmp_path):
        """An interrupted download must not look like a finished one."""
        import requests

        target = tmp_path / "m.onnx"
        with patch("requests.get", side_effect=requests.Timeout("slow")):
            with pytest.raises(DiarizationError):
                diarize._download("https://example.invalid/m.onnx", target)
        assert not target.exists()
        assert not target.with_suffix(".onnx.part").exists()


class TestArchiveSafety:
    def test_refuses_to_extract_outside_the_target(self, tmp_path):
        """A crafted archive must not write outside the model directory."""
        archive = tmp_path / "evil.tar"
        payload = tmp_path / "payload"
        payload.write_text("x", encoding="utf-8")
        with tarfile.open(archive, "w") as tar:
            tar.add(payload, arcname="../escaped.txt")

        with pytest.raises(DiarizationError, match="escapes the destination"):
            diarize._unpack_models(archive, tmp_path / "models")
        assert not (tmp_path / "escaped.txt").exists()

    def test_refuses_a_special_file_member(self, tmp_path):
        """A device or FIFO member is refused rather than silently skipped."""
        archive = tmp_path / "evil.tar"
        with tarfile.open(archive, "w") as tar:
            node = tarfile.TarInfo("models/fifo")
            node.type = tarfile.FIFOTYPE
            tar.addfile(node)

        with pytest.raises(DiarizationError, match="device or special file"):
            diarize._unpack_models(archive, tmp_path / "models")


#: What glibc's loader says when the Linux binary's sherpa-onnx cannot find the
#: system ALSA library (captured from a real import).
_NO_ALSA = "libasound.so.2: cannot open shared object file: No such file or directory"


def _broken_engine(root: Path, message: str) -> Path:
    """A sherpa_onnx package whose import fails the way a native load does."""
    package = root / "sherpa_onnx"
    package.mkdir()
    (package / "__init__.py").write_text(
        f"raise ImportError({message!r})\n", encoding="utf-8"
    )
    return root


class TestMissingSystemAlsa:
    """The Linux binary ships no ALSA; a host without it must be told the fix."""

    @pytest.fixture
    def no_alsa(self, tmp_path, monkeypatch):
        monkeypatch.delitem(sys.modules, "sherpa_onnx", raising=False)
        monkeypatch.syspath_prepend(str(_broken_engine(tmp_path, _NO_ALSA)))
        return tmp_path

    def test_names_the_library_and_both_package_managers(self, no_alsa):
        with pytest.raises(DiarizationError) as e:
            diarize.load_engine()
        message = str(e.value)
        assert _NO_ALSA in message
        for part in (
            "sudo apt install libasound2",
            "libasound2t64",
            "sudo dnf install alsa-lib",
            diarize.DOCS_URL,
        ):
            assert part in message, part
        assert isinstance(e.value.__cause__, ImportError)

    def test_message_is_one_line(self, no_alsa):
        """diarize_in_child reports only the child's last stderr line."""
        with pytest.raises(DiarizationError) as e:
            diarize.load_engine()
        assert "\n" not in str(e.value)

    def test_diarize_raises_it_before_reading_audio(self, no_alsa):
        with pytest.raises(DiarizationError, match="libasound2"):
            diarize.diarize(no_alsa / "never-read.wav")

    def test_other_import_failures_do_not_blame_alsa(self, tmp_path, monkeypatch):
        monkeypatch.delitem(sys.modules, "sherpa_onnx", raising=False)
        monkeypatch.syspath_prepend(
            str(_broken_engine(tmp_path, "libonnxruntime.so: undefined symbol"))
        )
        with pytest.raises(DiarizationError) as e:
            diarize.load_engine()
        assert "sherpa-onnx" in str(e.value)
        assert "alsa" not in str(e.value).lower()

    def test_a_frozen_build_checks_before_downloading_models(self, monkeypatch):
        monkeypatch.setattr(diarize.sys, "frozen", True, raising=False)
        monkeypatch.setattr(diarize, "_ensure_package", lambda _say: None)
        monkeypatch.setattr(
            diarize, "load_engine", MagicMock(side_effect=DiarizationError("no alsa"))
        )
        models = MagicMock()
        monkeypatch.setattr(diarize, "_ensure_models", models)
        with pytest.raises(DiarizationError, match="no alsa"):
            diarize.ensure_ready()
        models.assert_not_called()

    def test_a_source_install_does_not_import_the_engine_to_set_up(self, monkeypatch):
        """The pip wheel brings its own ALSA, and the server must stay lean."""
        monkeypatch.delattr(diarize.sys, "frozen", raising=False)
        monkeypatch.setattr(diarize, "_ensure_package", lambda _say: None)
        monkeypatch.setattr(diarize, "_ensure_models", lambda _say: None)
        engine = MagicMock()
        monkeypatch.setattr(diarize, "load_engine", engine)
        diarize.ensure_ready()
        engine.assert_not_called()

    def test_the_hint_survives_the_child_process(self, no_alsa, monkeypatch):
        """End to end through a real child, as the UI server runs it."""
        monkeypatch.setenv("PYTHONPATH", str(no_alsa))
        with pytest.raises(DiarizationError) as e:
            diarize.diarize_in_child(no_alsa / "never-read.wav")
        message = str(e.value)
        assert "libasound.so.2" in message
        assert "sudo dnf install alsa-lib" in message
