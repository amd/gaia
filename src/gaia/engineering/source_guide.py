# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Rank public source paths for a repair without requesting a model exploration turn."""

from __future__ import annotations

import ast
import math
import re
from collections import Counter
from pathlib import PurePosixPath

from gaia.engineering.candidate import MAX_FILE, SAFE_PATH, SHA, Candidate
from gaia.engineering.repository import Repository

# No trace payloads or excerpts. Rank tracked production paths from a pinned
# public revision using the task's words, file names and quoted identifiers.
_COMMON = set(
    "gaia github test tests testing local synthetic source case problem exercise "
    "request response agent agentic framework assistant amd result results status "
    "error failed false true none null example check using should include before after "
    "file files application code add fix user first without then find data from work "
    "only already public have that this with these when update field".split()
)


def _words(value):
    parts = re.findall(
        r"[a-z][a-z0-9]+", re.sub("([a-z])([A-Z])", r"\1 \2", value).lower()
    )
    return {
        word.rstrip("s") if len(word) > 4 else word
        for word in parts
        if len(word) >= 3 and word not in _COMMON
    }


def _production(path: str) -> bool:
    excluded = ("/tests/", "/__tests__/", "/locales/", "/visual/", "/eval/")
    return (
        SAFE_PATH.fullmatch(path) is not None
        and not any(part in path for part in excluded)
        and not path.endswith((".spec.ts", ".test.tsx", ".test.ts", ".gen.ts"))
    )


def named_sources(problem: str) -> list[str]:
    """Distinct production paths in the synthetic or explicitly public brief."""
    return list(
        dict.fromkeys(
            path
            for path in re.findall(
                r"\b(?:src/gaia|hub/skills|cpp)/[\w./-]*\.\w+\b", problem
            )
            if _production(path)
        )
    )


def _definition_ranges(repository: Repository, base: str, problem: str) -> str:
    """Locate named Python functions without copying source into the task."""
    paths = [path for path in named_sources(problem) if path.endswith(".py")][:4]
    if not paths:
        return ""
    git = ("--git-dir", str(repository.repo))
    entries = repository.git(*git, "ls-tree", "-l", base, "--", *paths)
    prose = problem
    for path in paths:
        prose = prose.replace(path, "")
    identifiers = set(re.findall(r"\b[A-Za-z_]\w{2,63}\b", prose))
    locations = []
    for entry in entries.splitlines():
        header, _, path = entry.partition("\t")
        mode, kind, blob, size = header.split()
        if path not in paths or mode not in ("100644", "100755") or kind != "blob":
            continue
        if int(size) > MAX_FILE:
            continue
        source = repository.git(*git, "cat-file", "blob", blob, raw=True)
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            # The syntax error itself may be the defect. Do not include
            # exception text, which could quote an entire source line.
            locations.append(f"{path} has invalid syntax near line {exc.lineno}")
            continue
        spans = sorted(
            (node.lineno, node.end_lineno, node.name)
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in identifiers
        )
        if spans:
            lines = [f"{name} lines {start}-{end}" for start, end, name in spans[:5]]
            locations.append(f"{path} " + ", ".join(lines))
        elif 0 < len(source.splitlines()) <= 50:
            locations.append(f"{path} lines 1-{len(source.splitlines())}")
    if not locations:
        return ""
    return (
        "\nStart with file_read on these ranges in the pinned revision. "
        "Read them together before searching.\n- " + "\n- ".join(locations)
    )


def correction_guide(snapshot: Candidate) -> str:
    """Point at the worker's own edits. Never copy diff lines or test diagnostics."""
    ranges: dict[str, list[str]] = {name: [] for name in snapshot.files}
    path = None
    new_file = False
    for line in snapshot.diff.split("\n"):
        if line.startswith("diff --git "):
            path = line.rpartition(" b/")[2]
            new_file = False
        elif line.startswith("new file mode "):
            new_file = True
        elif path is not None and path in ranges and len(ranges[path]) < 5:
            hunk = re.match(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if hunk:
                before, after = int(hunk[1] or 1), int(hunk[3] or 1)
                start = max(1, int(hunk[2]))
                span = f"{start}-{start + max(1, after) - 1}"
                # The correction only sees the current worktree. Identify
                # additions to existing tests without sending old or new text.
                if path.startswith("tests/unit/") and path.endswith(".py"):
                    if new_file:
                        span += " (new test)"
                    elif after != before:
                        span += f" ({after - before:+d} in existing test)"
                ranges[path].append(span)

    locations = [
        name + (" lines " + ", ".join(spans) if spans else "")
        for name, spans in ranges.items()
    ]
    return (
        "\nStart with file_read on your existing edits in the tested worktree. "
        "Read the regression and its implementation together before searching.\n- "
        + "\n- ".join(locations)
    )


def guide(repository: Repository, base: str, problem: str) -> str:
    """Path suggestions are deterministic hints. Do not consult a grader or another revision."""
    if not SHA.fullmatch(base):
        raise ValueError("Invalid source revision")
    if ranges := _definition_ranges(repository, base, problem):
        return ranges
    git = ("--git-dir", str(repository.repo))
    paths = repository.git(
        *git,
        "ls-tree",
        "-r",
        "--name-only",
        base,
        "--",
        "src/gaia",
        "cpp",
        "hub/skills",
    )
    words = _words(problem)
    candidates = {}
    frequency: Counter[str] = Counter()
    for path in paths.splitlines():
        if not _production(path):
            continue
        name = PurePosixPath(path)
        leaf = _words(name.stem)
        matches = (leaf | _words(name.parent.name)) & words
        candidates[path] = (matches, leaf)
        frequency.update(matches)
    if not candidates:
        return ""
    scores = {}
    for path, (matched, leaf) in candidates.items():
        scores[path] = (
            sum(
                (1 if word in leaf else 0.35)
                * math.log(len(candidates) / frequency[word])
                for word in matched
            )
            / max(1, len(leaf)) ** 0.45
        )
        if path in problem:
            scores[path] += 30

    # Short module summaries often name the shared operation, even if the
    # reported payload fields are still missing from its implementation.
    headers = repository.git(
        *git,
        "grep",
        "-I",
        "-n",
        "-E",
        '^("""|// |/\\*\\* )[A-Z]',
        base,
        "--",
        "src/gaia",
        "cpp",
        allow_no_match=True,
    )
    terms = re.findall(r"[a-z]+", problem.lower())
    phrases = {
        tuple(terms[i : i + n])
        for n in (4, 5)
        for i in range(len(terms) - n + 1)
        if _words(" ".join(terms[i : i + n]))
    }
    bonus: Counter[str] = Counter()
    for line in headers.splitlines():
        parts = line.split(":", 3)
        if len(parts) != 4:
            continue
        _, path, number, content = parts
        if path not in candidates or not number.isdigit() or int(number) > 12:
            continue
        tokens = re.findall(r"[a-z]+", content.lower())
        for n in (5, 4):
            if any(
                tuple(tokens[i : i + n]) in phrases for i in range(len(tokens) - n + 1)
            ):
                bonus[path] = max(bonus[path], (n - 2) * 11)
                break
    scores.update({p: scores[p] + n for p, n in bonus.items()})
    symbols = list(
        dict.fromkeys(
            word
            for word in re.findall(r"\b[a-zA-Z]\w{2,50}\b", problem)
            if "_" in word and not word.isupper()
        )
    )[:8]
    symbols.extend(
        f"def {s}"
        for s in re.findall(r"\x60([a-z][a-z0-9]{3,32})\x60", problem)
        if s not in _COMMON
    )
    symbols = list(dict.fromkeys(symbols))[:10]
    hits: dict[str, dict[str, str]] = {}
    if symbols:
        args = [flag for name in symbols for flag in ("-e", name)]
        lines = repository.git(
            *git,
            "grep",
            "-I",
            "-n",
            "-w",
            "-F",
            *args,
            base,
            "--",
            "src/gaia",
            "cpp",
            "hub/skills",
            allow_no_match=True,
        )
        for line in lines.splitlines():
            parts = line.split(":", 3)
            if len(parts) != 4:
                continue
            _, path, number, content = parts
            if path not in candidates or not number.isdigit():
                continue
            for symbol in symbols:
                if symbol in content:
                    found = hits.setdefault(path, {})
                    if "def " + symbol + "(" in content or symbol not in found:
                        found[symbol] = number
        frequency = Counter(symbol for by_name in hits.values() for symbol in by_name)
        for path, matches in hits.items():
            scores[path] += max(
                4.0,
                sum(1.3 * math.log(len(candidates) / frequency[s]) for s in matches),
            )
    locations: list[str] = []
    threshold = max(3.5, max(scores.values()) * 0.65)
    for path in sorted(scores, key=lambda p: (-scores[p], p)):
        if len(locations) >= 4 or scores[path] < threshold:
            break
        if locations and path not in hits and path not in problem:
            continue
        numbers = list(dict.fromkeys(hits.get(path, {}).values()))[:4]
        locations.append(
            path + (" near lines " + ", ".join(numbers) if numbers else "")
        )
    if not locations:
        return ""
    return "\nLikely locations in this revision (verify relevance):\n- " + "\n- ".join(
        locations
    )
