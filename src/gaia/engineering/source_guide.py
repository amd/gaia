# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Rank public source paths for a repair without requesting a model exploration turn."""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import PurePosixPath

from gaia.engineering.candidate import SAFE_PATH, SHA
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


def guide(repository: Repository, base: str, problem: str) -> str:
    """Path suggestions are deterministic hints. Do not consult a grader or another revision."""
    if not SHA.fullmatch(base):
        raise ValueError("Invalid source revision")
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
    frequency = Counter()
    for path in paths.splitlines():
        if (
            not SAFE_PATH.fullmatch(path)
            or any(
                segment in path
                for segment in (
                    "/tests/",
                    "/__tests__/",
                    "/locales/",
                    "/visual/",
                    "/eval/",
                )
            )
            or path.endswith((".spec.ts", ".test.tsx", ".test.ts", ".gen.ts"))
        ):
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
    bonus = Counter()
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
    hits = {}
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
    locations = []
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
