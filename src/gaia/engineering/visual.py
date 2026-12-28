# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Build and inspect a source export with synthetic API responses, never a live desktop."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import socket
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from gaia.engineering.check_runner import UI, Check, run, valid_count
from gaia.engineering.store import is_json_integer, private_directory, read_json

SCENES = tuple(
    f"{scene}-{theme}"
    for scene in ("chat", "phone", "developer")
    for theme in ("light", "dark")
)
ISSUES = {"layout", "empty", "runtime", "keyboard", "fixture", "heading", "composer"}
MAX_PREVIEW_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, repr=False)
class PreviewBuild:
    """One in-memory copy of compiled UI files, never a working directory or user profile."""

    root: Path
    key: str
    tree: str
    assets: tuple[tuple[Path, bytes], ...]

    @classmethod
    def read(cls, root, candidate, folder: Path) -> PreviewBuild | None:
        dist = folder.resolve() / UI / "dist"
        if dist.resolve() != dist or not (dist / "index.html").is_file():
            raise ValueError("Unexpected preview assets directory")
        assets: list[tuple[Path, bytes]] = []
        remaining = MAX_PREVIEW_BYTES
        for path in dist.rglob("*"):
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Cannot reuse linked preview assets")
            if path.is_dir():
                continue
            if not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("Expected regular preview assets")
            size = path.stat().st_size
            if size > remaining or len(assets) >= 256:
                logging.getLogger(__name__).info(
                    "Preview exceeds reuse budget. Rebuild on next launch."
                )
                return None
            with path.open("rb") as stream:
                data = stream.read(size + 1)
            if len(data) != size:
                raise ValueError("Unexpected change in preview assets")
            remaining -= size
            assets.append((path.relative_to(dist), data))
        return cls(root, candidate.key, candidate.tree, tuple(sorted(assets)))

    def restore(self, root, candidate, folder: Path) -> bool:
        if (self.root, self.key, self.tree) != (root, candidate.key, candidate.tree):
            return False
        dist = folder.resolve() / UI / "dist"
        if dist.resolve() != dist:
            raise ValueError("Unexpected preview destination")
        dist.mkdir(parents=True)
        for relative, data in self.assets:
            path = dist / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
        return True


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _install(ui: Path, env: dict) -> str:
    npm = shutil.which("npm")
    if not npm or not shutil.which("node"):
        return "unavailable"
    status, _ = run(
        [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        ui,
        env,
        timeout=360,
    )
    return status


def before_ui(folder: Path, tests: list[str], env: dict, cache: Path) -> Check:
    """Run just the new assertions in a clean copy of the original Agent UI."""
    ui = folder / UI
    child = dict(env, npm_config_cache=str(cache / "npm"))
    status = _install(ui, child)
    if status != "passed":
        return Check("vitest", status)
    return _vitest(ui, tests, child)


def build_ui(folder: Path, env: dict) -> Check:
    ui = folder / UI
    status = _install(ui, env)
    if status != "passed":
        return Check("build", status)
    node = shutil.which("node")
    for cmd in (
        [node, "node_modules/typescript/bin/tsc"],
        [node, "node_modules/vite/bin/vite.js", "build"],
    ):
        status, _ = run(cmd, ui, env, timeout=360)
        if status != "passed":
            return Check("build", status)
    if not (ui / "dist/index.html").is_file():
        return Check("build", "failed")
    return Check("build", "passed", 1)


def _vitest(ui: Path, tests: list[str], env: dict) -> Check:
    report = Path(env["TMP"]) / "vitest.json"
    report.unlink(missing_ok=True)
    status, _ = run(
        [
            "node",
            "node_modules/vitest/vitest.mjs",
            "run",
            "--reporter=json",
            "--outputFile=" + str(report),
            *tests,
        ],
        ui,
        env,
        timeout=240,
    )
    if status not in ("passed", "failed") or not report.is_file():
        return Check("vitest", "failed" if status == "passed" else status)
    data = json.loads(report.read_text(encoding="utf-8"))
    # A passing companion suite cannot stand in for a new file which did
    # not collect. Import, startup and dependency errors are not assertions.
    if not isinstance(data, dict) or not isinstance(data.get("testResults"), list):
        return Check("vitest", "failed")
    collected = set()
    results = []
    for group in data["testResults"]:
        if (
            not isinstance(group, dict)
            or not isinstance(group.get("name"), str)
            or not isinstance(group.get("assertionResults"), list)
        ):
            return Check("vitest", "failed")
        cases = group["assertionResults"]
        if not cases:
            continue
        if not all(isinstance(case, dict) for case in cases):
            return Check("vitest", "failed")
        group_failed = any(case.get("status") == "failed" for case in cases)
        if "status" in group and group["status"] != (
            "failed" if group_failed else "passed"
        ):
            return Check("vitest", "failed")
        collected.add(Path(group["name"]).resolve())
        results.extend(cases)
    if not tests or any((ui / test).resolve() not in collected for test in tests):
        return Check("vitest", "no_tests")
    passed = data.get("numPassedTests")
    failed = data.get("numFailedTests")
    total = data.get("numTotalTests")
    pending = data.get("numPendingTests", 0)
    todo = data.get("numTodoTests", 0)
    if (
        not valid_count(total)
        or not valid_count(passed)
        or not valid_count(failed)
        or not valid_count(pending)
        or not valid_count(todo)
        or pending
        or todo
        or ("success" in data and data["success"] is not (status == "passed"))
    ):
        return Check("vitest", "failed")
    if any(
        case.get("failureMessages", []) != []
        for case in results
        if case.get("status") == "passed"
    ):
        return Check("vitest", "failed")
    failures = [
        result.get("failureMessages", [])
        for result in results
        if result.get("status") == "failed"
    ]
    if (
        total != passed + failed
        or len(results) != total
        or sum(result.get("status") == "passed" for result in results) != passed
        or len(failures) != failed
    ):
        return Check("vitest", "failed")
    if (
        status == "failed"
        and failed > 0
        and all(
            isinstance(messages, list)
            and messages
            and all(
                isinstance(message, str)
                and message.startswith(
                    ("AssertionError:", "TestingLibraryElementError:", "Error: expect(")
                )
                for message in messages
            )
            for messages in failures
        )
    ):
        return Check("vitest", "assertion", passed, failed)
    if status == "passed" and passed and not failed:
        return Check("vitest", "passed", passed)
    return Check("vitest", "failed", passed, failed)


def screenshot(output: Path, name: str) -> Path:
    if name not in SCENES:
        raise ValueError("Unknown screenshot")
    path = output / (name + ".png")
    if (
        path.resolve() != path
        or not path.is_file()
        or path.stat().st_nlink != 1
        or path.stat().st_size > 4 * 1024 * 1024
    ):
        raise ValueError("Screenshot unavailable")
    with path.open("rb") as file:
        if file.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("Invalid screenshot")
    return path


def _image_issue(path: Path, scene: str, width: int, height: int) -> str | None:
    """Check the actual pixels locally. Never extract text or send the image to a model."""
    from PIL import Image

    size = (390, 844) if scene.startswith("phone-") else (1280, 800)
    try:
        with Image.open(path, formats=["PNG"]) as image:
            if (width, height) != size or image.size != size:
                raise ValueError("Unexpected screenshot size")
            values = image.convert("L").histogram()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid screenshot") from exc
    # A mounted but invisible app can have plausible DOM geometry. Look for
    # at least 0.1% of pixels distinguishable from the dominant background.
    background = values.index(max(values))
    ink = sum(n for level, n in enumerate(values) if abs(level - background) >= 32)
    if ink * 1000 < width * height:
        return "empty"
    if (background < 128) != scene.endswith("-dark"):
        return "theme"
    return None


def assessments(output: Path) -> list[dict]:
    results = []
    for name in SCENES:
        path = output / (name + ".json")
        if not path.exists():
            continue
        record = read_json(path)
        counts: dict[str, int] = {}
        for key in ("width", "height", "checked", "clipped", "overflow"):
            value = record.get(key)
            if not is_json_integer(value) or value < 0 or value > 100000:
                raise ValueError("Invalid visual assessment")
            counts[key] = value
        issues = record.get("issues")
        if not isinstance(issues, list) or any(
            not isinstance(item, str) or item not in ISSUES for item in issues
        ):
            raise ValueError("Invalid visual assessment")
        image = screenshot(output, name)
        issue = _image_issue(image, name, counts["width"], counts["height"])
        if issue and issue not in issues:
            issues.append(issue)
        # A repeated check can capture new pixels for the same revision and
        # scene. Let the UI reuse a blob URL only when the image is identical.
        image_id = hashlib.sha256(image.read_bytes()).hexdigest()
        results.append(dict(scene=name, image_id=image_id, issues=issues, **counts))
    return results


def check_ui(
    folder: Path,
    tests: list[str],
    env: dict,
    output: Path,
    cache: Path,
    *,
    on_build=None,
) -> list[Check]:
    """Exercise the installed Playwright dependency with no live backend or persistent browser."""
    ui = folder / UI
    cache.mkdir(exist_ok=True, parents=True, mode=0o700)
    # A retry of the same revision may fail before it reaches Playwright.
    # Invalidate earlier evidence before starting any install or build.
    private_directory(output)
    for name in SCENES:
        for suffix in (".png", ".json"):
            (output / (name + suffix)).unlink(missing_ok=True)
    env = dict(env, npm_config_cache=str(cache / "npm"))
    # The preview banner also requires the private loopback hostname. It
    # stays off for the ordinary localhost screenshot and unit-test fixtures.
    build_env = dict(env, VITE_GAIA_REPAIR_PREVIEW="1") if on_build else env
    results = [build_ui(folder, build_env)]
    if results[0].status != "passed":
        return results
    if on_build:
        on_build(folder)  # Capture before running any generated test.
    if tests:
        results.append(_vitest(ui, tests, env))
    script = files("gaia.engineering").joinpath("ui_probe.ts").read_bytes()
    target = ui / "visual/engineering.visual.ts"
    with target.open("xb") as file:
        file.write(script)
    child = dict(env, GAIA_VISUAL_PORT=str(free_port()), GAIA_PROBE_OUTPUT=str(output))
    if path := os.environ.get("GAIA_VISUAL_CHROMIUM"):
        # Only an explicit operator setting overrides the dedicated, version-matched browser.
        child["GAIA_VISUAL_CHROMIUM"] = path
    else:
        child["PLAYWRIGHT_BROWSERS_PATH"] = str(cache / "playwright")
        installed, _ = run(
            [
                "node",
                "node_modules/@playwright/test/cli.js",
                "install",
                "chromium",
                "--only-shell",
            ],
            ui,
            child,
            timeout=360,
        )
        if installed != "passed":
            results.append(Check("ui", "unavailable"))
            return results
    status, _ = run(
        [
            "node",
            "node_modules/@playwright/test/cli.js",
            "test",
            "--config",
            "visual/playwright.config.ts",
            "engineering.visual.ts",
            "--workers=2",
        ],
        ui,
        child,
        timeout=300,
    )
    evidence = assessments(output)
    passed = sum(
        not item["issues"]
        and item["checked"] > 0
        and item["clipped"] == 0
        and item["overflow"] <= 1
        for item in evidence
    )
    if status == "passed" and passed != len(SCENES):
        status = "failed"
    results.append(Check("ui", status, passed, len(SCENES) - passed))
    return results
