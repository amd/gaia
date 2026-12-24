# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Guards for gaia.agents.install_hints (#2240).

Every "agent X is not installed" message in the codebase used to recommend
`pip install gaia-agent-<id>` and `pip install "amd-gaia[agents]"` -- both
fail on a clean environment because the gaia-agent-* wheels aren't published
to PyPI yet. These tests pin the replacement contract: the generated message
must never recommend either broken command, and the source-install command it
does recommend must reference a directory that actually exists on disk.
"""

import importlib.metadata
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from gaia.agents import install_hints
from gaia.agents.install_hints import (
    _AGENT_SOURCE_SUBDIRS,
    agent_import_error_message,
    agent_not_installed_message,
    source_install_command,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENTS_DIR = REPO_ROOT / "hub" / "agents"


FLAGSHIP_SPEC = (
    "gaia-agent-gaia @ git+https://github.com/amd/gaia.git"
    f"@{install_hints._core_release_tag(importlib.metadata.version('amd-gaia'))}"
    "#subdirectory=hub/agents/gaia/python"
)


@pytest.fixture
def stock_venv(monkeypatch):
    """`python -m venv`: pip importable, no uv anywhere (#2358)."""
    monkeypatch.setattr(install_hints, "_pip_available", lambda: True)
    monkeypatch.setattr(install_hints.shutil, "which", lambda _name: None)


@pytest.fixture
def installer_venv(monkeypatch):
    """The GAIA installer's `uv venv`: no pip, uv on PATH, never activated."""
    monkeypatch.setattr(install_hints, "_pip_available", lambda: False)
    monkeypatch.setattr(
        install_hints.shutil,
        "which",
        lambda name: "/home/u/.local/bin/uv" if name == "uv" else None,
    )


@pytest.fixture
def no_installer(monkeypatch, tmp_path):
    """No pip in the interpreter and no uv binary anywhere."""
    monkeypatch.setattr(install_hints, "_pip_available", lambda: False)
    monkeypatch.setattr(install_hints.shutil, "which", lambda _name: None)
    monkeypatch.setattr(install_hints.Path, "home", lambda: tmp_path)


class TestResolvePipFrontend:
    def test_pip_equipped_venv_uses_its_own_pip(self, stock_venv):
        frontend = install_hints.resolve_pip_frontend()
        assert frontend.argv == (sys.executable, "-m", "pip", "install")

    def test_pipless_uv_venv_targets_this_interpreter_explicitly(self, installer_venv):
        """A bare `uv pip install` finds no venv (none is activated) and
        `python -m pip` does not exist, so the only valid form names the
        interpreter with --python."""
        frontend = install_hints.resolve_pip_frontend()
        assert frontend.argv == (
            "/home/u/.local/bin/uv",
            "pip",
            "install",
            "--python",
            sys.executable,
        )
        assert frontend.display[0] == "uv"
        assert frontend.display[1:] == frontend.argv[1:]

    def test_uv_off_path_is_found_where_its_installer_puts_it(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(install_hints, "_pip_available", lambda: False)
        monkeypatch.setattr(install_hints.shutil, "which", lambda _name: None)
        monkeypatch.setattr(install_hints.Path, "home", lambda: tmp_path)
        exe = "uv.exe" if sys.platform == "win32" else "uv"
        uv = tmp_path / ".local" / "bin" / exe
        uv.parent.mkdir(parents=True)
        uv.write_text("")

        frontend = install_hints.resolve_pip_frontend()
        assert frontend.argv[0] == str(uv)
        assert frontend.display[0] == str(uv), "off PATH, so `uv` alone won't run"
        assert frontend.argv[1:] == ("pip", "install", "--python", sys.executable)

    def test_no_installer_raises_with_a_remedy(self, no_installer):
        with pytest.raises(install_hints.PackageInstallerUnavailableError) as exc:
            install_hints.resolve_pip_frontend()
        message = str(exc.value)
        assert sys.executable in message
        assert "docs.astral.sh/uv" in message
        assert "ensurepip" in message


@pytest.fixture
def frozen_build(monkeypatch, stock_venv):
    """A PyInstaller binary: sys.executable is the app, even with uv on PATH."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "C:\\GAIA\\gaia-agent.exe")


class TestFrozenBuild:
    """Every install hint named the binary as a Python to run pip with."""

    def test_resolve_pip_frontend_refuses(self, frozen_build):
        with pytest.raises(install_hints.PackageInstallerUnavailableError) as exc:
            install_hints.resolve_pip_frontend()
        assert str(exc.value) == install_hints.FROZEN_NO_INSTALL

    def test_pip_install_hint_names_no_command(self, frozen_build):
        hint = install_hints.pip_install_hint("psutil")
        assert hint == install_hints.FROZEN_NO_INSTALL
        assert "gaia-agent.exe" not in hint
        assert "/docs/" in hint

    def test_missing_package_hint_says_it_is_not_bundled(self, frozen_build):
        hint = install_hints.missing_package_hint("pyperclip")
        assert hint.startswith("pyperclip isn't bundled in this GAIA build.")
        assert "pip install" not in hint

    def test_missing_package_hint_from_source_gives_the_command(self, stock_venv):
        assert install_hints.missing_package_hint("pyperclip") == (
            f"Install with: {sys.executable} -m pip install pyperclip"
        )

    def test_missing_extra_hint_says_it_is_not_bundled(self, frozen_build):
        hint = install_hints.missing_extra_hint("rag")
        assert hint.startswith("GAIA[rag] isn't bundled in this GAIA build.")
        assert "pip install" not in hint
        assert "gaia-agent.exe" not in hint

    def test_missing_extra_hint_from_source_gives_the_command(
        self, stock_venv, monkeypatch
    ):
        monkeypatch.setattr(
            install_hints, "gaia_extras_install_args", lambda e: ["amd-gaia[rag]"]
        )
        assert install_hints.missing_extra_hint("rag") == (
            f'Install with: {sys.executable} -m pip install "amd-gaia[rag]"'
        )


class TestFormatCommand:
    def test_quotes_shell_meaningful_args_only(self):
        assert (
            install_hints.format_command(["uv", "pip", "install", "amd-gaia[ui]"])
            == 'uv pip install "amd-gaia[ui]"'
        )
        assert install_hints.format_command(["a b"]) == '"a b"'


class _FakeDist:
    def __init__(self, direct_url):
        self._direct_url = direct_url

    def read_text(self, name):
        assert name == "direct_url.json"
        return self._direct_url

    def locate_file(self, _path):
        return "/site-packages"


class TestGaiaExtrasInstallArgs:
    def _use(self, monkeypatch, direct_url):
        monkeypatch.setattr(
            install_hints.importlib.metadata,
            "distribution",
            lambda _name: _FakeDist(direct_url),
        )

    def test_wheel_install_asks_the_index(self, monkeypatch):
        self._use(monkeypatch, None)
        assert install_hints.gaia_extras_install_args(["rag"]) == ["amd-gaia[rag]"]

    def test_editable_checkout_reinstalls_itself(self, monkeypatch, tmp_path):
        self._use(
            monkeypatch,
            json.dumps({"url": tmp_path.as_uri(), "dir_info": {"editable": True}}),
        )
        assert install_hints.gaia_extras_install_args(["rag", "ui"]) == [
            "-e",
            f"{tmp_path}[rag,ui]",
        ]

    def test_non_editable_local_install_asks_the_index(self, monkeypatch, tmp_path):
        self._use(monkeypatch, json.dumps({"url": tmp_path.as_uri(), "dir_info": {}}))
        assert install_hints.gaia_extras_install_args(["ui"]) == ["amd-gaia[ui]"]

    def test_corrupt_install_record_is_loud(self, monkeypatch):
        self._use(monkeypatch, "{not json")
        with pytest.raises(RuntimeError, match="Reinstall GAIA"):
            install_hints.gaia_extras_install_args(["rag"])


class TestSourceInstallCommand:
    def test_stock_venv_gets_python_m_pip(self, stock_venv):
        """#2358: a stock `python -m venv` has no uv, so the hint must not
        require one."""
        cmd = source_install_command("gaia-agent-gaia")
        assert cmd.startswith(f"{sys.executable} -m pip install ")
        assert f'"{FLAGSHIP_SPEC}"' in cmd

    def test_installer_venv_gets_uv_with_python_flag(self, installer_venv):
        """`python -m pip` fails with "No module named pip" on the installer's
        venv; the hint must be the uv form pinned to this interpreter."""
        cmd = source_install_command("gaia-agent-gaia")
        assert cmd.startswith("uv pip install --python ")
        assert sys.executable in cmd
        assert cmd.endswith(f'"{FLAGSHIP_SPEC}"')
        assert "-m pip" not in cmd

    def test_no_installer_says_to_install_uv_first(self, no_installer):
        cmd = source_install_command("gaia-agent-gaia")
        assert cmd.startswith("install uv (")
        assert "then run: uv pip install --python" in cmd
        assert f'"{FLAGSHIP_SPEC}"' in cmd

    def test_unknown_wheel_raises(self):
        with pytest.raises(KeyError):
            source_install_command("gaia-agent-does-not-exist")

    @pytest.mark.parametrize("wheel", sorted(_AGENT_SOURCE_SUBDIRS))
    def test_every_registered_subdir_exists_on_disk(self, wheel):
        """Guards against the map drifting from hub/agents/<id>/python (#2240)."""
        subdir = _AGENT_SOURCE_SUBDIRS[wheel]
        assert (AGENTS_DIR / subdir / "python").is_dir(), (
            f"{wheel} maps to hub/agents/{subdir}/python, which doesn't "
            "exist -- update _AGENT_SOURCE_SUBDIRS in install_hints.py."
        )


class TestAgentNotInstalledMessage:
    def test_never_recommends_the_broken_pip_commands(self):
        """Regression guard: neither broken install path appears (#2240)."""
        message = agent_not_installed_message(
            "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert "pip install gaia-agent-gaia`" not in message
        assert "amd-gaia[agents]" not in message

    def test_includes_working_source_install_command(self):
        message = agent_not_installed_message(
            "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert source_install_command("gaia-agent-gaia") in message

    def test_references_tracking_issue(self):
        message = agent_not_installed_message(
            "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert "github.com/amd/gaia/issues/2240" in message

    def test_next_step_is_appended(self):
        message = agent_not_installed_message(
            "The GAIA agent is not installed",
            "gaia-agent-gaia",
            next_step="Then re-run `gaia chat`.",
        )
        assert message.endswith("Then re-run `gaia chat`.")

    def test_no_next_step_has_no_trailing_space(self):
        message = agent_not_installed_message(
            "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert not message.endswith(" ")


class TestSourceInstallRef:
    """The command must name a tag that exists for the installed core."""

    @pytest.mark.parametrize(
        "installed, ref",
        [
            ("0.25.0", "@v0.25.0"),
            ("0.15.4.1", "@v0.15.4.1"),
            ("0.25.0rc1", "@v0.25.0-rc1"),
            ("0.25.0rc12", "@v0.25.0-rc12"),
            ("0.25.0.dev3+g1a2b3c4", ""),
            (None, ""),
        ],
    )
    def test_ref_matches_the_release_tag(self, monkeypatch, installed, ref):
        monkeypatch.setattr(install_hints, "_installed_version", lambda _pkg: installed)
        command = source_install_command("gaia-agent-gaia")
        assert f"gaia.git{ref}#subdirectory=hub/agents/gaia/python" in command

    def test_rc_tag_agrees_with_the_release_tooling(self):
        spec = importlib.util.spec_from_file_location(
            "release_tag", REPO_ROOT / "util" / "release_tag.py"
        )
        release_tag = importlib.util.module_from_spec(spec)
        sys.modules["release_tag"] = release_tag  # dataclasses resolve it by name
        try:
            spec.loader.exec_module(release_tag)
            released = release_tag.parse_tag("v0.25.0-rc2").pep440_version
        finally:
            del sys.modules["release_tag"]
        assert install_hints._core_release_tag(released) == "v0.25.0-rc2"


class TestAgentImportErrorMessage:
    def test_missing_top_level_module_name_reports_not_installed(self):
        # No CI environment can produce this for real -- gaia-agent-gaia is
        # installed for the wheel's own tests. CPython assigns ImportError.name
        # exactly this way at raise time, so the constructed object is the
        # identical shape the real import machinery produces.
        error = ModuleNotFoundError("No module named 'gaiapy'")
        error.name = "gaiapy"
        message = agent_import_error_message(
            error, "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert "is not installed" in message

    def test_version_skew_reports_failed_import_not_missing(self):
        """An ImportError raised *inside* the installed wheel must not be
        declared "not installed" (the old misdiagnosis) -- report the real
        error and both package versions. Produced via a real failed import of
        a symbol the core doesn't export, the exact shape of the 0.24.1 +
        agent-wheel@main failure."""
        try:
            from gaia.config import _symbol_not_exported_by_core  # noqa: F401

            pytest.fail("import of an unexported symbol should fail")
        except ImportError as exc:
            error = exc
        message = agent_import_error_message(
            error, "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert "is not installed" not in message
        assert "is installed, but it could not be imported" in message
        assert "_symbol_not_exported_by_core" in message
        assert "Detected versions:" in message
        assert "amd-gaia" in message
        assert (
            source_install_command("gaia-agent-gaia", force_reinstall=True) in message
        )
        assert "--force-reinstall" in message
        assert "--no-deps" in message

    def test_missing_transitive_dependency_reports_failed_import(self):
        # Real ModuleNotFoundError from importing a module that will never
        # exist -- a wheel missing a transitive dep raises exactly this.
        try:
            import _gaia_missing_transitive_dep  # noqa: F401

            pytest.fail("import of a missing module should fail")
        except ModuleNotFoundError as exc:
            error = exc
        assert error.name == "_gaia_missing_transitive_dep"
        message = agent_import_error_message(
            error, "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert "is installed, but it could not be imported" in message
        assert "_gaia_missing_transitive_dep" in message

    def test_gaia_agent_gaia_missing_top_level_reports_not_installed(self):
        """gaia-agent-gaia's top-level package is gaiapy (not gaia_agent_gaia).
        A ModuleNotFoundError for gaiapy must be treated as 'not installed'."""
        error = ModuleNotFoundError("No module named 'gaiapy'")
        error.name = "gaiapy"
        message = agent_import_error_message(
            error, "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert "is not installed" in message
        assert source_install_command("gaia-agent-gaia") in message
        assert "--no-deps" not in message

    def test_the_flagship_no_longer_treats_the_chat_package_as_its_own(self):
        """ChatAgent moved into gaia-agent-gaia (#6099): a missing
        gaia_agent_chat is some other package's broken import, not the
        flagship being absent."""
        error = ModuleNotFoundError("No module named 'gaia_agent_chat'")
        error.name = "gaia_agent_chat"
        message = agent_import_error_message(
            error, "The GAIA agent is not installed", "gaia-agent-gaia"
        )
        assert "is installed, but it could not be imported" in message
        assert "gaia_agent_chat" in message


#: Platform conditions that are true and false on the machine running the tests.
HERE = f'sys_platform == "{sys.platform}"'
ELSEWHERE = 'sys_platform == "no-such-os"'


class TestGaiaExtraRequirements:
    """Adding extras installs their requirements, never GAIA itself."""

    DECLARED = [
        'pywin32; sys_platform == "win32"',
        "requests>=2",
        'faiss-cpu>=1.7.0; extra == "rag"',
        "pypdf; extra == 'rag'",
        'fastapi; extra == "ui"',
        'pypdf; extra == "ui"',
    ]

    def _declare(self, monkeypatch, declared):
        monkeypatch.setattr(
            install_hints.importlib.metadata, "requires", lambda _name: declared
        )

    def test_only_the_extras_requirements_are_returned(self, monkeypatch):
        self._declare(monkeypatch, self.DECLARED)
        assert install_hints.gaia_extra_requirements(["rag", "ui"]) == [
            "faiss-cpu>=1.7.0",
            "pypdf",
            "fastapi",
        ]

    def test_gaia_itself_is_never_reinstalled(self, monkeypatch):
        self._declare(monkeypatch, self.DECLARED)
        args = install_hints.gaia_extra_requirements(["rag"])
        assert not any("amd-gaia" in a or a == "-e" for a in args)

    def test_an_unknown_extra_is_loud(self, monkeypatch):
        self._declare(monkeypatch, self.DECLARED)
        with pytest.raises(RuntimeError, match="no extra"):
            install_hints.gaia_extra_requirements(["nope"])

    def test_a_true_platform_condition_is_installed(self, monkeypatch):
        self._declare(monkeypatch, [f'x>=1; {HERE} and extra == "computer"'])
        assert install_hints.gaia_extra_requirements(["computer"]) == ["x>=1"]

    def test_a_false_platform_condition_installs_nothing(self, monkeypatch):
        """An extra that exists but needs nothing on this OS is not an error."""
        self._declare(monkeypatch, [f'x>=1; {ELSEWHERE} and extra == "computer"'])
        assert install_hints.gaia_extra_requirements(["computer"]) == []

    def test_only_the_requirements_for_this_platform_are_returned(self, monkeypatch):
        self._declare(
            monkeypatch,
            self.DECLARED
            + [
                f'here; extra == "computer" and {HERE}',
                f'elsewhere; extra == "computer" and {ELSEWHERE}',
                'everywhere; extra == "computer"',
            ],
        )
        assert install_hints.gaia_extra_requirements(["computer", "ui"]) == [
            "fastapi",
            "pypdf",
            "here",
            "everywhere",
        ]

    def test_a_requirement_shared_by_two_extras_follows_either(self, monkeypatch):
        self._declare(monkeypatch, ['x; extra == "rag" or extra == "ui"'])
        assert install_hints.gaia_extra_requirements(["ui"]) == ["x"]

    def test_an_extra_name_is_matched_as_pip_normalizes_it(self, monkeypatch):
        self._declare(monkeypatch, ['x; extra == "release-tools"'])
        assert install_hints.gaia_extra_requirements(["Release_Tools"]) == ["x"]

    @pytest.mark.parametrize(
        "line",
        [
            'x; extra == "rag" and sys_platform ==',
            'x; extra == "rag" and no_such_variable == "1"',
            'x y z; extra == "rag"',
        ],
    )
    def test_a_condition_it_cannot_evaluate_is_loud(self, monkeypatch, line):
        self._declare(monkeypatch, [line])
        with pytest.raises(RuntimeError, match="cannot evaluate"):
            install_hints.gaia_extra_requirements(["rag"])

    def test_another_extras_condition_is_not_evaluated(self, monkeypatch):
        """Adding [ui] must not trip over a marker only [computer] carries."""
        self._declare(
            monkeypatch,
            self.DECLARED
            + [
                f'comtypes>=1.4; {ELSEWHERE} and extra == "computer"',
                'broken; extra == "computer" and sys_platform ==',
            ],
        )
        assert install_hints.gaia_extra_requirements(["ui"]) == ["fastapi", "pypdf"]

    def test_gaia_not_installed_is_loud(self, monkeypatch):
        def missing(_name):
            raise install_hints.importlib.metadata.PackageNotFoundError("amd-gaia")

        monkeypatch.setattr(install_hints.importlib.metadata, "requires", missing)
        with pytest.raises(RuntimeError, match="not installed"):
            install_hints.gaia_extra_requirements(["rag"])

    def test_this_install_declares_every_init_profile_extra(self):
        from gaia.installer.init_command import INIT_PROFILES

        extras = {e for p in INIT_PROFILES.values() for e in p.get("pip_extras", [])}
        assert install_hints.gaia_extra_requirements(sorted(extras))


# ---------------------------------------------------------------------------
# Adversarial: a hint is true for the build the user is running
# ---------------------------------------------------------------------------


@pytest.fixture(params=["stock", "installer", "none"])
def any_installer(request, monkeypatch, tmp_path):
    """Every kind of source environment, to freeze on top of."""
    pip = request.param == "stock"
    uv = "/home/u/.local/bin/uv" if request.param == "installer" else None
    monkeypatch.setattr(install_hints, "_pip_available", lambda: pip)
    monkeypatch.setattr(
        install_hints.shutil, "which", lambda name: uv if name == "uv" else None
    )
    monkeypatch.setattr(install_hints.Path, "home", lambda: tmp_path)
    return request.param


@pytest.mark.parametrize("frozen_value", [True, 1, "macosx_app", "windows_exe"])
def test_a_frozen_build_never_names_an_install_command(
    any_installer, monkeypatch, frozen_value
):
    monkeypatch.setattr(sys, "frozen", frozen_value, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\GAIA\gaia-agent.exe")

    hints = [
        install_hints.pip_install_hint("psutil"),
        install_hints.missing_package_hint("pypdf", "openpyxl"),
        install_hints.missing_extra_hint("rag"),
    ]

    for hint in hints:
        assert "pip install" not in hint, hint
        assert "gaia-agent.exe" not in hint, hint
        assert "-m pip" not in hint, hint


@pytest.mark.parametrize("frozen_value", [False, 0, None, ""])
def test_a_falsy_frozen_flag_is_a_source_build(stock_venv, monkeypatch, frozen_value):
    monkeypatch.setattr(sys, "frozen", frozen_value, raising=False)

    assert install_hints.missing_package_hint("pypdf") == (
        f"Install with: {sys.executable} -m pip install pypdf"
    )


def test_a_source_build_without_pip_never_says_python_m_pip(installer_venv):
    hint = install_hints.missing_package_hint("pypdf")

    assert "-m pip" not in hint
    assert hint == f"Install with: uv pip install --python {sys.executable} pypdf"


def test_a_source_build_with_no_installer_says_to_get_uv_first(no_installer):
    hint = install_hints.missing_package_hint("pypdf")

    assert "install uv" in hint
    assert hint.endswith(f"uv pip install --python {sys.executable} pypdf")
    assert "-m pip install" not in hint


@pytest.mark.parametrize(
    "spec", ["watchdog>=2.1.0", "requests<3", "pkg; sys_platform == 'win32'"]
)
def test_a_requirement_spec_is_quoted_so_pasting_it_does_not_redirect(stock_venv, spec):
    hint = install_hints.missing_package_hint(spec)

    assert f'"{spec}"' in hint


def test_an_interpreter_path_with_spaces_is_quoted(stock_venv, monkeypatch):
    exe = r"C:\Program Files\Python313\python.exe"
    monkeypatch.setattr(sys, "executable", exe)

    assert install_hints.missing_package_hint("pypdf").startswith(
        f'Install with: "{exe}" -m pip install'
    )


def test_converted_tool_errors_follow_the_build(frozen_build):
    from gaia.agents.tools import code_index_tools, rag_tools

    for message in (
        rag_tools._rag_not_available(),
        code_index_tools._missing_deps_msg(),
    ):
        assert "isn't bundled in this GAIA build" in message
        assert "pip install" not in message


def test_converted_tool_errors_give_the_command_from_source(stock_venv, monkeypatch):
    from gaia.agents.tools import rag_tools

    monkeypatch.setattr(
        install_hints, "gaia_extras_install_args", lambda e: ["amd-gaia[rag]"]
    )

    assert f"{sys.executable} -m pip install" in rag_tools._rag_not_available()
