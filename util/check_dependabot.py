# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Validate .github/dependabot.yml: no soft-disabled entries, no missing groups.

Per #1157, every ecosystem entry MUST be live (open-pull-requests-limit != 0) and every
npm entry MUST have a `groups:` stanza (without grouping, removing limit:0 produces
one PR per outdated package and floods the queue).

Per #3525, every tracked npm lockfile, Go module, and exact `Dockerfile` MUST
have a matching entry, or sit in EXCLUDED with a reason. Suffixed files such as
`Dockerfile.build` or test fixtures are outside this check. Validating only the
entries that exist is how the published TUI, both hub npm packages, the
website, the workers, and the Docker base images went unwatched.

Runs as part of `python util/lint.py --all`. Run directly with
`python util/check_dependabot.py`.
"""

from __future__ import annotations

import fnmatch
import subprocess
import sys
from pathlib import Path

import yaml

# Anchor to the repo root so the script works regardless of CWD — matches the
# convention in util/check_doc_versions.py and util/check_agent_conventions.py.
REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / ".github" / "dependabot.yml"

# Manifest file name -> the Dependabot ecosystem that must watch its directory.
MANIFEST_ECOSYSTEMS = {
    "package-lock.json": "npm",
    "go.mod": "gomod",
    "Dockerfile": "docker",
}

# Directories deliberately left unwatched. Every entry needs a reason; deleting a
# lockfile's entry from dependabot.yml without adding it here fails the check.
EXCLUDED = {
    "tests/electron": "Jest harness for the Electron tests; never shipped.",
    "tui/third_party/bubbletea": (
        "vendored fork wired in by a `replace` in tui/go.mod; updated by "
        "rebasing on upstream, not by Dependabot."
    ),
    "tui/third_party/reflow": (
        "vendored fork wired in by a `replace` in tui/go.mod; updated by "
        "rebasing on upstream, not by Dependabot."
    ),
    "tui/third_party/textarea": (
        "vendored fork wired in by a `replace` in tui/go.mod; updated by "
        "rebasing on upstream, not by Dependabot."
    ),
}


def _tracked_manifests() -> list[str]:
    """Return repo-relative POSIX paths of every tracked manifest we police."""
    patterns = [f"*{name}" for name in MANIFEST_ECOSYSTEMS]
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", *patterns],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(
            f"`git ls-files` failed in {REPO_ROOT} ({exc}); the Dependabot "
            "coverage check needs a git checkout."
        ) from exc
    paths = [p for p in out.decode("utf-8").split("\0") if p]
    return [p for p in paths if p.rsplit("/", 1)[-1] in MANIFEST_ECOSYSTEMS]


def _directory_exists(directory: str) -> bool:
    return (REPO_ROOT / directory).is_dir()


def _entry_dirs(entry: dict) -> list[str]:
    """Normalise `directory` / `directories` to repo-relative paths ('' = root)."""
    dirs = entry.get("directories") or [entry.get("directory", "")]
    return [str(d).strip().strip("/") for d in dirs]


def _coverage_errors(updates: list) -> list[str]:
    errors: list[str] = []
    watched: dict[str, list[str]] = {}
    for entry in updates:
        ecosystem = entry.get("package-ecosystem", "")
        for d in _entry_dirs(entry):
            watched.setdefault(ecosystem, []).append(d)
            if not any(ch in d for ch in "*?[") and not _directory_exists(d):
                errors.append(
                    f"{ecosystem} /{d}: directory does not exist. Remove the "
                    f"entry or point it at the package's new location."
                )

    for path in sorted(_tracked_manifests()):
        directory, _, name = path.rpartition("/")
        if directory in EXCLUDED:
            continue
        ecosystem = MANIFEST_ECOSYSTEMS[name]
        if any(fnmatch.fnmatchcase(directory, d) for d in watched.get(ecosystem, [])):
            continue
        errors.append(
            f"{path}: no `{ecosystem}` entry watches /{directory}, so a "
            f"vulnerable dependency here never gets a PR. Add an entry, or add "
            f"the directory to EXCLUDED in util/check_dependabot.py with a "
            f"reason (#3525)."
        )
    return errors


def run_check() -> int:
    """Validate .github/dependabot.yml. Returns 0 on success, 1 on any error."""
    if not CONFIG.exists():
        print(f"[!] {CONFIG} not found", file=sys.stderr)
        return 1

    try:
        cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        print(f"[!] {CONFIG} failed to parse: {exc}", file=sys.stderr)
        return 1

    if not isinstance(cfg, dict) or "updates" not in cfg:
        print(f"[!] {CONFIG} has no top-level 'updates' list", file=sys.stderr)
        return 1

    errors: list[str] = []

    for entry in cfg["updates"]:
        directory = entry.get("directory", "<unknown>")
        ecosystem = entry.get("package-ecosystem", "<unknown>")
        # Absent key means Dependabot uses its own positive default — only an explicit 0 soft-disables.
        limit = entry.get("open-pull-requests-limit", 5)

        try:
            limit_int = int(limit)
        except (TypeError, ValueError):
            errors.append(
                f"{ecosystem} {directory}: open-pull-requests-limit has non-integer "
                f"value {limit!r} — expected a positive integer."
            )
            continue

        if limit_int == 0:
            errors.append(
                f"{ecosystem} {directory}: open-pull-requests-limit is 0 "
                f"(soft-disabled). Per #1157, all entries must be live."
            )

        if ecosystem == "npm" and "groups" not in entry:
            errors.append(
                f"{ecosystem} {directory}: missing `groups:` stanza. Without "
                f"grouping, Dependabot opens one PR per outdated package — "
                f"see #1157."
            )

    errors.extend(_coverage_errors(cfg["updates"]))

    if errors:
        print("[!] Dependabot configuration issues found:", file=sys.stderr)
        for err in errors:
            print(f"    - {err}", file=sys.stderr)
        return 1

    print(f"[OK] {len(cfg['updates'])} dependabot.yml entries validated.")
    return 0


if __name__ == "__main__":
    sys.exit(run_check())
