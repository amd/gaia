# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Freeze the GAIA core (``gaia.cli:main``) into the one-dir ``gaia`` executable
the desktop app ships, so a user's PC never installs a Python package.

It holds what ``pip install amd-gaia[ui,mcp,talk,notify,slack,computer]``
installs: the CLI, the Agent UI backend (FastAPI, RAG indexing, connectors), the
daemon, ``gaia init``, the ``gaia mcp`` servers, ``gaia talk``'s audio I/O, the
scheduler's Windows notifications, the ``gaia slack`` adapter and computer use's
Windows providers. It leaves out the flagship agent, which runs as its own hub
binary, so ``gaia eval agent``, which runs that agent in-process, works only
from source.

Usage (from a venv with those extras and pyinstaller installed, after
``npm ci && npm run build`` in ``src/gaia/apps/webui``)::

    python installer/core/freeze.py

Output: ``installer/core/dist/gaia/gaia[.exe]`` plus its ``_internal`` folder.

Design notes:
- One-dir, not one-file: the CLI and the daemon start often, and a one-file
  build unpacks itself to a temp folder, scanned by antivirus, on every start.
- Every ``gaia`` submodule is collected. The CLI imports most commands inside
  functions and the connectors, tool mixins and providers by name, so the
  analyzer alone would ship a build that fails on the first command it missed.
- GAIA relaunches itself as ``sys.executable -m <module>``, which
  ``gaia.frozen.dispatch`` handles in the frozen app; those modules are
  collected like the rest.
- The ML stack (torch, transformers, ...) is excluded, as in the agent's freeze:
  every model runs in Lemonade, over HTTP.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
SRC = REPO_ROOT / "src"
ENTRY = HERE / "entry.py"
NAME = "gaia"
AGENT_PACKAGING = REPO_ROOT / "hub" / "agents" / "gaia" / "python" / "packaging"
#: Runtime hook: caps OpenBLAS's pool before the entry script can load numpy.
BLAS_THREADS_HOOK = SRC / "gaia" / "blas_threads.py"

sys.path.insert(0, str(SRC))
from gaia.utils import tiktoken_bundle  # noqa: E402

#: Third-party licence notices for the libraries the executable bundles.
NOTICES = [
    (REPO_ROOT / "THIRD_PARTY_NOTICES.md", "."),
    (REPO_ROOT / "licenses", "licenses"),
]
#: The built Agent UI. ``gaia chat --ui`` serves it from beside ``gaia/ui``, for a
#: browser, a phone over the tunnel, and the installer journeys' Playwright run.
WEBUI_DIST = SRC / "gaia" / "apps" / "webui" / "dist"

#: Package data a source checkout reads beside the modules. ``version.py`` too:
#: the daemon records its path, and other clients read the version from it.
PACKAGE_DATA = [
    (SRC / "gaia" / "version.py", "gaia"),
    (SRC / "gaia" / "harness_modes.json", "gaia"),
    (SRC / "gaia" / "ui" / "csp.json", "gaia/ui"),
    (SRC / "gaia" / "ui" / "release_highlights.json", "gaia/ui"),
    (SRC / "gaia" / "img", "gaia/img"),
    (SRC / "gaia" / "mcp" / "mcp.json", "gaia/mcp"),
    (SRC / "gaia" / "mcp" / "n8n.json", "gaia/mcp"),
    (WEBUI_DIST, "gaia/apps/webui/dist"),
    (
        WEBUI_DIST.parent / "src" / "assets" / "gaia-eyes.png",
        "gaia/apps/webui/src/assets",
    ),
]

#: Never in the frozen core: the hub agents, which run as their own binaries
#: through the daemon. The chat paths relay to them when they can't be imported.
NOT_SHIPPED = ["gaiapy"]

#: The amd-gaia extras the freeze environment installs. A frozen app has no pip,
#: so a command whose extra is missing here can never run for an installer user.
FREEZE_EXTRAS = ("ui", "mcp", "talk", "notify", "slack", "computer")

# reportlab: the pdf skills' scripts need it, and no gaia module imports it.
COLLECT_SUBMODULES = ["uvicorn", "keyring", "pydantic", "reportlab"]
#: Collected without the subpackages listed. ``mcp.cli`` exits the import when
#: its optional typer is missing, which kills a plain --collect-submodules.
FILTERED_SUBMODULES = {"mcp": ("mcp.cli",)}
COLLECT_ALL: list[str] = []
COPY_METADATA = ["amd-gaia", "keyring"]
HIDDEN_IMPORTS = [tiktoken_bundle.PLUGIN_MODULE]
if sys.platform == "win32":
    # plyer picks its platform module by name at runtime.
    HIDDEN_IMPORTS.append("plyer.platforms.win.notification")

#: Computer use on Windows (the ``[computer]`` extra), imported inside functions.
#: winrt is a namespace package of native extensions, so it is collected whole.
WINDOWS_COMPUTER_COLLECT_SUBMODULES = ["comtypes", "pycaw"]
WINDOWS_COMPUTER_COLLECT_ALL = ["winrt"]
WINDOWS_COMPUTER_REQUIRED = [
    "comtypes",
    "pycaw",
    "winrt.windows.media.control",
    "winrt.windows.media.ocr",
    "winrt.windows.graphics.imaging",
]
#: Type libraries the providers load with ``comtypes.client.GetModule``, and the
#: wrapper module each generates. A frozen app cannot write ``comtypes.gen``, so
#: the build generates them first and bundles them; a test fails when a provider
#: loads one that is not listed here.
COMTYPES_TYPELIBS = {
    "UIAutomationCore.dll": "comtypes.gen.UIAutomationClient",
    "oleacc.dll": "comtypes.gen.Accessibility",
}

#: Imported only inside functions, so a missing one would still build.
REQUIRED_MODULES = [
    "fastapi",
    "pypdf",
    "pypdfium2",
    "sounddevice",
    "plyer",
    "mcp",
    "slack_sdk",
]


def _load_agent_freeze():
    """The agent's freeze script, by path: this script is ``freeze`` too."""
    spec = importlib.util.spec_from_file_location(
        "gaia_agent_freeze", AGENT_PACKAGING / "freeze.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# One list for both builds, so a (L)GPL module excluded from one can't ship in
# the other. The ML stack is out too: no GAIA path runs it in-process.
_agent_freeze = _load_agent_freeze()
GPL_EXCLUDES = _agent_freeze.GPL_EXCLUDES
LGPL_EXCLUDES = _agent_freeze.LGPL_EXCLUDES
EXCLUDES = [
    *_agent_freeze.ML_EXCLUDES,
    "mcp.cli",
    *GPL_EXCLUDES,
    *LGPL_EXCLUDES,
    *NOT_SHIPPED,
]


def is_excluded(name: str) -> bool:
    """True when *name* is, or sits under, a module in :data:`EXCLUDES`."""
    return any(name == ex or name.startswith(ex + ".") for ex in EXCLUDES)


def _verify_freeze_env() -> None:
    """Fail the build when something the executable must carry is not installed.

    PyInstaller turns a missing collect target into a warning and ships an
    executable without it, and a frozen app has no interpreter to add it later.
    """
    missing = [
        mod
        for mod in COLLECT_SUBMODULES
        + COLLECT_ALL
        + REQUIRED_MODULES
        + windows_computer_required()
        if _find_spec(mod) is None
    ]
    if missing:
        raise SystemExit(
            "freeze: refusing to build -- these modules must be in the executable "
            f"but are not installed: {', '.join(missing)}.\n"
            f"Install the core with its extras ({install_command()}) into the "
            "freeze environment and re-run."
        )
    if not (WEBUI_DIST / "index.html").is_file():
        raise SystemExit(
            f"freeze: refusing to build -- no Agent UI build at {WEBUI_DIST}.\n"
            "Without it `gaia chat --ui` serves only a placeholder page. Build it "
            "first: cd src/gaia/apps/webui && npm ci && npm run build"
        )
    origin = Path(importlib.util.find_spec("gaia").origin).resolve()
    if SRC.resolve() not in origin.parents:
        raise SystemExit(
            f"freeze: `gaia` imports from {origin.parent}, not {SRC / 'gaia'}.\n"
            "The executable would carry another checkout's code. Install this "
            f"checkout ({install_command()}) into the freeze environment."
        )


LOCK = "installer/core/requirements-freeze.txt"


def install_command() -> str:
    """How to set up the freeze environment, as build_core.yml runs it."""
    return (
        f"uv pip install --require-hashes -r {LOCK} && "
        "uv pip install --no-deps --no-build-isolation -e ."
    )


def _find_spec(name: str):
    """``find_spec``, None when a parent package of *name* is itself missing."""
    try:
        return importlib.util.find_spec(name)
    except ModuleNotFoundError:
        return None


def windows_computer_collect() -> tuple[list[str], list[str]]:
    """``(collect_submodules, collect_all)`` for computer use on this build OS."""
    if sys.platform != "win32":
        return [], []
    return list(WINDOWS_COMPUTER_COLLECT_SUBMODULES), list(WINDOWS_COMPUTER_COLLECT_ALL)


def windows_computer_required() -> list[str]:
    """Modules computer use cannot run without on this build OS."""
    return list(WINDOWS_COMPUTER_REQUIRED) if sys.platform == "win32" else []


def pregenerate_comtypes_wrappers(get_module=None) -> list[str]:
    """Generate every :data:`COMTYPES_TYPELIBS` wrapper now; return their modules.

    Runs in the build environment, which can write ``comtypes.gen``; the frozen
    app then imports the bundled wrappers instead of generating them.
    """
    if sys.platform != "win32":
        return []
    if get_module is None:
        import comtypes.client

        get_module = comtypes.client.GetModule
    modules = []
    for typelib, module in COMTYPES_TYPELIBS.items():
        generated = get_module(typelib)
        if generated.__name__ != module:
            raise SystemExit(
                f"freeze: comtypes generated {generated.__name__} for {typelib}, "
                f"not {module}. Update COMTYPES_TYPELIBS in {Path(__file__).name}."
            )
        modules.append(module)
    return modules


def filtered_submodules(collect=None) -> list[str]:
    """:data:`FILTERED_SUBMODULES`, never importing a skipped subpackage."""
    if collect is None:
        from PyInstaller.utils.hooks import collect_submodules as collect
    names = []
    for package, skipped in FILTERED_SUBMODULES.items():
        names += collect(
            package,
            filter=lambda name, skipped=skipped: not any(
                name == s or name.startswith(s + ".") for s in skipped
            ),
        )
    return names


def gaia_hidden_imports() -> list[str]:
    """Every ``gaia`` module except :data:`NOT_SHIPPED`, from the source tree."""
    names = []
    for root, dirs, files in os.walk(SRC / "gaia"):
        # Only packages: the webui and example apps also hold node tooling.
        dirs[:] = sorted(d for d in dirs if (Path(root) / d / "__init__.py").is_file())
        package = ".".join(Path(root).relative_to(SRC).parts)
        for file in sorted(files):
            if not file.endswith(".py"):
                continue
            stem = file[: -len(".py")]
            name = package if stem == "__init__" else f"{package}.{stem}"
            if not is_excluded(name):
                names.append(name)
    return names


def build(clean: bool = True) -> Path:
    import PyInstaller.__main__

    _verify_freeze_env()
    work = HERE / "build"
    dist = HERE / "dist"
    if clean:
        for d in (work, dist):
            if d.exists():
                shutil.rmtree(d)
    add_data = [*NOTICES, *PACKAGE_DATA]
    for source, _ in add_data:
        if not source.exists():
            raise SystemExit(f"freeze: required bundle data is missing: {source}")
    tiktoken_cache = tiktoken_bundle.stage_cache(work / tiktoken_bundle.BUNDLE_DIR)
    add_data.append((tiktoken_cache, tiktoken_bundle.BUNDLE_DIR))

    args = [
        str(ENTRY),
        "--name",
        NAME,
        "--console",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--distpath",
        str(dist),
        "--workpath",
        str(work),
        "--specpath",
        str(HERE),
        "--paths",
        str(SRC),
    ]
    # Before collecting comtypes, so the generated wrappers are in it.
    comtypes_wrappers = pregenerate_comtypes_wrappers()
    computer_submodules, computer_all = windows_computer_collect()
    for mod in COLLECT_SUBMODULES + computer_submodules:
        args += ["--collect-submodules", mod]
    for mod in COLLECT_ALL + computer_all:
        args += ["--collect-all", mod]
    hidden = (
        HIDDEN_IMPORTS
        + comtypes_wrappers
        + filtered_submodules()
        + gaia_hidden_imports()
    )
    for mod in sorted(set(hidden)):
        args += ["--hidden-import", mod]
    for distribution in COPY_METADATA:
        args += ["--copy-metadata", distribution]
    for source, dest in add_data:
        args += ["--add-data", f"{source}{os.pathsep}{dest}"]
    for mod in EXCLUDES:
        args += ["--exclude-module", mod]
    args += ["--runtime-hook", str(BLAS_THREADS_HOOK)]
    if sys.platform.startswith("linux"):
        args += ["--runtime-hook", str(AGENT_PACKAGING / "rthook_linux_ca.py")]

    started = time.time()
    PyInstaller.__main__.run(args)
    exe = dist / NAME / (NAME + (".exe" if sys.platform == "win32" else ""))
    if not exe.is_file():
        raise SystemExit(f"freeze: PyInstaller finished but {exe} is missing.")
    size = sum(p.stat().st_size for p in (dist / NAME).rglob("*") if p.is_file())
    print(f"\nBuilt {exe} in {time.time() - started:.0f}s, {size / 1e6:.0f} MB on disk")
    return exe


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.parse_args(argv)
    build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
