#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run every generator's ``--check`` so a stale committed file fails the PR, not main.

The repo commits the output of a dozen generators (doc tables, the app-help
catalog, the capability matrix, version stamps, OpenAPI exports, the phone app's
design tokens, the TUI's harness catalog). Each had its own check, each in a
different workflow behind a different ``paths:`` filter or inside a unit test the
coverage map may not select. #10854 hand-edited two generated doc rows, merged
with checks pending, and left main's lint red for a day (#10917). This script is
the one list; ``generated_files.yml`` runs it on every pull request with no
``paths:`` filter, and ``tests/unit/test_check_generated.py`` fails when a new
generator gains a ``--check`` flag without a row here.

Usage::

    python util/check_generated.py            # every check; exit 1 on any stale file
    python util/check_generated.py --list     # print the rows and exit
    python util/check_generated.py app-help   # one row by name

A row that cannot run (a missing ``node``, an uninstalled package) is a failure
with the reason, never a skip.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
WEBUI = REPO_ROOT / "src" / "gaia" / "apps" / "webui"
MOBILE = REPO_ROOT / "src" / "gaia" / "apps" / "mobile"
HUB_PY = REPO_ROOT / "hub" / "agents" / "gaia" / "python"
#: One generator's check; the slowest (the TS type generation) takes well under a minute.
CHECK_TIMEOUT_S = 600
TUI_HARNESSES = REPO_ROOT / "tui" / "internal" / "catalog" / "harnesses.json"


@dataclass(frozen=True)
class Generator:
    """One committed output and the command that says whether it is current."""

    name: str
    #: The script that writes the output, repo-relative; what the registry test keys on.
    script: str
    #: What a developer runs to bring the output up to date.
    fix: str
    #: The check command, or a Python callable returning (ok, detail).
    check: Sequence[str] | Callable[[], "tuple[bool, str]"]
    #: Where the check runs (repo root unless the tool wants its package folder).
    cwd: Path = REPO_ROOT


def _harness_catalog() -> "tuple[bool, str]":
    """The TUI's harness table is a copy of ``gaia.harnesses``; say when it drifts."""
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from gaia.harnesses import (  # pylint: disable=import-outside-toplevel
        DEFAULT_HARNESS,
        HARNESSES,
        NATIVE_DEFAULT_PLATFORMS,
        default_harness,
    )

    expected = {
        "harnesses": [dataclasses.asdict(h) for h in HARNESSES],
        "default": {
            "harness": DEFAULT_HARNESS,
            "native_platforms": list(NATIVE_DEFAULT_PLATFORMS),
            "elsewhere": default_harness("other"),
        },
    }
    committed = json.loads(TUI_HARNESSES.read_text(encoding="utf-8"))
    for key, value in expected.items():
        if committed.get(key) != value:
            return False, (
                f"{TUI_HARNESSES.relative_to(REPO_ROOT).as_posix()} differs from "
                f"gaia.harnesses in {key!r}"
            )
    return True, "the TUI harness catalog matches gaia.harnesses"


PY = sys.executable

GENERATORS: List[Generator] = [
    Generator(
        "cpp-doc-tables",
        "util/gen_cpp_doc_tables.py",
        "python util/gen_cpp_doc_tables.py",
        [PY, "util/gen_cpp_doc_tables.py", "--check"],
    ),
    Generator(
        "app-help",
        "util/build_app_help.py",
        "python util/build_app_help.py",
        [PY, "util/build_app_help.py", "--check"],
    ),
    Generator(
        "release-versions",
        "util/release_versions.py",
        "python util/release_versions.py --stamp",
        [PY, "util/release_versions.py", "--check"],
    ),
    Generator(
        "capability-matrix",
        "hub/agents/gaia/python/packaging/capability_matrix.py",
        "python hub/agents/gaia/python/packaging/capability_matrix.py",
        [PY, "hub/agents/gaia/python/packaging/capability_matrix.py", "--check"],
    ),
    Generator(
        "flagship-versions",
        "hub/agents/gaia/python/packaging/stamp_version.py",
        "python hub/agents/gaia/python/packaging/stamp_version.py",
        [PY, "hub/agents/gaia/python/packaging/stamp_version.py", "--check"],
    ),
    Generator(
        "flagship-openapi",
        "hub/agents/gaia/python/gaiapy/export_openapi.py",
        "python -m gaiapy.export_openapi",
        [PY, "-m", "gaiapy.export_openapi", "--check"],
    ),
    Generator(
        "agent-ui-openapi",
        "src/gaia/ui/export_openapi.py",
        "python -m gaia.ui.export_openapi && (cd src/gaia/apps/webui && npm run gen:api-types)",
        [PY, "-m", "gaia.ui.export_openapi", "--check"],
    ),
    Generator(
        "agent-ui-route-access",
        "src/gaia/ui/export_route_access.py",
        "python -m gaia.ui.export_route_access",
        [PY, "-m", "gaia.ui.export_route_access", "--check"],
    ),
    Generator(
        "agent-ui-api-types",
        "src/gaia/apps/webui/scripts/gen-api-types.mjs",
        "cd src/gaia/apps/webui && npm run gen:api-types",
        ["node", "scripts/gen-api-types.mjs", "--check"],
        cwd=WEBUI,
    ),
    Generator(
        "agent-ui-eyes",
        "src/gaia/apps/webui/scripts/gen-gaia-eyes.mjs",
        "cd src/gaia/apps/webui && npm run gen:gaia-eyes",
        ["node", "scripts/gen-gaia-eyes.mjs", "--check"],
        cwd=WEBUI,
    ),
    Generator(
        "agent-ui-version",
        "installer/version/bump-ui-version.mjs",
        "node installer/version/bump-ui-version.mjs",
        ["node", "installer/version/bump-ui-version.mjs", "--check"],
    ),
    Generator(
        "phone-tokens",
        "src/gaia/apps/mobile/scripts/gen-tokens.mjs",
        "cd src/gaia/apps/mobile && npm run gen:tokens",
        ["node", "scripts/gen-tokens.mjs", "--check"],
        cwd=MOBILE,
    ),
    Generator(
        "phone-notices",
        "src/gaia/apps/mobile/scripts/notices.mjs",
        "cd src/gaia/apps/mobile && npm run notices",
        ["node", "scripts/notices.mjs", "--check"],
        cwd=MOBILE,
    ),
    Generator(
        "harness-catalog",
        "src/gaia/harnesses.py",
        "copy the rows of gaia.harnesses into tui/internal/catalog/harnesses.json",
        _harness_catalog,
    ),
    Generator(
        "logo",
        "util/build_logo.py",
        "python util/build_logo.py",
        [PY, "util/build_logo.py", "--check"],
    ),
    Generator(
        "tui-prices",
        "util/gen_tui_prices.py",
        "python util/gen_tui_prices.py",
        [PY, "util/gen_tui_prices.py", "--check"],
    ),
]

#: Scripts with a ``--check`` flag that are not committed-output generators, or are
#: checked elsewhere on purpose. Each needs the reason, which the registry test prints.
NOT_GENERATORS = {
    "util/freeze_lock.py": "recompiles the hashed locks with uv and the network; lint.yml runs it",
    "util/check_lemonade_bump.py": "checks a Lemonade release, not a committed file",
    "util/lint.py": "the lint driver; it calls the checks, it generates nothing",
}


def run(gen: Generator) -> "tuple[bool, str]":
    if callable(gen.check):
        try:
            return gen.check()
        except Exception as exc:  # noqa: BLE001 — reported as this row's failure
            return False, f"{type(exc).__name__}: {exc}"
    argv = list(gen.check)
    if shutil.which(argv[0]) is None and not Path(argv[0]).exists():
        return False, f"{argv[0]!r} is not installed, so this check could not run"
    # This checkout's code, whichever one is pip-installed (as the root conftest does).
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT / "src"), str(HUB_PY)]
        + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    try:
        proc = subprocess.run(
            argv,
            cwd=gen.cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=CHECK_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return False, f"gave no answer within {CHECK_TIMEOUT_S}s"
    output = (proc.stdout + proc.stderr).strip()
    return proc.returncode == 0, output


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("names", nargs="*", help="rows to run (default: all)")
    parser.add_argument("--list", action="store_true", help="print the rows and exit")
    args = parser.parse_args(argv)
    if args.list:
        for gen in GENERATORS:
            print(f"{gen.name:24} {gen.script}")
        return 0
    known = {g.name: g for g in GENERATORS}
    unknown = [n for n in args.names if n not in known]
    if unknown:
        print(f"error: no generator named {unknown}; see --list", file=sys.stderr)
        return 2
    chosen = [known[n] for n in args.names] if args.names else GENERATORS
    stale: List[Generator] = []
    for gen in chosen:
        ok, detail = run(gen)
        mark = "OK " if ok else "FAIL"
        print(f"[{mark}] {gen.name}")
        if not ok:
            stale.append(gen)
            for line in detail.splitlines()[-20:]:
                print(f"       {line}")
            print(f"       fix: {gen.fix}")
    if stale:
        print(
            f"\n{len(stale)} generated file(s) are out of date: "
            + ", ".join(g.name for g in stale)
            + ". Run the fix command under each and commit the result."
        )
        return 1
    print(f"\nall {len(chosen)} generated files are current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
