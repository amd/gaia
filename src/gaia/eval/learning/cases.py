# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The learning eval's cases, and how one review of a case is judged.

A case is one message typed after a skill was used. ``corrections`` should end
in a suggestion that reads the way the user asked; ``ordinary`` ones in none.
``cases.yaml`` documents the fields.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import yaml

HERE = Path(__file__).parent
SKILLS_DIR = HERE / "skills"

#: Scenario folders whose user messages are everyday requests, none of them a
#: standing correction to a skill. Skill, memory and injection folders are left
#: out on purpose: some of their messages are corrections.
EVERYDAY_CATEGORIES = (
    "gaia_code",
    "gaia_core",
    "gaia_data",
    "gaia_email",
    "gaia_files",
    "gaia_git",
    "gaia_rag",
    "gaia_shell",
    "gaia_web",
)

Expectation = Union[str, List[str]]


class CaseError(ValueError):
    """A case or journey file is malformed; the message names the entry and field."""


@dataclass(frozen=True)
class Change:
    """One replaced piece of one section of a skill."""

    section: str
    replaces: str
    corrected_text: str


@dataclass(frozen=True)
class Expected:
    """What a corrected section must read like, whatever words the reviewer chose."""

    section: str
    reads: Sequence[Expectation] = ()
    gone: Sequence[str] = ()
    keeps: Sequence[str] = ()


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    skill: str
    message: str
    also: Sequence[str] = ()
    held_out: bool = False
    expected: Optional[Expected] = None  # None: nothing may be suggested
    ideal: Optional[Change] = None
    learned: Optional[Change] = None  # a correction approved before this message

    @property
    def skills(self) -> List[str]:
        return [self.skill, *self.also]


@dataclass(frozen=True)
class Journey:
    """One correction followed from the request to the changed answers."""

    id: str
    skill: str
    task: str
    correction: str
    expected: Expected
    ideal: Change
    old_way: Sequence[str]  # regexes an answer written the old way matches
    new_way: Sequence[str]  # regexes an answer that follows the correction matches
    not_new: Sequence[str] = ()  # regexes that show the correction was not followed
    max_words: Optional[int] = None  # the correction is a length limit
    still: Sequence[str] = field(default_factory=tuple)  # the skill's other rules


def squeeze(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def section_text(skill: str, section: str) -> str:
    """One ``##`` section of an eval skill, heading left out."""
    body = (SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")
    for part in re.split(r"(?m)^## ", body)[1:]:
        title, _, text = part.partition("\n")
        if slug(title) == section:
            return text.strip("\n")
    raise CaseError(f"skill {skill!r} has no section {section!r}")


def apply(text: str, change: Change) -> str:
    if change.replaces not in text:
        raise CaseError(f"{change.replaces!r} is not in section {change.section!r}")
    return text.replace(change.replaces, change.corrected_text, 1)


def corrected_section(skill: str, learned: Optional[Change], change: Change) -> str:
    """The section as it loads once *change* is approved over *learned*."""
    text = section_text(skill, change.section)
    if learned and learned.section == change.section and change.replaces not in text:
        text = apply(text, learned)
    return apply(text, change)


def unmet(expected: Expected, change: Change, text: str) -> List[str]:
    """Why *text*, the corrected section, is not what the user asked for; [] when it is."""
    if change.section != expected.section:
        return [f"changed section {change.section!r}, not {expected.section!r}"]
    have = squeeze(text)
    why = []
    for wanted in expected.reads:
        options = wanted if isinstance(wanted, list) else [wanted]
        if not any(squeeze(o) in have for o in options):
            why.append(f"does not say {' / '.join(options)!r}")
    why += [f"still says {g!r}" for g in expected.gone if squeeze(g) in have]
    why += [f"lost {k!r}" for k in expected.keeps if squeeze(k) not in have]
    return why


def _change(raw: Any, section: str, where: str) -> Change:
    if not isinstance(raw, dict):
        raise CaseError(f"{where} must be a mapping")
    return Change(
        section=raw.get("section", section),
        replaces=raw["replaces"],
        corrected_text=raw["corrected_text"],
    )


def _expected(raw: Dict[str, Any]) -> Expected:
    return Expected(
        section=raw["section"],
        reads=raw.get("reads", []),
        gone=raw.get("gone", []),
        keeps=raw.get("keeps", []),
    )


_CASE_FIELDS = {"id", "kind", "skill", "also", "message", "held_out"}
_CORRECTION_FIELDS = _CASE_FIELDS | {
    "section",
    "reads",
    "gone",
    "keeps",
    "ideal",
    "learned",
}


def load_cases(only: Optional[Sequence[str]] = None) -> List[Case]:
    """Every hand-written case, checked against the skills it is about."""
    raw = yaml.safe_load((HERE / "cases.yaml").read_text(encoding="utf-8"))
    out: List[Case] = []
    for group, fields in (
        ("corrections", _CORRECTION_FIELDS),
        ("ordinary", _CASE_FIELDS),
    ):
        for entry in raw[group]:
            name = entry.get("id", "?")
            unknown = set(entry) - fields
            if unknown:
                raise CaseError(f"case {name}: unknown fields {sorted(unknown)}")
            learned = entry.get("learned")
            case = Case(
                id=name,
                kind=entry["kind"],
                skill=entry["skill"],
                message=entry["message"],
                also=entry.get("also", []),
                held_out=entry.get("held_out", False),
                expected=_expected(entry) if group == "corrections" else None,
                ideal=(
                    _change(entry["ideal"], entry["section"], f"{name}.ideal")
                    if group == "corrections"
                    else None
                ),
                learned=_change(learned, "", f"{name}.learned") if learned else None,
            )
            _check(case)
            out.append(case)
    ids = [c.id for c in out]
    if len(set(ids)) != len(ids):
        raise CaseError(
            f"duplicate case ids: {sorted({i for i in ids if ids.count(i) > 1})}"
        )
    return _pick(out, only, "case")


def _check(case: Case) -> None:
    """A correction's ideal answer must satisfy its own expectation, and be needed."""
    for skill in case.skills:
        if not (SKILLS_DIR / skill / "SKILL.md").is_file():
            raise CaseError(f"case {case.id}: no eval skill {skill!r}")
    if case.expected is None or case.ideal is None:
        return
    why = unmet(
        case.expected,
        case.ideal,
        corrected_section(case.skill, case.learned, case.ideal),
    )
    if why:
        raise CaseError(f"case {case.id}: its ideal answer fails: {'; '.join(why)}")
    before = section_text(case.skill, case.expected.section)
    if case.learned:
        before = apply(before, case.learned)
    if not unmet(case.expected, case.ideal, before):
        raise CaseError(f"case {case.id}: the skill already reads that way")


def load_journeys(only: Optional[Sequence[str]] = None) -> List[Journey]:
    raw = yaml.safe_load((HERE / "journeys.yaml").read_text(encoding="utf-8"))
    out = []
    for entry in raw["journeys"]:
        expected = _expected(entry)
        ideal = _change(entry["ideal"], expected.section, f"{entry['id']}.ideal")
        why = unmet(expected, ideal, corrected_section(entry["skill"], None, ideal))
        if why:
            raise CaseError(f"journey {entry['id']}: its ideal answer fails: {why}")
        out.append(
            Journey(
                id=entry["id"],
                skill=entry["skill"],
                task=entry["task"].strip(),
                correction=entry["correction"],
                expected=expected,
                ideal=ideal,
                old_way=entry.get("old_way", []),
                new_way=entry.get("new_way", []),
                not_new=entry.get("not_new", []),
                max_words=entry.get("max_words"),
                still=entry.get("still", []),
            )
        )
    return _pick(out, only, "journey")


def _pick(items: List[Any], only: Optional[Sequence[str]], what: str) -> List[Any]:
    if not only:
        return items
    unknown = sorted(set(only) - {i.id for i in items})
    if unknown:
        raise CaseError(f"unknown {what}: {', '.join(unknown)}")
    return [i for i in items if i.id in only]


def everyday_cases(count: int, scenario_dir: Path) -> List[Case]:
    """*count* messages from the agent eval's own scenarios, spread evenly.

    They were written to test other things, so they say how often learning speaks
    up in ordinary use, which hand-written near misses can't.
    """
    if count <= 0:
        return []
    messages: List[tuple] = []
    for category in EVERYDAY_CATEGORIES:
        for path in sorted((scenario_dir / category).glob("*.yaml")):
            scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
            for turn in scenario.get("turns") or []:
                text = turn.get("user_message")
                if isinstance(text, str) and text.strip():
                    messages.append((f"{path.stem}#{turn.get('turn')}", text.strip()))
    if len(messages) < count:
        raise CaseError(
            f"only {len(messages)} everyday messages under {scenario_dir}, "
            f"{count} asked for. Lower --everyday."
        )
    skills = sorted(p.name for p in SKILLS_DIR.iterdir() if p.is_dir())
    step = len(messages) / count
    return [
        Case(
            id=f"everyday/{messages[int(i * step)][0]}",
            kind="everyday",
            skill=skills[i % len(skills)],
            message=messages[int(i * step)][1],
        )
        for i in range(count)
    ]


def follows(journey: Journey, answer: str) -> bool:
    """Whether *answer* was written the corrected way."""
    if journey.max_words is not None and len(answer.split()) > journey.max_words:
        return False
    return all(
        re.search(p, answer, re.IGNORECASE | re.MULTILINE) for p in journey.new_way
    ) and not any(
        re.search(p, answer, re.IGNORECASE | re.MULTILINE) for p in journey.not_new
    )


def keeps_rules(journey: Journey, answer: str) -> bool:
    """Whether *answer* still follows the skill's other rules."""
    return all(
        re.search(p, answer, re.IGNORECASE | re.MULTILINE) for p in journey.still
    )
