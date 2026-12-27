# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp composes learned skill changes exactly as the Python agent does.

Both agents read the same ``skill_deltas`` rows, so the same skill and rows must
give the same text in each. This file is the Python half: it computes the
expected results and holds ``tests/fixtures/skill_overlay_cases.json`` to them.
``cpp/tests/test_skill_overlay.cpp`` runs the same cases through the C++ port.

Regenerate after a deliberate change to the overlay::

    GAIA_WRITE_FIXTURES=1 python -m pytest tests/unit/test_cpp_skill_overlay_fixture.py
"""

import json
import os
import re
from pathlib import Path

from gaia.agents.base.skill_deltas import SkillDelta, resolve_skill_body
from gaia.skills.sections import (
    find_section,
    find_snippet_spans,
    parse_sections,
    section_digest,
    slugify_heading,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "skill_overlay_cases.json"

SKILL = """Use this when the user asks for a morning brief.

## Brief shape

Open with the three most urgent items, then
list the rest by sender.

## Commands

Run `gh issue list --limit 20` to read the backlog.
Run `gh pr list` after it.

```markdown
# Not a heading
## Also not a heading
```

## Sign-off

End with one line on what to do next.
"""

BODIES = [
    SKILL,
    "",
    "No headings at all, just a paragraph.\n",
    "# Title\n\nIntro.\n\n## Steps\n\n1. One\n\n## Steps\n\n2. Two\n\n### Steps\n\n3. Three\n",
    "## `load_skill` and **bold** [docs](https://example.com/x)\n\nBody.\n",
    "#NoSpace\n####### seven\n#  \n# \n## Trailing spaces   \n\ttext\n",
    "Intro\r\n\r\n## Windows heading\r\n\r\nBody line\r\n",
    "~~~\n# inside tildes\n```\n# still inside\n~~~\n# Outside\n",
    "```python\n# comment\n",
    "   ```\n# fenced with indent\n   ```\n    ```\n# After\n",
    "`` ` ``\n# Inline code is not a fence\n```a`b\n# Backtick in info is not a fence\n",
    "\u00a0\n## Caf\u00e9 \u2014 r\u00e9sum\u00e9\n\n\u65e5\u672c\u8a9e\u306e\u672c\u6587\u3002\n\n## \u65e5\u672c\u8a9e\n\nMore.\n",
    "# \u212aelvin and \u0130stanbul\n\nText.\n",
    "## " + "Very long heading " * 8 + "\n\nBody.\n",
    "```\n# in a fence\n```\u00a0\u3000\n# Out\n",
    "```\n# in a fence\n```\u200b\n# Still in: a zero-width space is not blank\n",
    "\u3000\u2028\x1c\u0085\n# After a preamble of odd blanks\n\nText.\n",
    "\u200b\n# After a preamble that only looks blank\n",
]

HEADINGS = [
    "What the grant allows",
    "Brief_Shape",
    "  spaced   out  ",
    "`code` *emph* __strong__",
    "[link text](http://x.y/z) tail",
    "[not a link] (gap)",
    "[open](never closed",
    "--- dashes ---",
    "",
    "\u65e5\u672c\u8a9e",
    "\u212aelvin \u0130stanbul",
    "A" * 80,
    "x" * 63 + "-y",
]

SNIPPETS = [
    ("alpha beta gamma", "beta"),
    ("aaa", "aa"),
    ("one two\nthree four", "two three"),
    ("one  two\t\n three", "one two three"),
    ("one two three one\ntwo three", "one two three"),
    ("nothing here", "absent words"),
    ("text", ""),
    ("text", "   "),
    ("a\u00a0b a b", "a b"),
    ("a\u00a0b", "a b"),
    ("caf\u00e9 au\nlait, caf\u00e9  au lait", "caf\u00e9 au lait"),
    ("x one two", "  one   two  "),
    ("ab ab ab", "ab ab"),
    ("a\u3000b", "a b"),
    ("a\u2028b\u0085c\u2003d", "a b c d"),
    ("a\x1cb\x1fc\x0bd\x0ce", "a b c d e"),
    ("a\u200bb", "a b"),
    ("a\ufeffb a\u180eb", "a b"),
]

# Lengths either side of SHA-256's padding boundaries, and line endings the digest reads as one.
DIGEST_TEXTS = [
    *("x" * n for n in (0, 1, 55, 56, 57, 63, 64, 65, 119, 120, 121, 1000)),
    "a\r\nb\rc\nd\r\r\ne",
    "caf\u00e9 \u65e5\u672c\u8a9e",
]


def _row(
    delta_id, kind, section, payload, created, *, body=SKILL, digest=None, **extra
):
    anchored = find_section(parse_sections(body), section)
    row = {
        "id": delta_id,
        "base_name": "morning-brief",
        "scope": "installed:gaia",
        "kind": kind,
        "anchor_section": section,
        "anchor_digest": digest or (anchored.digest if anchored else "sha256:none"),
        "payload": payload,
        "provenance": {"source": "user_instruction"},
        "status": "active",
        "superseded_by": None,
        "created_at": created,
        "approved_at": created,
    }
    row.update(extra)
    return row


RESOLVE = [
    ("no deltas", SKILL, []),
    (
        "snippet",
        SKILL,
        [
            _row(
                "d1",
                "replace_snippet",
                "commands",
                {"old": "--limit 20", "new": "--limit 50"},
                "2026-01-01T00:00:00",
            )
        ],
    ),
    (
        "snippet quoted across a line wrap",
        SKILL,
        [
            _row(
                "d1",
                "replace_snippet",
                "brief-shape",
                {
                    "old": "urgent items, then list the rest",
                    "new": "urgent items, then group the rest",
                },
                "2026-01-01T00:00:00",
            )
        ],
    ),
    (
        "whole section, latest wins",
        SKILL,
        [
            _row(
                "d1",
                "replace_section",
                "sign-off",
                {"body": "## Sign-off\n\nFirst rewrite.\n"},
                "2026-01-01T00:00:00",
            ),
            _row(
                "d2",
                "replace_section",
                "sign-off",
                {"body": "## Sign-off\n\nSecond rewrite.\n"},
                "2026-01-02T00:00:00",
            ),
        ],
    ),
    (
        "same timestamp orders by id",
        SKILL,
        [
            _row(
                "b",
                "replace_section",
                "sign-off",
                {"body": "## Sign-off\n\nFrom b.\n"},
                "2026-01-01T00:00:00",
            ),
            _row(
                "a",
                "replace_section",
                "sign-off",
                {"body": "## Sign-off\n\nFrom a.\n"},
                "2026-01-01T00:00:00",
            ),
        ],
    ),
    (
        "section then snippet on top",
        SKILL,
        [
            _row(
                "d1",
                "replace_section",
                "commands",
                {"body": "## Commands\n\nRun `gh issue list` only.\n"},
                "2026-01-01T00:00:00",
            ),
            _row(
                "d2",
                "replace_snippet",
                "commands",
                {"old": "only", "new": "first"},
                "2026-01-02T00:00:00",
            ),
        ],
    ),
    (
        "drop beats everything on its section",
        SKILL,
        [
            _row(
                "d1",
                "replace_snippet",
                "sign-off",
                {"old": "one line", "new": "two lines"},
                "2026-01-01T00:00:00",
            ),
            _row("d2", "drop_section", "sign-off", {}, "2026-01-02T00:00:00"),
        ],
    ),
    (
        "stale drop and stale rewrite keep the authored text",
        SKILL,
        [
            _row(
                "d1",
                "drop_section",
                "sign-off",
                {},
                "2026-01-01T00:00:00",
                digest="sha256:changed",
            ),
            _row(
                "d2",
                "replace_section",
                "commands",
                {"body": "## Commands\n\nGone.\n"},
                "2026-01-02T00:00:00",
                digest="sha256:changed",
            ),
        ],
    ),
    (
        "orphaned, unknown kind, missing snippet",
        SKILL,
        [
            _row(
                "d1",
                "replace_snippet",
                "no-such-section",
                {"old": "a", "new": "b"},
                "2026-01-01T00:00:00",
            ),
            _row(
                "d2", "append_section", "commands", {"body": "x"}, "2026-01-02T00:00:00"
            ),
            _row(
                "d3",
                "replace_snippet",
                "commands",
                {"old": "text that is not there", "new": "b"},
                "2026-01-03T00:00:00",
            ),
        ],
    ),
    (
        "staged, archived and superseded rows are inert",
        SKILL,
        [
            _row(
                "d1",
                "replace_snippet",
                "commands",
                {"old": "--limit 20", "new": "--limit 1"},
                "2026-01-01T00:00:00",
                status="staged",
            ),
            _row(
                "d2",
                "replace_snippet",
                "commands",
                {"old": "--limit 20", "new": "--limit 2"},
                "2026-01-02T00:00:00",
                status="archived",
            ),
            _row(
                "d3",
                "replace_snippet",
                "commands",
                {"old": "--limit 20", "new": "--limit 3"},
                "2026-01-03T00:00:00",
                superseded_by="d4",
            ),
        ],
    ),
    (
        "preamble of a body with no headings",
        BODIES[2],
        [
            _row(
                "d1",
                "replace_section",
                "_preamble",
                {"body": "A new paragraph.\n"},
                "2026-01-01T00:00:00",
                body=BODIES[2],
            )
        ],
    ),
    (
        "duplicate headings are told apart",
        BODIES[3],
        [
            _row(
                "d1",
                "replace_snippet",
                "steps-2",
                {"old": "2. Two", "new": "2. Deux"},
                "2026-01-01T00:00:00",
                body=BODIES[3],
            )
        ],
    ),
    (
        "snippet replaced everywhere it appears in the section",
        "## A\n\nrun it, then run it again\n\n## B\n\nrun it\n",
        [
            _row(
                "d1",
                "replace_snippet",
                "a",
                {"old": "run it", "new": "try it"},
                "2026-01-01T00:00:00",
                body="## A\n\nrun it, then run it again\n\n## B\n\nrun it\n",
            )
        ],
    ),
    (
        "non-ASCII text",
        BODIES[11],
        [
            _row(
                "d1",
                "replace_snippet",
                "section",
                {"old": "More.", "new": "\u3082\u3063\u3068\u3002"},
                "2026-01-01T00:00:00",
                body=BODIES[11],
            )
        ],
    ),
    (
        "values that are not text are skipped, numbers included",
        SKILL,
        [
            _row(
                "d1",
                "replace_section",
                "sign-off",
                {"body": None},
                "2026-01-01T00:00:00",
            ),
            _row(
                "d2",
                "replace_snippet",
                "commands",
                {"old": "--limit 20", "new": True},
                "2026-01-02T00:00:00",
            ),
            _row(
                "d3",
                "replace_snippet",
                "commands",
                {"old": ["--limit 20"], "new": "x"},
                "2026-01-03T00:00:00",
            ),
            _row(
                "d4",
                "replace_snippet",
                "commands",
                {"old": "20", "new": 50},
                "2026-01-04T00:00:00",
            ),
            _row(
                "d5",
                "replace_snippet",
                "brief-shape",
                {"old": "three", "new": {"n": 5}},
                "2026-01-05T00:00:00",
            ),
        ],
    ),
    (
        "a payload that is not an object is skipped",
        SKILL,
        [
            _row(
                "d1",
                "replace_section",
                "sign-off",
                ["not", "an", "object"],
                "2026-01-01T00:00:00",
            ),
            _row(
                "d2", "replace_snippet", "commands", "just text", "2026-01-02T00:00:00"
            ),
            _row(
                "d3",
                "replace_snippet",
                "commands",
                {"old": "gh pr list", "new": "gh pr status"},
                "2026-01-03T00:00:00",
            ),
        ],
    ),
    (
        "a missing key reads as empty text",
        SKILL,
        [
            _row(
                "d1",
                "replace_snippet",
                "commands",
                {"old": " after it"},
                "2026-01-01T00:00:00",
            ),
            _row(
                "d2", "replace_snippet", "commands", {"new": "x"}, "2026-01-02T00:00:00"
            ),
        ],
    ),
]


def _bytes_at(text: str, index: int) -> int:
    return len(text[:index].encode("utf-8"))


def build_cases() -> dict:
    sections = []
    for body in BODIES:
        sections.append(
            {
                "body": body,
                "sections": [
                    {
                        "slug": s.slug,
                        "level": s.level,
                        "heading": s.heading,
                        "text": s.text,
                        "digest": s.digest,
                    }
                    for s in parse_sections(body)
                ],
            }
        )
    slugs = [{"heading": h, "slug": slugify_heading(h)} for h in HEADINGS]
    snippets = [
        {
            "text": text,
            "snippet": snippet,
            "spans": [
                [_bytes_at(text, a), _bytes_at(text, b)]
                for a, b in find_snippet_spans(text, snippet)
            ],
        }
        for text, snippet in SNIPPETS
    ]
    resolve = []
    for name, body, rows in RESOLVE:
        deltas = [SkillDelta.from_row(r) for r in rows]
        resolved = resolve_skill_body(body, deltas)
        resolve.append(
            {
                "name": name,
                "body": body,
                "rows": rows,
                "resolved": resolved.body,
                "applied": resolved.applied,
                "notes": [[n.delta_id, n.section, n.outcome] for n in resolved.notes],
            }
        )
    digests = [{"text": t, "digest": section_digest(t)} for t in DIGEST_TEXTS]
    return {
        "digests": digests,
        "sections": sections,
        "slugs": slugs,
        "snippets": snippets,
        "resolve": resolve,
    }


def test_the_fixture_gaiacpp_is_held_to_is_what_python_computes():
    cases = build_cases()
    if os.environ.get("GAIA_WRITE_FIXTURES"):
        FIXTURE.write_text(
            json.dumps(cases, indent=1, ensure_ascii=True) + "\n", encoding="utf-8"
        )
    assert (
        FIXTURE.exists()
    ), f"{FIXTURE} is missing. Run this test with GAIA_WRITE_FIXTURES=1 to write it."
    stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert stored == cases, (
        "The Python overlay no longer gives what gaiacpp is tested against. If the "
        "change is meant, run this test with GAIA_WRITE_FIXTURES=1, then update "
        "cpp/src/skill_overlay.cpp until cpp/tests/test_skill_overlay.cpp passes."
    )


def test_gaiacpp_reads_the_scopes_the_python_flagship_saves_under():
    """A correction is stored under the flagship's agent id, or its class name
    on older installs. gaiacpp reading any other scope would find nothing."""
    repo = Path(__file__).resolve().parents[2]
    cpp = (repo / "cpp" / "agents" / "gaiacpp" / "gaia_agent.cpp").read_text(
        encoding="utf-8"
    )
    declared = re.search(
        r"learnedSkillScopes\(\) \{\s*static const std::vector<std::string> scopes = \{([^}]*)\};",
        cpp,
    )
    assert (
        declared
    ), "GaiaAgent::learnedSkillScopes() is no longer where this test reads it"
    scopes = re.findall(r'"([^"]+)"', declared.group(1))

    flagship = (
        repo / "hub" / "agents" / "gaia" / "python" / "gaia_reference" / "agent.py"
    ).read_text(encoding="utf-8")
    agent_id = re.search(r'namespaced_agent_id: Optional\[str\] = "([^"]+)"', flagship)
    assert (
        agent_id
    ), "the flagship's namespaced_agent_id is no longer where this test reads it"
    assert re.search(r"^class GaiaAgent\(", flagship, re.M)
    assert scopes == [agent_id.group(1), "GaiaAgent"]


def test_the_cases_cover_every_outcome_the_overlay_reports():
    outcomes = {note[2] for case in build_cases()["resolve"] for note in case["notes"]}
    assert outcomes >= {
        "applied",
        "orphaned",
        "stale",
        "snippet_not_found",
        "unknown_kind",
        "superseded",
        "malformed_payload",
    }
