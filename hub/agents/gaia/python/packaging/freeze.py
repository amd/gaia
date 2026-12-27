# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Reproducible PyInstaller freeze for the GAIA flagship agent REST sidecar.

Freezes ``packaging/server.py`` into a self-contained executable that boots the
``/v1/gaia/*`` REST surface with NO Python interpreter on the target machine.

Usage (from a venv with the deps + pyinstaller installed)::

    python hub/agents/gaia/python/packaging/freeze.py            # one-dir (default)
    python hub/agents/gaia/python/packaging/freeze.py --onefile  # one-file

Output:
    one-dir:  hub/agents/gaia/python/packaging/dist/gaia-agent/gaia-agent[.exe]
    one-file: hub/agents/gaia/python/packaging/dist/gaia-agent[.exe]

Design notes / gotchas baked in (mirrors the email sidecar's freeze):
- ``uvicorn`` loads its loops/protocols/lifespan impls by string import, so its
  submodules are invisible to static analysis -> ``--collect-submodules uvicorn``.
- ``keyring`` resolves OS backends through entry points -> collect its submodules
  AND copy its metadata so the entry-point lookup succeeds in the frozen app.
- ``GaiaAgent`` subclasses ``ChatAgent`` and registers tools lazily from the
  ``full`` profile's tool groups (RAG, filesystem, scratchpad, browser,
  screenshot), so collect the agent package wholesale.
- ``gaia.connectors`` discovers providers dynamically; collect it explicitly.
- ``gaia-agent.yaml``, the agent's own ``gaiapy/skills`` and the starter
  pack (``hub/skills``) are DATA, invisible to the import analyzer ->
  ``--add-data``. All of it lands under ``gaiapy/`` and resolves relative to
  ``__file__`` at runtime (see ``gaiapy/agent.py``).
- A bundled skill's ``tools.py`` and ``scripts/`` are imported or run from that
  data at runtime, so nothing reaches their imports statically. Each one is
  added as a hidden import, and the build fails if one is not installed.
- We deliberately do NOT ``--collect-submodules gaia``: the whole core package
  pulls every agent + RAG + torch and explodes the binary. Static analysis from
  the sidecar entry pulls only the reachable core modules.
- The agent's import graph reaches ``gaia.chat.sdk``, whose static graph reaches
  the ML stack (torch, transformers, ...). All inference is Lemonade over HTTP
  and never runs in-process, so the ML stack is EXCLUDED to keep the binary lean.
  Vector search is plain numpy (``gaia.utils.vector_index``), so it needs no
  collect target.
- tiktoken finds ``cl100k_base`` through a plugin it discovers at runtime and
  downloads the encoding's data on first use -> hidden-import the plugin and
  bundle the data (``gaia.utils.tiktoken_bundle``), or every token count in the
  binary is an estimate.
- sherpa-onnx's Linux wheel vendors ALSA (LGPL). On Linux the build relinks its
  extension to the host's ``libasound.so.2`` and collects no ALSA at all
  (``system_alsa_only``), so speaker labelling needs the system library.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterator

from gaia.utils import tiktoken_bundle

HERE = Path(__file__).resolve().parent
ENTRY = HERE / "server.py"
NAME = "gaia-agent"
# Repo root: packaging/ -> python/ -> gaia/ -> agents/ -> hub/ -> <root>
REPO_ROOT = HERE.parents[4]
PKG_ROOT = REPO_ROOT / "hub" / "agents" / "gaia" / "python"
# Editable installs are invisible to PyInstaller's static analyzer, so point it
# at the source roots directly.
PATHEX = [
    PKG_ROOT,
    REPO_ROOT / "src",
]

MANIFEST_SRC = PKG_ROOT / "gaia-agent.yaml"
SKILLS_SRC = PKG_ROOT / "gaiapy" / "skills"
#: The first-party starter pack. A checkout discovers it in place; the frozen
#: binary has no hub/ tree, so it is staged beside the agent's own skills.
HUB_SKILLS_SRC = REPO_ROOT / "hub" / "skills"
#: Where both land in the binary — the root ``gaiapy.agent._SKILLS_DIR`` reads.
SKILLS_DEST = "gaiapy/skills"
#: Started by path as its own process (``gaia.browser.dev_servers.static_spec``),
#: so it ships as a file beside that module, not only as a collected one.
STATIC_SERVER = REPO_ROOT / "src" / "gaia" / "browser" / "static_server.py"
# Linux only: the bundled OpenSSL looks for CA certs where the BUILD distro keeps
# them, so point it at the host's bundle (see the hook's docstring).
LINUX_CA_HOOK = HERE / "rthook_linux_ca.py"
#: Every platform: caps OpenBLAS's pool before the entry script can load numpy.
BLAS_THREADS_HOOK = REPO_ROOT / "src" / "gaia" / "blas_threads.py"
#: Third-party licence notices for the libraries the binary bundles.
NOTICES = [
    (REPO_ROOT / "THIRD_PARTY_NOTICES.md", "."),
    (REPO_ROOT / "licenses", "licenses"),
]

# Modules PyInstaller must pull in wholesale, and the distributions whose
# metadata must travel with them. Declared once so the preflight guard below
# and the CLI args can never disagree about what has to be in the binary.
COLLECT_SUBMODULES = [
    # uvicorn: string-imported loops/protocols/lifespan.
    "uvicorn",
    # keyring: OS backend resolution via entry points.
    "keyring",
    # The agent package registers tools lazily inside functions.
    "gaiapy",
    # connector provider discovery is dynamic.
    "gaia.connectors",
    # pydantic v2 ships a compiled core; collect data to be safe.
    "pydantic",
]
# sherpa-onnx must be BUNDLED, not installed at runtime. The lazy
# pip-install path cannot work inside a frozen app: sys.executable is the
# .exe itself, not an interpreter, and a frozen app does not import from the
# system's site-packages either. Without this the shipped binary silently has
# no speaker identification while a source checkout has it — verified on a
# 46-minute meeting that produced zero speaker spans from the frozen build.
# collect-all because the wheel carries native .dll/.pyd payloads that static
# analysis cannot see. ~29 MB, Apache-2.0 (its vendored onnxruntime is MIT).
# Its Linux wheel also vendors ALSA (LGPL), which the binary does not ship:
# see system_alsa_only().
COLLECT_ALL = ["sherpa_onnx"]
# Package data the analyzer can't see and no PyInstaller hook collects. pypdfium2
# needs none: pyinstaller-hooks-contrib collects its pdfium library and data.
COLLECT_DATA: list[str] = []
# Imported behind an ``except ImportError`` guard, so PyInstaller bundles them
# only when they are installed and the binary otherwise boots without them.
# anthropic: ``--use-claude`` and ``/model``, which the TUI forwards to the binary.
REQUIRED_IMPORTS = ["anthropic"]
# Modules only ever imported by name at runtime. gaia_agent, the package's old
# name, is only an alias for gaiapy, so it has no submodules of its own to collect.
HIDDEN_IMPORTS = [tiktoken_bundle.PLUGIN_MODULE, "gaia_agent"]
# importlib.metadata version probes + entry-point agent discovery.
COPY_METADATA = ["keyring", "amd-gaia", "gaia-agent-gaia"]

# What a ``run_python`` script may import. The frozen binary is the only Python
# a user of the release has, and nothing in GAIA imports most of these, so the
# import analyzer would leave them out. Office output (.xlsx, .docx, .pptx,
# .pdf), tables and charts are what users' document and analysis tasks ask for.
SCRIPT_LIBRARIES = [
    "openpyxl",
    "xlsxwriter",
    "docx",
    "pptx",
    "reportlab",
    "pypdf",
    "pypdfium2",
    "numpy",
    "pandas",
    "matplotlib",
    "PIL",
]
# A script may import any stdlib module, not only the ones GAIA's graph reaches.
# These are GUI toolkits, dev tooling, and CPython's own test suite.
STDLIB_EXCLUDED = {
    "test",
    "idlelib",
    "tkinter",
    "turtle",
    "turtledemo",
    "lib2to3",
    "ensurepip",
    "venv",
    "pydoc_data",
    "antigravity",
    "this",
}
# Script-library submodules that pull in a GUI toolkit, a test suite, or a
# package's own PyInstaller hook (numpy._pyinstaller imports PyInstaller itself).
_UNWANTED_SUBMODULE = re.compile(
    r"\.(?:tests?|conftest|_?_pyinstaller)(?:\.|$)"
    r"|^matplotlib\.backends\.(?:.*(?:tk|qt|gtk|wx|cairo|macosx|webagg|nbagg)"
    r"|qt_editor|web_backend)",
    re.IGNORECASE,
)

# GPL code GAIA must not ship. PyInstaller's Python package is GPL-2.0 (only
# its bootloader has the distribution exception); altgraph, pefile and macholib
# arrive only as its dependencies. readline links GNU Readline and _gdbm/_dbm
# link GNU dbm (GPL-3.0) on Linux. Every stdlib importer of readline treats it
# as optional, and dbm/shelve fall back to dbm.dumb without dbm.gnu/dbm.ndbm.
# packaging/check_bundle_licenses.py fails the build if any of it ships.
GPL_EXCLUDES = [
    "PyInstaller",
    "altgraph",
    "pefile",
    "macholib",
    "readline",
    "_gdbm",
    "_dbm",
    "dbm.gnu",
    "dbm.ndbm",
]
# LGPL code reached only through a stdlib module GAIA never uses. nis (removed
# in Python 3.13) links libtirpc, whose Kerberos chain needs libkeyutils.
LGPL_EXCLUDES = [
    "nis",
]
# Heavy ML stack reached only through the lazily-imported chat/SDK graph. All
# inference goes to Lemonade over HTTP, so excluding these keeps the binary at
# ~170 MB instead of ~2 GB. pandas and matplotlib are NOT here: they are
# SCRIPT_LIBRARIES. tkinter is: no GAIA module uses it, and a bundled Tk would
# make matplotlib open windows from a headless agent.
# installer/core/freeze.py excludes all three lists from here too.
ML_EXCLUDES = [
    "torch",
    "transformers",
    "sentence_transformers",
    "tokenizers",
    "safetensors",
    "torchvision",
    "torchaudio",
    "scipy",
    "sympy",
    "tkinter",
]
EXCLUDES = [
    "gaia_reference",
    "gaiapy.export_openapi",
    "gaiapy._api_models",
    *ML_EXCLUDES,
    *GPL_EXCLUDES,
    *LGPL_EXCLUDES,
]


def is_excluded(name: str) -> bool:
    """True when *name* is, or sits under, a module in :data:`EXCLUDES`."""
    return any(name == ex or name.startswith(ex + ".") for ex in EXCLUDES)


#: The ALSA copy auditwheel vendors into sherpa-onnx's Linux wheel, renamed.
VENDORED_ALSA = re.compile(r"^libasound-[0-9a-f]+\.so\.2(?:\.\d+)*$")
#: The soname every distro's alsa-lib / libasound2 package provides.
SYSTEM_ALSA = "libasound.so.2"
#: ALSA under any name, as PyInstaller's dependency scan would find it.
_ANY_ALSA = re.compile(r"^libasound[^/\\]*$")
_SHARED = re.compile(r"\.so(?:\.\d+)*$")
#: Packages whose native code links ALSA.
ALSA_LINKED_PACKAGES = ["sherpa_onnx"]


def _find_patchelf() -> str:
    """patchelf from PATH or beside this interpreter (an unactivated venv)."""
    beside = Path(sys.executable).parent / "patchelf"
    found = shutil.which("patchelf") or (str(beside) if beside.is_file() else None)
    if not found:
        raise SystemExit(
            "freeze: patchelf is required on Linux to keep the LGPL ALSA "
            "library sherpa-onnx vendors out of the binary, and it is not "
            "installed. Run `pip install patchelf` in the freeze environment "
            "(the build_gaiapy.yml deps step does) and re-run."
        )
    return found


def _alsa_linked_libraries() -> list[Path]:
    """Every shared object inside :data:`ALSA_LINKED_PACKAGES`."""
    import importlib.util

    libraries: list[Path] = []
    for package in ALSA_LINKED_PACKAGES:
        spec = importlib.util.find_spec(package)
        for root in (spec.submodule_search_locations or []) if spec else []:
            libraries += sorted(
                p
                for p in Path(root).rglob("*")
                if p.is_file() and _SHARED.search(p.name)
            )
    return libraries


PATCHELF_TIMEOUT_S = 60


def _needed(patchelf: str, library: Path) -> list[str]:
    try:
        result = subprocess.run(
            [patchelf, "--print-needed", str(library)],
            capture_output=True,
            text=True,
            check=False,
            timeout=PATCHELF_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(f"freeze: patchelf timed out reading {library}.") from exc
    if result.returncode != 0:
        raise SystemExit(
            f"freeze: patchelf could not read {library}: "
            f"{(result.stderr or result.stdout).strip()}"
        )
    return result.stdout.split()


def point_at_system_alsa(patchelf: str, libraries: list[Path]) -> list[Path]:
    """Rewrite each library's vendored-ALSA dependency to :data:`SYSTEM_ALSA`.

    Returns the libraries it changed. Only the soname changes: the symbols
    sherpa-onnx calls (12 basic PCM functions, ALSA_0.9) exist in every alsa-lib.
    """
    changed = []
    for library in libraries:
        for name in _needed(patchelf, library):
            if not VENDORED_ALSA.match(name):
                continue
            try:
                subprocess.run(
                    [patchelf, "--replace-needed", name, SYSTEM_ALSA, str(library)],
                    check=True,
                    timeout=PATCHELF_TIMEOUT_S,
                )
            except subprocess.TimeoutExpired as exc:
                raise SystemExit(
                    f"freeze: patchelf timed out relinking {library}."
                ) from exc
            if name in _needed(patchelf, library):
                raise SystemExit(
                    f"freeze: patchelf left {name} in {library}'s dependencies."
                )
            changed.append(library)
    return changed


@contextlib.contextmanager
def alsa_never_collected() -> Iterator[None]:
    """Keep PyInstaller from collecting any ALSA, e.g. the build host's own."""
    from PyInstaller.depend import dylib

    original = dylib.exclude_list

    class _WithAlsa:
        def check_library(self, libname: str):
            return _ANY_ALSA.match(os.path.basename(libname)) or (
                original.check_library(libname)
            )

    dylib.exclude_list = _WithAlsa()
    try:
        yield
    finally:
        dylib.exclude_list = original


def _replace_file(source: Path, library: Path) -> None:
    """Put *source*'s bytes at *library* as a new file, never through a hardlink.

    uv hardlinks installed files to its cache, so editing one in place would
    edit every environment sharing it.
    """
    staged = library.with_name(library.name + ".gaia-freeze")
    shutil.copy2(source, staged)
    os.replace(staged, library)


@contextlib.contextmanager
def system_alsa_only() -> Iterator[None]:
    """For one build, link sherpa-onnx to the host's ALSA and bundle none.

    ALSA is LGPL and only reached through sherpa-onnx, which GAIA uses for
    speaker labelling. The installed wheel is patched in place and restored
    afterwards, because PyInstaller collects files from where they are installed.
    """
    patchelf = _find_patchelf()
    targets = [
        library
        for library in _alsa_linked_libraries()
        if any(VENDORED_ALSA.match(name) for name in _needed(patchelf, library))
    ]
    with tempfile.TemporaryDirectory(prefix="gaia-freeze-alsa-") as backup_dir:
        backups = []
        for i, library in enumerate(targets):
            backup = Path(backup_dir) / f"{i}-{library.name}"
            shutil.copy2(library, backup)
            backups.append((backup, library))
            _replace_file(backup, library)
        try:
            point_at_system_alsa(patchelf, targets)
            print(
                f"freeze: {len(targets)} sherpa-onnx librar(y/ies) now load the "
                f"system {SYSTEM_ALSA} instead of the vendored copy",
                flush=True,
            )
            with alsa_never_collected():
                yield
        finally:
            for backup, library in backups:
                _replace_file(backup, library)


def _verify_collect_targets() -> None:
    """Fail the build if a collect target is not importable in this env.

    PyInstaller downgrades an uncollectable ``--collect-all`` target to a
    WARNING and keeps going, so a missing dependency does not fail the freeze --
    it ships a binary silently missing that capability. ``faiss`` was the live
    example: the release workflow installed only ``.[api]``, which carries no RAG
    deps, so the binary booted and passed the smoke test with vector search and
    document Q&A absent. A frozen binary has no interpreter for the
    "pip install" remedy those code paths advise, so the gap is unrecoverable on
    the user's machine -- it has to fail here instead.
    """
    import importlib.util

    missing = [
        mod
        for mod in COLLECT_SUBMODULES
        + COLLECT_ALL
        + COLLECT_DATA
        + REQUIRED_IMPORTS
        + SCRIPT_LIBRARIES
        if importlib.util.find_spec(mod) is None
    ]
    if missing:
        raise SystemExit(
            "freeze: refusing to build -- these modules must be in the binary "
            f"but are not installed: {', '.join(missing)}.\n"
            "PyInstaller would produce a binary missing that capability "
            "without failing. Install them into the freeze environment the way "
            'the "Install deps + PyInstaller" step of '
            ".github/workflows/release_agent_gaia.yml does, and re-run."
        )


def _wanted_submodule(name: str) -> bool:
    return not _UNWANTED_SUBMODULE.search(name) and not is_excluded(name)


def _stdlib_top_level() -> list[str]:
    """Public stdlib modules this interpreter has, minus :data:`STDLIB_EXCLUDED`."""
    import importlib.util

    return sorted(
        name
        for name in sys.stdlib_module_names
        if not name.startswith("_")
        and name not in STDLIB_EXCLUDED
        and importlib.util.find_spec(name) is not None
    )


def script_hidden_imports() -> list[str]:
    """Every module a ``run_python`` script may import, as hidden imports.

    Whole packages, not just their ``__init__``: ``import matplotlib`` does not
    import ``matplotlib.pyplot``, and ``import xml`` does not import
    ``xml.etree``, so a top-level hidden import would still miss them.
    """
    import importlib.util

    from PyInstaller.utils.hooks import collect_submodules

    names: set[str] = set()
    for name in _stdlib_top_level() + SCRIPT_LIBRARIES:
        names.add(name)
        if importlib.util.find_spec(name).submodule_search_locations is not None:
            names.update(collect_submodules(name, filter=_wanted_submodule))
    return sorted(n for n in names if _wanted_submodule(n))


def _skill_dirs(root: Path) -> list[Path]:
    """Skill folders directly under *root* (those holding a ``SKILL.md``)."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if (p / "SKILL.md").is_file())


def bundled_skill_dirs() -> list[Path]:
    """Every skill the binary ships: the agent's own, then the starter pack."""
    return _skill_dirs(SKILLS_SRC) + _skill_dirs(HUB_SKILLS_SRC)


def _skill_code_files(skill_dir: Path) -> list[Path]:
    """The Python a skill runs: ``tools.py``, ``scripts/`` and the modules they import."""
    return sorted(p for p in skill_dir.rglob("*.py") if "__pycache__" not in p.parts)


def _is_local_module(name: str, skill_dir: Path, source: Path) -> bool:
    """True when *name* is a sibling module the skill ships itself.

    The loader puts the skill folder on ``sys.path`` for ``tools.py``, and a
    script runs with its own folder first on the path.
    """
    top = name.split(".")[0]
    return any(
        (folder / f"{top}.py").is_file() or (folder / top).is_dir()
        for folder in {skill_dir, source.parent}
    )


def _find_spec(name: str):
    """``importlib.util.find_spec``, with a missing parent package read as absent."""
    import importlib.util

    try:
        return importlib.util.find_spec(name)
    except (ModuleNotFoundError, ValueError):
        return None


_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError"}


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(
        (isinstance(k, ast.Name) and k.id in _IMPORT_ERRORS)
        or (isinstance(k, ast.Attribute) and k.attr in _IMPORT_ERRORS)
        for k in kinds
    )


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _imports(node: ast.AST, optional: bool = False):
    """``(import node, optional)`` for every import in *node* and below it.

    An import in the body of a ``try`` that catches ``ImportError``, or of an
    ``if TYPE_CHECKING:``, is optional: the skill already runs without it.
    """
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield node, optional
        return
    guarded: list[ast.stmt] = []
    if isinstance(node, ast.Try) and any(
        _catches_import_error(h) for h in node.handlers
    ):
        guarded = node.body
    elif isinstance(node, ast.If) and _is_type_checking(node.test):
        guarded = node.body
    for child in ast.iter_child_nodes(node):
        yield from _imports(child, optional or child in guarded)


def skill_code_hidden_imports(skill_dirs: list[Path] | None = None) -> list[str]:
    """Modules the bundled skills' code imports, as hidden imports.

    PyInstaller analyzes only the entry point's graph, and ``gaia`` is not
    collected wholesale, so a ``from gaia.web.client import WebClient`` in a
    skill's ``tools.py`` would ship as an ImportError on load. Fails the build
    when a module is not installed rather than shipping that.
    """
    names: set[str] = set()
    missing: list[str] = []
    for skill_dir in bundled_skill_dirs() if skill_dirs is None else skill_dirs:
        for source in _skill_code_files(skill_dir):
            tree = ast.parse(source.read_text(encoding="utf-8"), str(source))
            for node, optional in _imports(tree):
                if isinstance(node, ast.Import):
                    found = [alias.name for alias in node.names]
                    submodules: list[str] = []
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    found = [node.module] if node.module else []
                    # `from pkg import mod` names a submodule as often as an
                    # attribute; only the analyzer-invisible module matters.
                    submodules = [f"{node.module}.{a.name}" for a in node.names]
                else:
                    continue
                for name in found:
                    if _is_local_module(name, skill_dir, source):
                        continue
                    if _find_spec(name) is None:
                        if not optional:
                            missing.append(f"{name} ({source.relative_to(REPO_ROOT)})")
                        continue
                    names.add(name)
                    names.update(m for m in submodules if _find_spec(m) is not None)
    if missing:
        raise SystemExit(
            "freeze: refusing to build -- bundled skill code imports modules "
            f"that are not installed: {', '.join(sorted(missing))}.\n"
            "The skill would load in the binary and fail on its first call. "
            "Install them into the freeze environment, or drop the import."
        )
    return sorted(names)


def _resolve_add_data() -> list[tuple[Path, str]]:
    """``(source, destination)`` pairs for data the import analyzer cannot see.

    The manifest is MANDATORY -- without it the frozen agent has no declared
    skill sets and ``SKILL_MANIFEST`` resolves to ``None``, which silently
    changes behaviour. The bundled skills directory is OPTIONAL for v0.1.0: it
    ships empty (no skill set is declared by default), and git cannot track an
    empty directory, so a fresh CI clone may not have it at all.
    """
    if not MANIFEST_SRC.exists():
        raise SystemExit(
            f"freeze: required bundle data is missing: {MANIFEST_SRC}\n"
            "The frozen sidecar would start with no agent manifest, so no skill "
            "sets could be declared and the hub metadata would be absent. "
            "Restore hub/agents/gaia/python/gaia-agent.yaml and re-run."
        )
    add_data: list[tuple[Path, str]] = [
        (MANIFEST_SRC, "gaiapy"),
        (STATIC_SERVER, "gaia/browser"),
        *NOTICES,
    ]

    skill_files = (
        sorted(p for p in SKILLS_SRC.rglob("*") if p.is_file() and p.name != ".gitkeep")
        if SKILLS_SRC.is_dir()
        else []
    )
    if skill_files:
        print(
            f"freeze: bundling {len(skill_files)} skill file(s) from {SKILLS_SRC}",
            flush=True,
        )
        add_data.append((SKILLS_SRC, SKILLS_DEST))
    else:
        reason = "absent" if not SKILLS_SRC.is_dir() else "empty"
        print("=" * 78, flush=True)
        print(
            f"freeze: NO SKILLS BUNDLED -- {SKILLS_SRC} is {reason}.\n"
            "        The frozen sidecar will ship with an empty skill library. "
            "This is\n"
            "        EXPECTED for v0.1.0 (gaia-agent.yaml declares no skill_sets), "
            "but if\n"
            "        you added skills and see this line, they are NOT in the "
            "binary.",
            flush=True,
        )
        print("=" * 78, flush=True)

    if not HUB_SKILLS_SRC.is_dir():
        raise SystemExit(
            f"freeze: required bundle data is missing: {HUB_SKILLS_SRC}\n"
            "The starter pack would be absent from the binary while a checkout "
            "has it. Restore hub/skills and re-run."
        )
    packaged = {p.name for p in _skill_dirs(SKILLS_SRC)}
    starter = _skill_dirs(HUB_SKILLS_SRC)
    clashes = sorted(p.name for p in starter if p.name in packaged)
    if clashes:
        raise SystemExit(
            f"freeze: {', '.join(clashes)} exist(s) in both {SKILLS_SRC} and "
            f"{HUB_SKILLS_SRC}; both land in {SKILLS_DEST}, so one would "
            "silently overwrite the other. Rename or remove one copy."
        )
    print(
        f"freeze: bundling {len(starter)} starter-pack skill(s) from {HUB_SKILLS_SRC}",
        flush=True,
    )
    for skill_dir in starter:
        add_data.append((skill_dir, f"{SKILLS_DEST}/{skill_dir.name}"))
    return add_data


def build(onefile: bool = False, clean: bool = True) -> Path:
    import PyInstaller.__main__

    _verify_collect_targets()
    add_data = _resolve_add_data()

    work = HERE / "build"
    dist = HERE / "dist"
    if clean:
        for d in (work, dist):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
    tiktoken_cache = tiktoken_bundle.stage_cache(work / tiktoken_bundle.BUNDLE_DIR)
    add_data.append((tiktoken_cache, tiktoken_bundle.BUNDLE_DIR))
    # gaia.harness_modes reads its table from beside the module.
    add_data.append((REPO_ROOT / "src" / "gaia" / "harness_modes.json", "gaia"))

    args = [
        str(ENTRY),
        "--name",
        NAME,
        "--console",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(dist),
        "--workpath",
        str(work),
        "--specpath",
        str(HERE),
    ]
    for path in PATHEX:
        args += ["--paths", str(path)]
    for mod in COLLECT_SUBMODULES:
        args += ["--collect-submodules", mod]
    for mod in COLLECT_ALL:
        args += ["--collect-all", mod]
    for mod in COLLECT_DATA:
        args += ["--collect-data", mod]
    hidden = (
        set(HIDDEN_IMPORTS)
        | set(script_hidden_imports())
        | set(skill_code_hidden_imports())
    )
    # A hidden import of an excluded module would put it back in the binary.
    for mod in sorted(m for m in hidden if not is_excluded(m)):
        args += ["--hidden-import", mod]
    for distribution in COPY_METADATA:
        args += ["--copy-metadata", distribution]
    for source, dest in add_data:
        args += ["--add-data", f"{source}{os.pathsep}{dest}"]
    for mod in EXCLUDES:
        args += ["--exclude-module", mod]
    args += ["--runtime-hook", str(BLAS_THREADS_HOOK)]
    if sys.platform.startswith("linux"):
        args += ["--runtime-hook", str(LINUX_CA_HOOK)]
    args.append("--onefile" if onefile else "--onedir")

    t0 = time.time()
    on_linux = sys.platform.startswith("linux")
    with system_alsa_only() if on_linux else contextlib.nullcontext():
        PyInstaller.__main__.run(args)
    elapsed = time.time() - t0

    suffix = ".exe" if sys.platform == "win32" else ""
    exe = dist / (NAME + suffix) if onefile else dist / NAME / (NAME + suffix)
    print(f"\nBuild finished in {elapsed:.1f}s")
    print(f"Executable: {exe}")
    if exe.exists():
        if onefile:
            size = exe.stat().st_size
        else:
            size = sum(
                p.stat().st_size for p in (dist / NAME).rglob("*") if p.is_file()
            )
        print(
            f"Size: {size / 1e6:.1f} MB ({'one-file exe' if onefile else 'one-dir total'})"
        )
    else:
        print("WARNING: expected executable not found.")
    return exe


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Freeze the GAIA agent REST sidecar.")
    parser.add_argument(
        "--onefile", action="store_true", help="Build a single-file executable."
    )
    args = parser.parse_args(argv)
    exe = build(onefile=args.onefile)
    return 0 if exe.exists() else 1


if __name__ == "__main__":
    sys.exit(main())
