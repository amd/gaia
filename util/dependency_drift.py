#!/usr/bin/env python3
"""Capture and compare the dependency set used by the nightly canary."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

PYTHON_VERSIONS = ("3.10", "3.13")
PLATFORMS = (
    ("linux-x64", "ubuntu-24.04"),
    ("windows-x64", "windows-latest"),
    ("macos-arm64", "macos-15"),
    ("macos-x64", "macos-15-intel"),
)


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def load_versions(path: Path) -> dict[str, tuple[str, str]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"could not read dependency versions from {path}: {exc}"
        ) from exc

    packages = payload.get("packages") if isinstance(payload, dict) else None
    if not isinstance(packages, list):
        raise ValueError(f"{path} must contain a 'packages' list")

    versions = {}
    for package in packages:
        if not isinstance(package, dict):
            raise ValueError(f"{path} contains a package entry that is not an object")
        name, version = package.get("name"), package.get("version")
        if not isinstance(name, str) or not name or not isinstance(version, str):
            raise ValueError(f"{path} contains a package without a name and version")
        key = normalize_name(name)
        if key in versions:
            raise ValueError(f"{path} contains duplicate normalized package {name!r}")
        versions[key] = (name, version)
    return versions


def compare_versions(
    previous: dict[str, tuple[str, str]], current: dict[str, tuple[str, str]]
) -> list[dict[str, str | None]]:
    changes = []
    for key in sorted(previous.keys() | current.keys()):
        old = previous.get(key)
        new = current.get(key)
        if old is not None and new is not None and old[1] == new[1]:
            continue
        changes.append(
            {
                "name": new[0] if new else old[0],
                "previous": old[1] if old else None,
                "current": new[1] if new else None,
            }
        )
    return changes


def _cell(value: Any) -> str:
    return (
        str(value if value is not None else "not installed")
        .replace("|", r"\|")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("`", r"\`")
    )


def render_report(
    *,
    platform: str,
    python_version: str,
    baseline_status: str,
    previous_path: Path,
    current_path: Path,
    outcomes: dict[str, str],
) -> str:
    lines = [
        f"### {platform}, Python {python_version}",
        "",
        f"- Install: **{outcomes['install']}**",
        f"- Module imports: **{outcomes['imports']}**",
        f"- Offline `gaia init` plan: **{outcomes['init']}**",
    ]

    current = load_versions(current_path) if current_path.is_file() else None
    if baseline_status == "restored":
        previous = load_versions(previous_path)
        lines.extend(
            ["", "**Resolved dependency changes since the last green canary:**"]
        )
        if current is None:
            lines.append(
                "Current dependency inventory is unavailable, so no diff was made."
            )
        elif changes := compare_versions(previous, current):
            lines.extend(
                [
                    "",
                    "| Package | Previous | Current |",
                    "| --- | --- | --- |",
                ]
            )
            lines.extend(
                f"| `{_cell(change['name'])}` | {_cell(change['previous'])} | "
                f"{_cell(change['current'])} |"
                for change in changes
            )
        else:
            lines.append("None.")
    elif baseline_status == "first-run":
        lines.extend(
            [
                "",
                "**Resolved dependency changes:** no successful canary baseline "
                "exists yet.",
            ]
        )
    elif baseline_status == "restore-failed":
        lines.extend(
            [
                "",
                "**Resolved dependency changes:** the last green snapshot could "
                "not be restored. Check the baseline step in the run log.",
            ]
        )
    else:
        raise ValueError(f"unknown baseline status: {baseline_status}")

    if current is None:
        lines.extend(["", "**Current dependency inventory:** unavailable."])
    return "\n".join(lines)


def snapshot(output: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pip", "list", "--format=json"],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    packages = json.loads(result.stdout)
    if not isinstance(packages, list):
        raise ValueError("pip list returned JSON that is not a package list")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps({"packages": packages}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def summarize(
    *,
    reports_root: Path,
    output: Path,
    commit: str,
    run_url: str,
    workflow_result: str,
) -> None:
    lines = [
        "The scheduled dependency drift canary failed.",
        "",
        f"- Commit: `{_cell(commit)}`",
        f"- Canary result: **{_cell(workflow_result)}**",
        f"- Run: {run_url}",
        "",
        "The run log has the full install, import, and init output. Platform reports "
        "below compare resolved distributions with the last fully green canary.",
        "",
        "## Platform results",
    ]
    for platform, _runner in PLATFORMS:
        for python_version in PYTHON_VERSIONS:
            artifact = f"dependency-drift-{platform}-py{python_version}"
            report_path = reports_root / artifact / "report.md"
            lines.append("")
            if report_path.is_file():
                lines.append(report_path.read_text(encoding="utf-8").strip())
            else:
                lines.append(
                    f"### {platform}, Python {python_version}\n\n"
                    f"Diagnostics artifact `{artifact}` is missing. Check whether "
                    "the runner started and uploaded its report."
                )
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    take = commands.add_parser("snapshot", help="capture `pip list` as JSON")
    take.add_argument("--output", type=Path, required=True)

    report = commands.add_parser("report", help="compare this runner with its baseline")
    report.add_argument("--platform", required=True)
    report.add_argument("--python-version", required=True)
    report.add_argument(
        "--baseline-status",
        choices=("first-run", "restored", "restore-failed"),
        required=True,
    )
    report.add_argument("--previous", type=Path, required=True)
    report.add_argument("--current", type=Path, required=True)
    report.add_argument("--install-outcome", required=True)
    report.add_argument("--imports-outcome", required=True)
    report.add_argument("--init-outcome", required=True)
    report.add_argument("--output", type=Path, required=True)

    summary = commands.add_parser(
        "summarize", help="combine runner reports for an issue"
    )
    summary.add_argument("--reports-root", type=Path, required=True)
    summary.add_argument("--commit", required=True)
    summary.add_argument("--run-url", required=True)
    summary.add_argument("--workflow-result", required=True)
    summary.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            snapshot(args.output)
        elif args.command == "report":
            report = render_report(
                platform=args.platform,
                python_version=args.python_version,
                baseline_status=args.baseline_status,
                previous_path=args.previous,
                current_path=args.current,
                outcomes={
                    "install": args.install_outcome,
                    "imports": args.imports_outcome,
                    "init": args.init_outcome,
                },
            )
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(report + "\n", encoding="utf-8")
        else:
            summarize(
                reports_root=args.reports_root,
                output=args.output,
                commit=args.commit,
                run_url=args.run_url,
                workflow_result=args.workflow_result,
            )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"dependency drift: {exc}", file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
