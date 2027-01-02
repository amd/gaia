# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Guards published docs and READMEs against stale product claims."""

import json
import re
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_ROOT = REPO_ROOT / "docs"
CURRENT_VERSION_RE = re.compile(r'__version__\s*=\s*["\'](\d+\.\d+\.\d+)["\']')

REMOVED_AGENT_PATTERNS = (
    re.compile(
        r"\b(?:Jira|EMR|Docker|Blender|DocQA|Routing|Browser|FileIO)" r"\s+agents?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:Code|Analyst|DocSearch|Jira|EMR|Docker|Blender|DocQA|Routing|"
        r"Browser|FileIO|SD)Agent\b"
    ),
    re.compile(r"\bCode Agent\b"),
    re.compile(
        r"\bSpecialized agents?\s*\([^)]*\b(?:Code|Docker|Jira|Blender|EMR)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:src/gaia/apps/(?:jira|emr)|app:(?:jira|emr)|install:(?:jira|emr))\b",
        re.IGNORECASE,
    ),
)
REMOVED_COMMAND_PATTERNS = (
    re.compile(r"\blemonade-server\s+serve\b", re.IGNORECASE),
    re.compile(r"\bgaia\s+tui(?:\s+[^\s`.,;)]*)?"),
    re.compile(r"--provider(?:\s+|=)(?:openai|litellm)\b", re.IGNORECASE),
)

_STATUS_WORDS = r"(?:planned|planning|coming soon)"
_STATUS_VERSION_PATTERNS = (
    re.compile(
        rf"(?P<status>\b{_STATUS_WORDS}\b).{{0,100}}?"
        r"\bv?(?P<version>\d+\.\d+\.\d+)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\bv?(?P<version>\d+\.\d+\.\d+)\b.{0,100}?"
        rf"(?P<status>\b{_STATUS_WORDS}\b)",
        re.IGNORECASE | re.DOTALL,
    ),
)
_IN_PROGRESS_VERSION_PATTERNS = (
    re.compile(
        r"\bin progress for\b.{0,100}?" r"\bv?(?P<version>\d+\.\d+\.\d+)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\bstatus\s*[:=]\s*in progress\b.{0,100}?" r"\bv?(?P<version>\d+\.\d+\.\d+)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\bv?(?P<version>\d+\.\d+\.\d+)\b.{0,100}?" r"\bstatus\s*[:=]\s*in progress\b",
        re.IGNORECASE | re.DOTALL,
    ),
)
_STATUS_DATE_PATTERN = re.compile(
    rf"(?P<status>\b{_STATUS_WORDS}\b).{{0,100}}?"
    r"\b(?:by|before|on)\s+(?P<date>\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE | re.DOTALL,
)
_IN_PROGRESS_DATE_PATTERN = re.compile(
    r"\bstatus\s*[:=]\s*in progress\b.{0,100}?"
    r"\b(?:by|before|on)\s+(?P<date>\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE | re.DOTALL,
)
_PAST_TENSE_STATUS = re.compile(r"\b(?:was|were|not|never)\s+$", re.IGNORECASE)
_IGNORED_SCAN_DIRS = {".git", ".venv", "build", "dist", "node_modules", "tests"}


def _scan_files(root: Path, *, include_plans: bool = False):
    """Return docs and README surfaces that describe the current product."""
    paths = set()
    docs = root / "docs"
    if docs.is_dir():
        nav_pages = _navigation_pages(docs / "docs.json")
        for path in docs.rglob("*"):
            if not path.is_file() or path.suffix != ".mdx":
                continue
            relative = path.relative_to(root).as_posix()
            if relative.startswith("docs/releases/"):
                continue
            if not include_plans and relative.startswith("docs/plans/"):
                continue
            doc_page = path.relative_to(docs).with_suffix("").as_posix()
            if doc_page.startswith("spec/") and doc_page not in nav_pages:
                continue
            paths.add(path)
        navigation = docs / "docs.json"
        if navigation.is_file():
            paths.add(navigation)

    for path in root.rglob("README.md"):
        relative = path.relative_to(root)
        if _IGNORED_SCAN_DIRS.intersection(relative.parts):
            continue
        paths.add(path)

    for name in ("package.json", "context7.json"):
        for path in root.rglob(name):
            if not _IGNORED_SCAN_DIRS.intersection(path.relative_to(root).parts):
                paths.add(path)

    return sorted(paths)


def _navigation_pages(path: Path):
    """Return page paths listed under Mintlify navigation's pages keys."""
    if not path.is_file():
        return set()
    navigation = json.loads(path.read_text(encoding="utf-8")).get("navigation", {})

    def pages(value):
        if isinstance(value, dict):
            if "pages" in value:
                yield from pages(value["pages"])
            else:
                for child in value.values():
                    if isinstance(child, (dict, list)):
                        yield from pages(child)
        elif isinstance(value, list):
            for child in value:
                yield from pages(child)
        elif isinstance(value, str):
            yield value

    return set(pages(navigation))


def _is_negative_command_mention(line: str, start: int, end: int) -> bool:
    context = line[max(0, start - 80) : min(len(line), end + 80)].lower()
    return bool(
        re.search(
            r"\b(?:rejects|does not accept|doesn't accept|not a command|"
            r"no longer exists|does not exist|doesn't exist|removed|never)\b",
            context,
        )
    )


def _version_tuple(version: str):
    return tuple(int(part) for part in version.split("."))


def _stale_claims(text: str, current_version: str, today: date):
    """Find active status promises whose target release or date has passed."""
    normalized = re.sub(r"\s+", " ", text)
    findings = []
    current = _version_tuple(current_version)

    for pattern in _STATUS_VERSION_PATTERNS:
        for match in pattern.finditer(normalized):
            prefix = normalized[
                max(0, match.start("status") - 16) : match.start("status")
            ]
            if _PAST_TENSE_STATUS.search(prefix):
                continue
            target = _version_tuple(match.group("version"))
            if target <= current:
                findings.append(f"status target v{match.group('version')}")

    for pattern in _IN_PROGRESS_VERSION_PATTERNS:
        for match in pattern.finditer(normalized):
            target = _version_tuple(match.group("version"))
            if target <= current:
                findings.append(f"status target v{match.group('version')}")

    for match in _STATUS_DATE_PATTERN.finditer(normalized):
        prefix = normalized[max(0, match.start("status") - 16) : match.start("status")]
        if _PAST_TENSE_STATUS.search(prefix):
            continue
        target = date.fromisoformat(match.group("date"))
        if target <= today:
            findings.append(f"status target {target.isoformat()}")

    for match in _IN_PROGRESS_DATE_PATTERN.finditer(normalized):
        target = date.fromisoformat(match.group("date"))
        if target <= today:
            findings.append(f"status target {target.isoformat()}")

    return sorted(set(findings))


def test_published_docs_and_readmes_do_not_name_removed_agents():
    violations = []
    for path in _scan_files(REPO_ROOT):
        relative = path.relative_to(REPO_ROOT).as_posix()
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1
        ):
            for pattern in REMOVED_AGENT_PATTERNS:
                for match in pattern.finditer(line):
                    violations.append(f"{relative}:{line_number}: {match.group(0)}")

    assert not violations, (
        "Current documentation still names removed agents or their deleted packages:\n  "
        + "\n  ".join(violations)
    )


def test_published_docs_and_readmes_do_not_recommend_removed_commands():
    violations = []
    for path in _scan_files(REPO_ROOT):
        relative = path.relative_to(REPO_ROOT).as_posix()
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1
        ):
            for pattern in REMOVED_COMMAND_PATTERNS:
                for match in pattern.finditer(line):
                    if _is_negative_command_mention(line, match.start(), match.end()):
                        continue
                    violations.append(f"{relative}:{line_number}: {match.group(0)}")

    assert not violations, (
        "Current documentation recommends removed commands or provider flags:\n  "
        + "\n  ".join(violations)
    )


def test_docs_do_not_keep_versioned_or_dated_status_promises():
    version_file = REPO_ROOT / "src" / "gaia" / "version.py"
    version_match = CURRENT_VERSION_RE.search(version_file.read_text(encoding="utf-8"))
    assert version_match, f"Could not read the current GAIA version from {version_file}"
    current_version = version_match.group(1)

    violations = []
    for path in _scan_files(REPO_ROOT, include_plans=True):
        for claim in _stale_claims(
            path.read_text(encoding="utf-8", errors="replace"),
            current_version,
            date.today(),
        ):
            violations.append(f"{path.relative_to(REPO_ROOT)}: {claim}")

    assert not violations, (
        "Current documentation has a status promise for a past release or date:\n  "
        + "\n  ".join(violations)
    )


def test_stale_status_claim_detection_uses_release_and_date_cutoffs():
    today = date(2027, 1, 2)
    assert _stale_claims("Planned for v0.28.3.", "0.28.3", today)
    assert _stale_claims("Coming soon by 2026-12-31.", "0.28.3", today)
    assert not _stale_claims("Planned for v0.29.0.", "0.28.3", today)
    assert not _stale_claims("Planned by 2027-01-03.", "0.28.3", today)
    assert not _stale_claims("It was planned for v0.24.0.", "0.28.3", today)
    assert _stale_claims("Status: In progress for v0.28.3.", "0.28.3", today)
    assert not _stale_claims(
        "From GAIA v0.28.3, pausing a schedule does not interrupt a run already in progress.",
        "0.28.3",
        today,
    )


def test_staleness_scan_limits_spec_pages_to_navigation(tmp_path):
    docs = tmp_path / "docs"
    (docs / "spec").mkdir(parents=True)
    (docs / "guides").mkdir()
    (docs / "spec" / "published.mdx").write_text("# Published spec")
    (docs / "spec" / "unlisted.mdx").write_text("# Unlisted spec")
    (docs / "guides" / "guide.mdx").write_text("# Guide")
    (docs / "docs.json").write_text(
        json.dumps(
            {
                "navigation": {
                    "tabs": [
                        {
                            "groups": [
                                {
                                    "group": "Specifications",
                                    "pages": ["spec/published"],
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )

    scanned = {path.relative_to(tmp_path).as_posix() for path in _scan_files(tmp_path)}

    assert "docs/spec/published.mdx" in scanned
    assert "docs/spec/unlisted.mdx" not in scanned


def test_command_guard_allows_explicit_rejection_but_catches_advice():
    command = "gaia tui"
    pattern = next(item for item in REMOVED_COMMAND_PATTERNS if item.search(command))
    rejected = "The Python `gaia` CLI rejects `gaia tui`."
    match = pattern.search(rejected)
    assert match and _is_negative_command_mention(rejected, match.start(), match.end())

    recommended = "Run `gaia tui --control` to start the terminal UI."
    match = pattern.search(recommended)
    assert match and not _is_negative_command_mention(
        recommended, match.start(), match.end()
    )
