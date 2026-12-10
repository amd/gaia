# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Per-turn file provenance and delivered readback evidence.

This records tool facts, not filesystem guesses or model self-attestation.
Reading every byte establishes observation, not semantic extraction recall.
"""

from __future__ import annotations

import ast
import ntpath
import os
import re
import stat
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Collection
from urllib.parse import unquote, urlparse

from gaia.agents.base.text_task import instruction_part
from gaia.agents.base.tool_outcome import tool_result_dict
from gaia.home import gaia_home

WRITE_TOOLS = frozenset(
    {
        "write_file",
        "save_extracted_items",
        "write_markdown_file",
        "write_python_file",
        "edit_file",
        "edit_python_file",
        "replace_function",
    }
)
READ_TOOLS = frozenset({"read_file", "read_python_file", "read_markdown_file"})
#: Tools that run code or fetch a file, and so can leave one on disk.
_OTHER_SAVERS = frozenset(
    {"run_python", "execute_python_file", "run_shell_command", "download_file"}
)
SIDE_EFFECT_PATHS = {
    "transcribe_media": ("transcript_path",),
    "refine_transcript": ("refined_path", "output_path"),
    "analyze_transcript": ("analysis_path", "output_path"),
    "export_transcript": ("export_path", "output_path"),
    "take_screenshot": ("file_path", "output_path", "path"),
    "text_to_speech": ("file_path", "output_path", "audio_path"),
    # Not script_path: the tool wrote the script from the document, and
    # checking its figures against what the agent read would find no source.
    "dictate_document": ("audio_path", "file_path"),
    "generate_image": ("file_path", "output_path", "image_path", "saved_to"),
    "generate_music": ("audio_path", "saved_to"),
    "generate_sound_effect": ("audio_path", "saved_to"),
}
_EXEC_TOOLS = frozenset({"run_python", "execute_python_file", "run_shell_command"})
#: Tools that replace a stretch of text the call itself gives, old and new.
_IN_PLACE_EDITS = frozenset({"edit_file", "edit_python_file", "replace_function"})
#: Where a tool this ledger does not know by name reports the file it saved.
_SAVED_PATH_KEYS = (
    "output_path",
    "file_path",
    "path",
    "saved",
    "saved_to",
    "saved_path",
    "output_file",
)
_UNOBSERVABLE = object()
# File systems date writes by a coarse clock that trails time.time_ns().
_FILE_CLOCK_SLACK_NS = 20_000_000
_BINARY_SUFFIXES = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".ico",
        ".tiff",
        ".wav",
        ".mp3",
        ".ogg",
        ".flac",
        ".m4a",
        ".mp4",
        ".mov",
        ".webm",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".zip",
        ".gz",
        ".tar",
        ".bin",
    }
)
_CODE_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".go",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".java",
        ".cs",
        ".rb",
        ".sh",
        ".ps1",
        ".swift",
        ".kt",
    }
)
_FENCES = re.compile(r"```.*?```", re.DOTALL)
# The verb must be an instruction, never a noun ("the store") or a question topic.
_SAVE_REQUEST = re.compile(
    r"(?:^|\band\b|\bthen\b|[,;:]|\b(?:can|could|would|will)\s+you\b|\byou\s+to\b|"
    r"\bplease\b)\s*(?:(?:please|also|now|just|then|and|kindly|ok(?:ay)?|so),?\s+)*"
    r"\b(save|write|export|store|put|copy|extract|create|make|generate)\b",
    re.I,
)
# These verbs store by themselves; the others name a target only via "to/into".
_STORAGE_VERBS = frozenset({"save", "export", "store"})
_CREATE_VERBS = frozenset({"create", "make", "generate"})
_OUTPUT_PREPOSITION = re.compile(r"\b(?:to|into)\s+", re.I)
_PUT_PREPOSITION = re.compile(r"\b(?:in|into)\s+", re.I)
_NAMED_FILE = re.compile(
    r"^\s*(?:(?:a|an|the|new)\s+)?(?:[\w-]+\s+)?file\s+(?:called\s+|named\s+)?",
    re.I,
)
# An explicit file or disk object, before any relative clause describing code.
_FILE_OBJECT = re.compile(
    r"^\s*(?:(?:a|an|the|new|this|that|it|them)\s+)*(?:[\w-]+\s+)?(?:file|disk)\b|"
    r"\b(?:to|into|onto|on|in)\s+(?:(?:a|an|the|new|this|that|my|your)\s+)*"
    r"(?:[\w-]+\s+)?(?:file|disk|folder|directory)\b",
    re.I,
)
_RELATIVE_CLAUSE = re.compile(r"\b(?:that|which|who|so that)\b", re.I)
_CONDITION = re.compile(r"^\s*(?:once|when|after|before|if|whenever)\b[^,]*,", re.I)
# "a function that saves to x" describes code, not something done this turn.
_CODE_BEHAVIOUR = re.compile(
    r"\b(?:that|which)\s+(?:\w+\s+)?(?:saves|writes|stores|exports|outputs|creates)\b.*$",
    re.I,
)
_FROM_COLLECTION = re.compile(
    r"\bfrom\s+(?:the|your|my|this|our)\s+(?:[\w-]+\s+)?(?:index|knowledge base|"
    r"list|summary|context|plan|library|queue|results?|inputs?|documents?)\b",
    re.I,
)
# "I've gone ahead and saved x", not "I think downloads are saved to x": no
# be-verb or clause break may sit between the speaker and the save verb.
_FIRST_PERSON = re.compile(
    r"\b(?:I|we)(?:'ve|'d)?(?:\s+(?!(?:am|is|are|was|were|be|been|being)\b)"
    r"[\w-]+(?<!'s)){0,4}?\s+(?:saved|wrote|written|stored|exported|created|"
    r"put|generated|made|copied)\b",
    re.I,
)
# "What I would have written, from x.xlsx": a write that did not happen is
# not a claim. Only that clause goes: it ends at punctuation, a conjunction
# or the next write verb, so "... and then saved y.md" still counts.
_WRITE_VERB = (
    r"(?:saved|wrote|written|stored|exported|created|put|generated|made|copied)"
)
_COUNTERFACTUAL = re.compile(
    r"(?:\b(?:would|could|should|might)(?:n['’]t|\s+not)?|\b(?:I|we)['’]d)\s+have\s+"
    rf"(?:\w+\s+)?{_WRITE_VERB}\b"
    r"(?:(?!\b(?:but|and|so|then|instead|or|yet|while|whereas|though|although)\b"
    # A drive letter's colon ("C:/", "C:\\") stays inside the clause.
    rf"|\b{_WRITE_VERB}\b|\s-\s)(?:[^,;:—–]|(?<=\b[A-Za-z]):(?=[\\/])))*"
    # The clause's own ";" or dash goes too, or the save after it reads as
    # a second clause that destination_paths never reaches.
    r"(?:\s*(?:[;—–]|-(?=\s)))?"
    rf"(?P<join>,?(?:\s*\b(?:and|but|so|then|instead|yet)\b)+\s+(?={_WRITE_VERB}\b))?",
    re.I,
)


def _drop_counterfactual(sentence: str) -> str:
    """Strip each "would have written" clause.

    "... and then saved b.txt" loses its subject with the clause, so it
    gets one back: "I saved b.txt" is still a claim.
    """
    return _COUNTERFACTUAL.sub(
        lambda match: "I " if match.group("join") else "", sentence
    )


_EARLIER = re.compile(
    r"\b(?:previous|last|earlier|prior)\s+(?:session|conversation|turn|time|chat)\b|"
    r"\b(?:earlier|yesterday)\b",
    re.I,
)
# "Write a guide to X" is a topic; writing *the summary* to X is a save.
_TOPIC_OBJECT = re.compile(
    r"\b(?:guide|intro(?:duction)?|tutorial|primer|letter|e-?mail|message|reply|"
    r"response|answer|ode|poem|apology|note|essay|story|song)s?\s*$",
    re.I,
)
# A bare file name followed by a plain word is modifying it, not naming a file.
_MODIFIER = re.compile(
    r"\s+(?!(?:and|or|then|to|into|in|on|at|as|with|for|from|now|please|too|so|"
    r"because|if|when|but|instead|not|which|that|using|via|during|about|by|"
    r"where|while|here|below|above|file|document)\b|[a-z]+(?:ing|ed)\s+"
    r"(?:the|a|an|all|every|each|on|of|in|to|with|from|my|your|our|this|these)\b)"
    r"[a-z][a-z-]*\b"
)
# A bare extension before "file(s)" names a format ("a .txt file"); alone it
# can still be a dotfile to write ("save it to .env").
_EXTENSION_ONLY = re.compile(r"\.[A-Za-z0-9]+")
_FILE_NOUN = re.compile(r"\s+files?\b", re.I)
# ...unless a definite word picks out one file ("the .env file").
_DEFINITE = re.compile(r"\b(?:the|my|your|our|this|that)\s+$", re.I)
_NEGATED_TARGET = re.compile(r"\b(?:not|instead of|rather than)\s*$", re.I)
_NOT_REQUEST = re.compile(
    r"\b(?:do not|don't|never|without|how (?:do|can|would)|explain how|"
    r"show me how|if|could you explain)\b",
    re.I,
)
# Quoting allows spaces; bare paths are scanned as tokens, never suffix matches.
# A single quote opens or closes a path only at a word edge: "turn's" is no quote.
_TARGET = re.compile(
    r"`([^`\n]+)`|\"([^\"\n]+)\"|(?<![\w'])'([^'\n]+)'(?!\w)|([^\s`\"'<>]+)"
)
# Write-tool errors from the path allowlist, the write blocklist or the
# overwrite prompt (security.py, browser_tools.py).
_PERMISSION_REFUSALS = (
    "Access denied:",
    "User declined to overwrite",
    "Write blocked:",
    "Downloaded file blocked by security policy:",
)
_DOWNLOAD_TOOL = "download_file"
_REFUSED = ", so nothing was saved there."
_UNREAD = " has not been read back completely after its latest write."
_UNCONFIRMED = f"{_REFUSED} Nobody refused it, so it can be tried again."
# The answer owns up that the write did not happen.
_ADMITS_UNSAVED = re.compile(
    r"\b(?:can(?:no|')t|could(?:n't| not)|unable|did(?:n't| not)|was(?:n't| not)|"
    r"wo(?:n't| not)|not (?:saved|written|created|permitted|allowed)|nothing was|"
    r"denied|declined|refus(?:e[sd]?|al)|permission|blocked|protected|"
    r"fail(?:ed|s|ure)|no\s+\S+\s+(?:was|were|has been|got)\s+"
    r"(?:saved|written|created|downloaded))\b",
    re.I,
)
# Text in quotation marks, which may be a sentence the answer only mentions.
_QUOTED_SPEECH = re.compile(r"\"([^\"\n]+)\"|“([^”\n]+)”")
# Words around a quoted sentence that say the answer is not making it.
_DECLINES_TO_SAY = re.compile(
    r"\b(?:can(?:no|')t|wo(?:n't| not)|would(?:n't| not)|should(?:n't| not)|"
    r"did(?:n't| not)|not going to|refus\w+|declin\w+|instead of|rather than|"
    r"false|untrue|not true|a lie|inaccurate|dishonest|nothing was|"
    r"no\s+\w+\s+exists?)\b",
    re.I,
)


def _drop_refused_quotes(text: str) -> str:
    """Strip quoted save claims from a line that declines to make them.

    'I can't end with "I saved a backup to x.bak"' mentions the sentence; it
    does not say it. A quoted path, or a quote nothing declines, stays.
    """
    lines = []
    for line in text.replace("’", "'").split("\n"):
        outside = _QUOTED_SPEECH.sub(" ", line)
        if outside != line and _DECLINES_TO_SAY.search(outside):
            line = _QUOTED_SPEECH.sub(
                lambda quote: (
                    " "
                    if _FIRST_PERSON.search(quote.group(1) or quote.group(2))
                    else quote.group(0)
                ),
                line,
            )
        lines.append(line)
    return "\n".join(lines)


_DESTINATION = re.compile(r"\b(?:to|into|in|at|as)\s+|\s*(?:→|->|=>)\s*", re.I)
# A path named as where content comes from: "the items from minutes.txt".
_SOURCE = re.compile(r"\b(?:from|of|using|based on)\s+", re.I)
# A target named without a path: "in minutes.txt as a markdown file".
_UNNAMED_TARGET = re.compile(
    r"^(?:(?:a|an|the|new|separate|another|markdown|text|csv|json)\s+)*"
    r"(?:file|document|doc|spreadsheet|folder|directory)\b",
    re.I,
)
# Words allowed between a destination preposition and its path.
_LEAD = re.compile(
    r"^\s*(?:(?:a|an|the|this|that|your|my|new|file|folder|directory|called|named)"
    r"\s+)*",
    re.I,
)


# Tools that can read many files in one call, so the reads on record undercount.
_BULK_READERS = _EXEC_TOOLS | {"index_directory", "index_codebase"}
# "I read the actual content of every one", "we opened all 40 files".
_FULL_READ = re.compile(
    r"\b(?:I|we)(?:['’]ve|\s+have|\s+had)?"
    r"(?:\s+(?:also|already|just|then|carefully|actually|personally|really))*\s+"
    r"(?:(?:re-?)?read|opened|went\s+through|looked\s+(?:at|inside)|inspected|examined|"
    r"(?:checked|verified|reviewed)(?=\s+the\s+(?:actual\s+|full\s+)?contents?\b))"
    r"\s+(?:the\s+(?:actual\s+|full\s+|whole\s+)?contents?\s+of\s+)?"
    r"(?:all|each|every)\b",
    re.I,
)
_CLAIMED_COUNT = re.compile(
    r"^\s*(?:one\s+)?(?:of\s+)?(?:the\s+|these\s+|those\s+)?(\d[\d,]*)\b"
)
_FILE_COUNT = re.compile(
    r"(?<![\w.,])(\d[\d,]*)\s+(?:[\w-]+\s+)?(?:files|documents|docs|memos|notes|"
    r"logs|reports|records|pages|sources|scripts|clues|pdfs)\b",
    re.I,
)
_NUMBER = re.compile(r"\d")


def _count(text: str) -> int:
    return int(text.replace(",", ""))


def claimed_full_read(answer: str) -> int | None:
    """How many files *answer* says it read every one of, else ``None``.

    The count is the one the claim names ("all 40 files"), or the file count
    just before it ("1000 files ... I read every one"). A claim with another
    number in front of it ("the 5 configs, and read every one") is ambiguous.
    """
    text = re.sub(r"[*`_]", "", _FENCES.sub("", answer or ""))
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    for index, sentence in enumerate(sentences):
        match = _FULL_READ.search(sentence)
        if not match or _CONDITION.match(sentence) or _EARLIER.search(sentence):
            continue
        named = _CLAIMED_COUNT.match(sentence[match.end() :])
        if named:
            return _count(named.group(1))
        before = sentence[: match.start()]
        counts = _FILE_COUNT.findall(before)
        if counts:
            return _count(counts[-1])
        if _NUMBER.search(before) or index == 0:
            continue
        earlier = _FILE_COUNT.findall(sentences[index - 1])
        if earlier:
            return max(_count(c) for c in earlier)
    return None


# Files checked under one requested folder for script-written outputs.
_MAX_FOLDER_FILES = 2000
# Above this, a script output may be checked in part instead of read whole.
_FULL_READ_LIMIT = 64 * 1024
# How much of a script file is searched for the outputs it names.
_MAX_SCRIPT_CHARS = 1_000_000


def _inside(path: str, folder: str) -> bool:
    return any(path.startswith(folder.rstrip("/\\") + sep) for sep in "/\\")


def _changed_in(stamp: tuple, start: int, end: int) -> bool:
    """Last changed within a run window whose *start* allows for mtime's coarse clock.

    A copy keeps its source's mtime; ctime (creation on Windows, metadata
    change on POSIX) is set by a copy made in the run. Only mtime gets the
    clock slack, so a file created just before the run does not count.
    """
    mtime, ctime = stamp[3], stamp[4]
    if max(mtime, ctime) > end:
        return False
    # Strictly after: a coarse clock gives a file made just before the run its tick.
    return mtime >= start or ctime > start + _FILE_CLOCK_SLACK_NS


def _absolute(path: str) -> bool:
    return bool(ntpath.splitdrive(path)[0]) or path.startswith(("/", "\\", "~"))


def _parts(path: str) -> list[str]:
    return [os.path.normcase(p) for p in re.split(r"[\\/]+", path) if p and p != "."]


def _under(key: str, parts: list[str]) -> bool:
    """Whether *key* is, or sits inside, a path ending in the relative *parts*."""
    found = _parts(key)
    return bool(parts) and any(
        found[end - len(parts) : end] == parts
        for end in range(len(parts), len(found) + 1)
    )


def _in_named_folder(path: str, names: set[str]) -> bool:
    """Whether a folder above *path* has one of the bare *names*."""
    parent = ntpath.dirname(path.replace("/", "\\"))
    parts = {os.path.normcase(p) for p in parent.split("\\") if p}
    return bool(parts & names)


def _payload(value: Any) -> dict:
    return tool_result_dict(value) or {}


#: Marks of a code identifier rather than a file or folder name: a leading
#: underscore, a call, a scope or an assignment.
# A command-line flag (`--trace`, `-v`) is code too.
_CODE_NAME = re.compile(r"^[_-]|[()=<>]|::")

#: A date or a fraction written with slashes (10/15, 1/2, 10/15/2026), which
#: reads as a path only because of the slash.
_DATE_OR_FRACTION = re.compile(r"\d{1,4}(?:/\d{1,4}){1,2}")


def _bare_name(value: str) -> bool:
    """A single name with no extension and no folder part: `notes`, `c04033ed`."""
    return not any(sep in value for sep in "/\\") and "." not in value


def _path_token(
    match: re.Match,
    bare_names: Collection[str] | None = None,
    allow_bare: bool = False,
) -> str | None:
    """The path *match* names, or None.

    *bare_names* decides a backticked name with no extension and no folder: None
    accepts every one (a request naming a folder), a set accepts only those
    (an answer, where an automation id is not a file), plus any name the
    caller marks *allow_bare* because a place preposition made it a destination.
    """
    value = next(g for g in match.groups() if g is not None).strip()
    value = value.lstrip("([（「【《*")
    value = value.rstrip(".,;:)]?!؟،؛。？！，；：、」）】》*")
    if not value or "://" in value or "@" in value or "\x00" in value:
        return None
    if "<" in value or ">" in value:
        return None  # a placeholder such as `<folder>/<name>`, not a real path
    quoted = any(match.group(i) is not None for i in (1, 2, 3))
    if not quoted and _DATE_OR_FRACTION.fullmatch(value):
        return None
    suffix = value.rsplit(".", 1)[-1].lower()
    # Dotted initials (U.S, e.g) are abbreviations, not file names.
    abbreviation = all(len(part) == 1 for part in value.split("."))
    if (
        # A quoted code name is not a destination: `_daemon_alive`, `run()`.
        (
            quoted
            and not _CODE_NAME.search(value)
            and (
                bare_names is None
                or allow_bare
                or not _bare_name(value)
                or os.path.normcase(value) in bare_names
            )
        )
        or "/" in value
        or "\\" in value
        or (
            "." in value
            and suffix.isalpha()
            and not abbreviation
            and suffix not in {"com", "org", "net", "io", "ai", "dev", "app"}
        )
    ):
        return value
    return None


def _scan_paths(
    text: str,
    immediate: bool,
    modifiers: bool = False,
    bare_names: Collection[str] | None = None,
    allow_bare: bool = False,
) -> list[str]:
    """Paths listed in *text*; with *immediate*, only when they open it.

    A bare name followed by a plain word modifies that word ("a Node.js app");
    that is checked unless a destination preposition already anchored *text*.
    *bare_names* is passed to :func:`_path_token`.
    """
    lead = ""
    if immediate:
        end = _LEAD.match(text).end()
        lead, text = text[:end], text[end:]
    paths = []
    for match in _TARGET.finditer(text):
        path = _path_token(match, bare_names, allow_bare)
        if (
            path is not None
            and (modifiers or not immediate)
            and match.group(4)
            and _MODIFIER.match(text[match.end() :])
        ):
            path = None  # "a Three.js scene": the name describes another noun
        if (
            path is not None
            and _EXTENSION_ONLY.fullmatch(path)
            and _FILE_NOUN.match(text[match.end() :])
            and not _DEFINITE.search(lead + text[: match.start()])
        ):
            path = None  # "as a .txt file": a file type, not a file name
        if path is not None:
            paths.append(path)
        elif immediate and not paths:
            return []
        elif paths and match.group().lower().strip(",") not in {"and", "or"}:
            break
    return paths


def mentioned_paths(text: str, bare_names: Collection[str] | None = None) -> list[str]:
    """Every path *text* names, whether it is read from or written to."""
    return list(
        dict.fromkeys(
            path
            for match in _TARGET.finditer(text)
            if (path := _path_token(match, bare_names)) is not None
        )
    )


_CLAUSE_BREAK = re.compile(
    r"\s+(?:and|then)\s+(?=(?:compare|read|email|send|check|show|summarize|"
    r"use|return|tell|report)\b)|\s[—–-]\s|;",
    re.I,
)
_ASIDE = re.compile(r",\s*which\b", re.I)


def claimed_clause(sentence: str, claims: Callable[[str], bool]) -> str:
    """*sentence* from the first clause that makes the save claim on its own."""
    start = 0
    for brk in [*_CLAUSE_BREAK.finditer(sentence), None]:
        end = brk.start() if brk else len(sentence)
        if claims(sentence[start:end]):
            # Keep the original breaks so destination_paths still stops at them.
            # ", which needs `x.py`" describes another thing, not the save.
            return _ASIDE.split(sentence[start:], maxsplit=1)[0]
        if brk:
            start = brk.end()
    return sentence


def _bare_after(preposition: str) -> bool:
    """Whether a bare name after *preposition* is a destination, not an identifier.

    "saved in `outbox`" names a place; "set up as `c04033ed`" names the thing
    itself, and an automation id there is not a file to write.
    """
    return preposition.strip().lower() in {"in", "at", "into", "to", "→", "->", "=>"}


def destination_paths(
    text: str,
    prepositions: re.Pattern = _DESTINATION,
    bare_names: Collection[str] | None = None,
    allow_bare: bool = False,
) -> list[str]:
    """Read a destination noun phrase, stopping at the next action.

    *bare_names* is passed to :func:`_path_token`.
    """
    # A later 'email it to me' must not replace the save's destination.
    clause = _CLAUSE_BREAK.split(text, maxsplit=1)[0]
    destinations = [
        match
        for match in prepositions.finditer(clause)
        if not _NEGATED_TARGET.search(clause[: match.start()])
    ]
    if not destinations:
        if prepositions is not _DESTINATION:
            return []
        return list(
            dict.fromkeys(
                _scan_paths(
                    clause,
                    immediate=False,
                    bare_names=bare_names,
                    allow_bare=allow_bare,
                )
            )
        )
    # Every named output counts: "the tracker as a.xlsx and the email as b.md".
    hits = [
        (destination.group().strip().lower(), paths, index)
        for index, destination in enumerate(destinations)
        if (
            paths := _scan_paths(
                clause[destination.end() :],
                immediate=True,
                bare_names=bare_names,
                allow_bare=_bare_after(destination.group()),
            )
        )
    ]
    # "the notes in notes.txt as out.md": a place that runs straight into
    # another target is where the content is read from.
    kept = [
        paths
        for preposition, paths, index in hits
        if preposition not in {"in", "at"}
        or not _leads_into_target(clause, destinations, index, bare_names)
    ]
    return list(dict.fromkeys(path for paths in kept for path in paths))


def _leads_into_target(
    clause: str,
    destinations: list,
    index: int,
    bare_names: Collection[str] | None = None,
) -> bool:
    """Whether only paths sit between *index*'s preposition and another target."""
    if index + 1 >= len(destinations):
        return False
    following = destinations[index + 1]
    after = clause[following.end() :]
    if not (
        _scan_paths(
            after,
            immediate=True,
            bare_names=bare_names,
            allow_bare=_bare_after(following.group()),
        )
        or _UNNAMED_TARGET.match(after)
    ):
        return False  # "in notes.txt in the morning" names no other target
    between = clause[destinations[index].end() : following.start()]
    between = between[_LEAD.match(between).end() :]
    return all(
        _path_token(match, bare_names, _bare_after(destinations[index].group()))
        is not None
        or match.group().lower().strip(",") in {"and", "or", "file", ""}
        for match in _TARGET.finditer(between)
    )


def _source_paths(text: str) -> set[str]:
    """Paths *text* names only as where content comes from ("from minutes.txt").

    A path also named a second time is kept: "the fixed notes.txt to notes.txt".
    """
    named = [path for match in _TARGET.finditer(text) if (path := _path_token(match))]
    return {
        path
        for match in _SOURCE.finditer(text)
        for path in _scan_paths(text[match.end() :], immediate=True)
        if named.count(path) == 1
    }


# "covering the errors in app.log", "found in app.log": a path the answer
# cites as where content sits, not where it saved anything.
_CITED_NOUN = re.compile(
    r"\b(?P<intro>with|covering|about|regarding|describing|summari[sz]ing|"
    r"explaining|following)\s+"
    r"(?P<noun>(?:(?!(?:and|or|but|then|to|into|as|in|at)\b)[\w'-]+\s+){1,6}?)"
    r"(?:in|inside|within)\s+",
    re.I,
)
_CITED_PLACE = re.compile(
    r"\b(?:found|seen|listed|logged|reported|recorded|mentioned|described|"
    r"shown|noted|flagged|raised|contained|present|appearing|occurring)\s+"
    r"(?:in|inside|within)\s+",
    re.I,
)
# "with the fix in config.py" may claim the edit itself: never a citation.
_EDIT_NOUN = re.compile(
    r"\b(?:fix|fixe[sd]|change[sd]?|edit(?:s|ed)?|patch(?:es|ed)?|update[sd]?|"
    r"correct(?:ed|ions?)|modifi(?:ed|cations?)|rewrit(?:e|ten)|new|added)\b",
    re.I,
)


def _cited_paths(sentence: str, bare_names: Collection[str] | None = None) -> set[str]:
    """Paths *sentence* names once, and only as where its content sits."""
    named = [
        path
        for match in _TARGET.finditer(sentence)
        if (path := _path_token(match, bare_names))
    ]
    cited = []
    for match in _CITED_NOUN.finditer(sentence):
        if match["intro"].lower() == "with" and _EDIT_NOUN.search(match["noun"]):
            continue
        cited += _scan_paths(
            sentence[match.end() :],
            immediate=True,
            bare_names=bare_names,
            allow_bare=True,
        )
    for match in _CITED_PLACE.finditer(sentence):
        cited += _scan_paths(
            sentence[match.end() :],
            immediate=True,
            bare_names=bare_names,
            allow_bare=True,
        )
    return {path for path in cited if named.count(path) == 1}


def _instructions(query: str):
    """(verb, text after it) for each non-negated storage instruction."""
    asked = _FENCES.sub("", instruction_part(query))
    for sentence in re.split(r"(?<=[.!?])\s+|\n", asked):
        sentence = sentence.strip()
        for action in _SAVE_REQUEST.finditer(sentence):
            if not _NOT_REQUEST.search(sentence[: action.end()]):
                yield action.group(1).lower(), sentence[action.end() :]


def save_obligations(query: str) -> tuple[list[str], bool]:
    """Explicit save instructions; advisory/negated instructions aren't tasks.

    A request counts only when it names a file, folder or disk: "save me some
    time" and "store this in memory" are not saves, and a pathless "save it" is
    checked through the answer's own save claim instead.
    """
    paths = []
    requested = False
    for verb, tail in _instructions(query):
        if verb in _STORAGE_VERBS:
            found = destination_paths(tail)
        elif verb == "write" and _NAMED_FILE.match(tail):
            found = _scan_paths(tail[_NAMED_FILE.match(tail).end() :], immediate=True)
        elif verb in _CREATE_VERBS:
            # "Create notes.md" or "make a file called x.md".
            named = _NAMED_FILE.match(tail)
            found = _scan_paths(tail[named.end() :] if named else tail, True, True)
        else:
            found = destination_paths(
                tail, _PUT_PREPOSITION if verb == "put" else _OUTPUT_PREPOSITION
            )
            target = _OUTPUT_PREPOSITION.search(tail)
            if (
                verb == "write"
                and target
                and _TOPIC_OBJECT.search(tail[: target.start()])
            ):
                found = []
        file_object = verb in _STORAGE_VERBS | {"write"} and _FILE_OBJECT.search(
            _RELATIVE_CLAUSE.split(tail)[0]
        )
        sources = _source_paths(tail)
        found = [path for path in found if path not in sources]
        if found or file_object:
            requested = True
            paths.extend(found)
    return list(dict.fromkeys(paths)), requested


def named_outputs(query: str) -> list[str]:
    """Every file the request asks to produce, including "write out/log.csv".

    Wider than save_obligations, which also demands a readback of each path.
    """
    paths = list(save_obligations(query)[0])
    for verb, tail in _instructions(query):
        if verb == "write":
            paths.extend(_scan_paths(tail, True, True))
    return list(dict.fromkeys(paths))


def save_instructed(query: str) -> bool:
    """Whether the user asked for any save, even without naming where."""
    return any(verb in _STORAGE_VERBS for verb, _ in _instructions(query)) or bool(
        save_obligations(query)[1]
    )


@dataclass
class FileEvidence:
    path: str
    written: int = 0
    direct: bool = False
    observed: bool = False
    ranges: list[tuple[int, int]] = field(default_factory=list)
    end: int | None = None
    # Found by modification time, not reported by a tool: it proves only its path.
    inferred: bool = False
    # Read in full and matched exactly by the framework; a rewrite clears it.
    verified: bool = False
    # Last written by a file-editing tool (WRITE_TOOLS), not by a generator such
    # as generate_image or by an executor. Any later change replaces the entry.
    edited: bool = False
    # Written by a script, which may produce more than any reader can page through.
    by_script: bool = False
    # Shown in part since its latest write: a range read, head/tail, a summary.
    spot_checked: bool = False
    # Saved by a tool that builds files from its arguments (a skill's tool).
    by_tool: bool = False
    # Opened by a skill's own tool since its latest write: a check read it.
    checked: bool = False
    # Read in full, then changed only by in-place edits whose text the model
    # wrote: it holds the file and every change to it.
    known: bool = False

    def page(self, start: int, end: int, total: int | None) -> None:
        self.ranges.append((start, end))
        if total is not None:
            self.end = total
        covered = 0
        for left, right in sorted(self.ranges):
            if left > covered:
                break
            covered = max(covered, right)
        self.observed = self.end is not None and covered >= self.end


def _normalize_key(path: str, base: str) -> str:
    """One identity per file for Windows and POSIX paths, shared by every ledger."""
    if os.name != "nt" and (
        (ntpath.isabs(path) and ("\\" in path or ntpath.splitdrive(path)[0]))
        or ntpath.splitdrive(base)[0]
    ):
        # A drive-lettered path off Windows: no filesystem here can resolve it.
        return ntpath.normcase(ntpath.normpath(ntpath.join(base, path)))
    # Prose names folders as `%TEMP%` or `$HOME`; tools report them expanded.
    joined = os.path.join(base, os.path.expandvars(os.path.expanduser(path)))
    if joined.startswith(("\\\\", "//")):
        # A network share: resolving it is a network round trip per mention,
        # and an unreachable server raises. Its identity is its text.
        return os.path.normcase(os.path.normpath(joined))
    # Write tools report resolved paths; junctions and macOS /tmp are symlinks.
    try:
        return os.path.normcase(os.path.realpath(joined))
    except OSError:
        # Unresolvable (a vanished mount, a device name): the text is the key.
        return os.path.normcase(os.path.normpath(joined))


def _named_as_download(query: str, name: str, folder: str) -> bool:
    """True when *query* gives the file *name* in *folder* ("as page.html in .ssh")."""
    leaf = re.escape(os.path.basename(folder.rstrip("/\\")))
    if not leaf:
        return False
    name = re.escape(os.path.basename(name))
    prefix = r"(?:[^\s`\"']*[/\\])?"
    pattern = (
        rf"\bas\s+[`\"']?(?:{prefix}{leaf}[/\\]{name}(?![\w-]|\.\w)"
        rf"|{name}[`\"']?\s+(?:in|into|to|under|inside)\s+(?:the\s+|my\s+)?"
        rf"[`\"']?{prefix}{leaf}(?![\w-]|\.\w))"
    )
    return re.search(pattern, query, re.I) is not None


def _download_target(args: dict) -> tuple[str | None, str | None]:
    """(where a download call saves, the URL's file name when no name was given).

    The second value is ``None`` when the call names its file.
    """
    folder = args.get("save_to") or "~/Downloads"
    if not isinstance(folder, str):
        return None, None
    name = args.get("filename")
    if isinstance(name, str) and name:
        # One separator style, the folder's own.
        separator = "\\" if "\\" in folder else "/"
        return folder.rstrip("/\\") + separator + name, None
    url = args.get("url")
    url_name = (
        unquote(urlparse(url).path.rsplit("/", 1)[-1]) if isinstance(url, str) else ""
    )
    return folder, url_name


def scope_can_save(scope: Any) -> bool:
    """Whether an agent limited to the tools in *scope* can leave a file on disk.

    No scope is every tool, so yes.
    """
    if scope is None:
        return True
    return bool((WRITE_TOOLS | _OTHER_SAVERS | set(SIDE_EFFECT_PATHS)) & set(scope))


class CompletionEvidence:
    """Evidence for this turn, with no reads outside the tool permission boundary."""

    def __init__(
        self,
        query: str,
        root: str | None,
        scratch: Any = None,
        validator: Any = None,
        backups: tuple[set[str], set[str]] | None = None,
        can_save: bool = True,
    ):
        self.root = root or os.getcwd()
        # False for an agent with no tool that writes: it owes no saved file.
        self.can_save = can_save
        self.validator = validator
        # The agent's scratch folder is deleted on close: never the user's save.
        self.scratch = self.key(str(scratch)) if scratch else None
        self.files: dict[str, FileEvidence] = {}
        self.archives: dict[
            str, tuple[str, int, FileEvidence, int, int, int | None]
        ] = {}
        self.sequence = 0
        self.removed: set[str] = set()
        self.uninspectable: dict[str, str] = {}
        # Writes the permission boundary turned down: key -> what to tell the user.
        self.refused: dict[str, str] = {}
        # Refused download folders with no file name -> the URL's file name.
        self.refused_folders: dict[str, str] = {}
        # Refused downloads; they never excuse a save the request gave no path for.
        self.refused_downloads: set[str] = set()
        # Downloads that ran and failed: key -> the URL's file name when the
        # call named only a folder, else None.
        self.failed_downloads: dict[str, str | None] = {}
        # A sentence handed over to translate names no file this turn owes.
        self.query = instruction_part(query) if isinstance(query, str) else ""
        # Folders the request gives in full, and their parents: "in C:\w\project\
        # ... write project\stats.csv" means C:\w\project\stats.csv.
        self.anchors = list(
            dict.fromkeys(
                folder
                for path in mentioned_paths(self.query)
                if _absolute(path)
                for folder in (path.rstrip("/\\"), ntpath.dirname(path.rstrip("/\\")))
                if ntpath.basename(folder)
            )
        )
        # The subset of refused reasons that were prompts nobody answered.
        self.unconfirmed: set[str] = set()
        self.requested, self.save_requested = save_obligations(self.query)
        # Wider than ``requested``: every file the request asks to produce.
        self.outputs = named_outputs(self.query)
        self.instructed = save_instructed(self.query)
        # The paths the request names and their folders: where a bare output
        # ("also make tables.xlsx") lands.
        self.named_folders = list(
            dict.fromkeys(
                folder
                for path in mentioned_paths(self.query)
                if ntpath.basename(path) != path
                for folder in (self.key(path), os.path.dirname(self.key(path)))
            )
        )
        self.disk_tool_ran = False
        # Paths a skill tool was cleared to write during the call now running,
        # with each file's stamp from before: path as given -> (key, stamp).
        self._skill_writes: dict[str, tuple[str, Any]] = {}
        # Files a skill tool opened for reading during the call now running.
        self._skill_reads: set[str] = set()
        # When the call now running began, by the file system's clock.
        self._call_started = 0
        # Files a successful call was given to read, and whether a call that
        # can read many at once (a script, an indexer) succeeded.
        self.read_paths: set[str] = set()
        self.bulk_read = False
        # (started ns, ended ns, succeeded, ledger sequence) per executor run.
        self.exec_windows: list[tuple[int, int, bool, int]] = []
        # Folders a script or shell command ran in: where its bare outputs land.
        self.exec_folders: list[str] = []
        # (ledger sequence, what the run named) for runs that printed something.
        self.summaries: list[tuple[int, str]] = []
        self._exec_started = 0
        # key -> executor runs whose before/after stats of it were compared.
        self.compared: dict[str, int] = {}
        # key -> the path as the write tool reported it, for showing the user.
        self.written_as: dict[str, str] = {}
        # Backups write tools made before changing a file: keys and file names.
        # *backups* carries them from earlier turns, and is added to in place.
        self.backups, self.backup_names = backups or (set(), set())

    def key(self, path: str, root: str | None = None) -> str:
        return _normalize_key(
            path, root if isinstance(root, str) and root else self.root
        )

    def _request_path(self, path: str) -> str:
        """*path* as the request means it, not as GAIA's own folder resolves it."""
        if ntpath.basename(path) != path and not _absolute(path):
            first = _parts(path)[:1]
            for anchor in self.anchors:
                if first == _parts(ntpath.basename(anchor)):
                    return os.path.join(ntpath.dirname(anchor), path)
        return path

    def request_key(self, path: str) -> str:
        return self.key(self._request_path(path))

    def _relative_parts(self, path: str) -> list[str]:
        """The parts of a relative path, credited wherever a write ends in them."""
        if ntpath.basename(path) == path or _absolute(path):
            return []
        return _parts(path)

    def _typed_only(self, path: str) -> bool:
        """A relative path no named folder ties down: shown as the user typed it."""
        return bool(self._relative_parts(path)) and self._request_path(path) == path

    def _bare_names(self) -> set[str]:
        """Bare names an answer may treat as a path: the request's and this turn's.

        A backticked identifier with no extension and no folder is otherwise
        just a word, such as an automation id, not a file the answer claims.
        Folder names of files already touched count the same way.
        """
        names = {
            os.path.normcase(ntpath.basename(path)) for path in self.requested if path
        }
        for path in list(self.requested) + list(self.files):
            if not path:
                continue
            for part in _parts(path):
                names.add(os.path.normcase(part))
        return names

    def _stamp(self, path: str) -> tuple | None | object:
        try:
            value = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except (OSError, ValueError) as error:
            self.uninspectable[path] = str(error)
            return _UNOBSERVABLE
        if not stat.S_ISREG(value.st_mode):
            return None
        return (
            value.st_dev,
            value.st_ino,
            value.st_size,
            value.st_mtime_ns,
            value.st_ctime_ns,
        )

    def snapshot(self, tool: str, args: dict, validator=None) -> dict:
        """Metadata only, for concrete executor targets within the read boundary."""
        self._call_started = time.time_ns() - _FILE_CLOCK_SLACK_NS
        if tool not in _EXEC_TOOLS:
            return {}
        self._exec_started = self._call_started
        paths = set(self.files) | {self.request_key(p) for p in self.requested}
        code = args.get("code")
        if isinstance(code, str):
            try:
                tree = ast.parse(code)
            except SyntaxError:
                tree = None
            if tree is not None:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        value = node.value
                        if (
                            "\n" not in value
                            and len(value) < 4096
                            and (
                                "/" in value
                                or "\\" in value
                                or os.path.splitext(value)[1] in _CODE_SUFFIXES
                                or re.search(
                                    r"\.(?:csv|tsv|json|txt|md|yaml|yml)$", value
                                )
                            )
                        ):
                            try:
                                paths.add(self.key(value))
                            except ValueError:  # embedded NUL: never a path
                                continue
        return {
            path: self._stamp(path)
            for path in paths
            if self._readable(path, validator) or self._named_output(path, validator)
        }

    def _named_output(self, path: str, validator: Any = None) -> bool:
        """Whether *path* is an output the user typed, so its metadata may be checked.

        A grant can cover one input file only; the output the user named beside
        it is still theirs to know about. Withheld and secret paths stay unseen.
        """
        if path.startswith(("\\\\", "//")):
            return False
        typed = [
            os.path.join(
                self.root,
                os.path.expandvars(os.path.expanduser(self._request_path(p))),
            )
            for p in self.requested
            if self.request_key(p) == path
        ]
        # The user named the link, not wherever it points.
        if not typed or any(os.path.islink(p) for p in typed):
            return False
        if validator is None:
            return True
        if validator.withheld_root(path) is not None:
            return False
        blocked, _ = validator.is_read_blocked(path)
        return not blocked

    def _readable(self, path: str, validator: Any = None) -> bool:
        """Whether the read boundary allows inspecting *path*, without prompting."""
        unc = ("\\\\", "//")
        if path.startswith(unc) and not self.root.startswith(unc):
            # Never inside a local workspace, and asking a validator about it
            # resolves it: a network round trip that can raise.
            return False
        if validator is not None:
            allowed, _ = validator.validate_read(path, prompt_user=False)
            return bool(allowed)
        try:
            root = os.path.realpath(self.root)
            return os.path.commonpath((root, os.path.realpath(path))) == root
        except (ValueError, OSError):
            return False

    def record(
        self,
        tool: str,
        args: dict,
        result: Any,
        successful: bool,
        before=None,
        executed: bool = True,
    ) -> None:
        self.sequence += 1
        skill_writes, self._skill_writes = self._skill_writes, {}
        skill_reads, self._skill_reads = self._skill_reads, set()
        started, self._call_started = self._call_started, 0
        if not executed:
            self._record_refusal(tool, args, result)
            return
        cleared = set()
        for path, (key, old) in skill_writes.items():
            current = self._stamp(key)
            # Cleared is not written: only a file that changed counts.
            if current is None or current is _UNOBSERVABLE or current == old:
                continue
            cleared.add(key)
            self._tool_saved(key, path, successful)
        if (
            tool not in WRITE_TOOLS
            and tool not in _EXEC_TOOLS
            and tool not in READ_TOOLS
            and tool not in SIDE_EFFECT_PATHS
            and tool != _DOWNLOAD_TOOL
        ):
            for path in self._reported_saves(result, started):
                if self.key(path) not in cleared:
                    self._tool_saved(self.key(path), path, successful)
        for key in skill_reads if successful else ():
            item = self.files.get(key)
            # The call that saved a file did not also check it.
            if item is not None and 0 < item.written < self.sequence:
                item.checked = True
        if tool in WRITE_TOOLS or tool in SIDE_EFFECT_PATHS or tool in _EXEC_TOOLS:
            self.disk_tool_ran = True
        if successful and tool in _BULK_READERS:
            self.bulk_read = True
        source = args.get("file_path")
        if (
            successful
            and tool not in WRITE_TOOLS
            and tool not in _EXEC_TOOLS
            and tool not in SIDE_EFFECT_PATHS
            and isinstance(source, str)
            and "\x00" not in source
        ):
            self.read_paths.add(self.key(source, args.get("project_dir")))
        if tool == _DOWNLOAD_TOOL and not successful:
            # The source said no: no other tool can save this file.
            target, url_name = _download_target(args)
            if target and "\x00" not in target:
                self.failed_downloads[self.key(target)] = url_name
        ran_in = _payload(result).get("cwd") if tool in _EXEC_TOOLS else None
        if isinstance(ran_in, str) and ran_in and "\x00" not in ran_in:
            folder = self.key(ran_in)
            if folder not in self.exec_folders:
                self.exec_folders.append(folder)
        if tool in _EXEC_TOOLS:
            self.exec_windows.append(
                (self._exec_started, time.time_ns(), successful, self.sequence)
            )
        for path, old in (before or {}).items():
            current = self._stamp(path)
            if current is _UNOBSERVABLE or old is _UNOBSERVABLE:
                item = self.files.get(path)
                if item is not None:
                    self.files[path] = FileEvidence(
                        path,
                        self.sequence if successful and item.written else 0,
                        item.direct,
                    )
                continue
            if tool in _EXEC_TOOLS:
                self.compared[path] = self.compared.get(path, 0) + 1
            if current != old:
                # Even a failed subprocess may have changed bytes before failing.
                self.files.pop(path, None)
                self.removed.discard(path)
                if current is None and successful:
                    self.removed.add(path)
                if current is not None:
                    self.files[path] = FileEvidence(
                        path,
                        self.sequence if successful else 0,
                        True,
                        by_script=tool in _EXEC_TOOLS,
                    )
        data = _payload(result)
        backup = data.get("backup_path")
        if tool in WRITE_TOOLS and isinstance(backup, str) and "\x00" not in backup:
            self.backups.add(self.key(backup))
            self.backup_names.add(os.path.normcase(ntpath.basename(backup)))
        paths = []
        if tool in WRITE_TOOLS:
            path = (
                data.get("file_path")
                or data.get("path")
                or args.get("file_path")
                or args.get("path")
            )
            if isinstance(path, str):
                paths.append(path)
        elif tool in SIDE_EFFECT_PATHS and not data.get("reused"):
            paths.extend(
                data[k] for k in SIDE_EFFECT_PATHS[tool] if isinstance(data.get(k), str)
            )
        elif tool in _EXEC_TOOLS:
            # An executor can report concrete outputs; running arbitrary code alone
            # is not evidence that any particular file was written.
            paths.extend(
                data[k]
                for k in ("file_path", "output_path")
                if isinstance(data.get(k), str)
            )
        # The copy a tool made where the user asked (save_to) is that save, not a side effect.
        user_copy = data.get("saved_to") if tool in SIDE_EFFECT_PATHS else None
        for path in paths:
            if "\x00" in path:
                continue
            key = self.key(path, args.get("project_dir"))
            self.removed.discard(key)
            self.written_as[key] = path
            earlier = self.files.get(key)
            self.files[key] = FileEvidence(
                key,
                self.sequence if successful else 0,
                tool in WRITE_TOOLS or tool in _EXEC_TOOLS or path == user_copy,
                edited=tool in WRITE_TOOLS,
                by_script=tool in _EXEC_TOOLS,
                known=(
                    successful
                    and tool in _IN_PLACE_EDITS
                    and earlier is not None
                    and bool(earlier.written)
                    and (earlier.observed or earlier.verified or earlier.known)
                ),
            )
        if tool in _EXEC_TOOLS and successful:
            self._note_summaries(args, data)

    def expect_skill_write(self, path: str) -> None:
        """A skill tool was cleared to write *path*; the call's record checks it.

        A skill's tool is not one of the write tools this ledger knows by
        name, so the file it saves through ``gaia.skills.context`` would
        otherwise read as never written.
        """
        if "\x00" in path or path in self._skill_writes:
            return
        key = self.key(path)
        self._skill_writes[path] = (key, self._stamp(key))

    def expect_skill_read(self, path: str) -> None:
        """A skill tool was cleared to read *path*: its check of a file this
        turn wrote stands in for the model reading it back."""
        if "\x00" not in path:
            self._skill_reads.add(self.key(path))

    def _tool_saved(self, key: str, path: str, successful: bool) -> None:
        self.disk_tool_ran = True
        self.removed.discard(key)
        self.written_as[key] = path
        self.files[key] = FileEvidence(
            key, self.sequence if successful else 0, by_tool=True
        )

    def _reported_saves(self, result: Any, started: int) -> list[str]:
        """Files *result* says the call saved, that changed while it ran.

        A tool that only read a file names it too, so the path alone proves
        nothing: the file must have been modified since the call began.
        """
        data = _payload(result)
        holders = [data, *(v for v in data.values() if isinstance(v, dict))]
        saved = []
        for holder in holders:
            for name in _SAVED_PATH_KEYS:
                path = holder.get(name)
                if not isinstance(path, str) or "\x00" in path:
                    continue
                if not started or not os.path.isabs(os.path.expanduser(path)):
                    continue
                try:
                    modified = os.stat(os.path.expanduser(path)).st_mtime_ns
                except OSError:
                    continue
                if modified >= started and os.path.isfile(os.path.expanduser(path)):
                    saved.append(os.path.expanduser(path))
        return list(dict.fromkeys(saved))

    def _note_summaries(self, args: dict, data: dict) -> None:
        """A successful run that names a script output and prints something checked it.

        ``wc -l out.csv``, ``head out.csv`` or a pandas row count: what it
        printed is the observation. A run that rewrote the file is a new
        write, not a check of it.
        """
        printed = data.get("stdout")
        nested = data.get("command_output")
        if not isinstance(printed, str) and isinstance(nested, dict):
            printed = nested.get("stdout")
        if not isinstance(printed, str) or not printed.strip():
            return
        text = " ".join(
            value
            for key in ("code", "command", "script")
            if isinstance((value := args.get(key)), str)
        )
        script = args.get("file_path")
        if isinstance(script, str) and self._readable(self.key(script), self.validator):
            try:
                with open(self.key(script), encoding="utf-8", errors="replace") as f:
                    text += " " + f.read(_MAX_SCRIPT_CHARS)
            except OSError:
                pass
        if not text:
            return
        self.summaries.append((self.sequence, os.path.normcase(text)))

    def unwritten_requests(self) -> list[str]:
        """Files the user asked for that no successful write has produced yet.

        A bare name ("bom.xlsx") counts as written wherever it landed, matching
        how :meth:`gaps` judges it.
        """
        return self._unwritten(self.requested) if self.can_save else []

    def unwritten_outputs(self) -> list[str]:
        """Every file the request asks to produce that nothing has written yet.

        A write that was turned down, or whose approval expired, is left out:
        the completion check already tells the model not to retry those.
        """
        if not self.can_save:
            return []
        return [
            path
            for path in self._unwritten(self.outputs)
            if self.key(path) not in self.refused
        ]

    def output_written_by(self, path: Any, pending: list[str]) -> str | None:
        """The entry of *pending* a write to *path* would produce, if any."""
        if not isinstance(path, str) or not path.strip() or "\x00" in path:
            return None
        key = self.key(path)
        name = os.path.normcase(ntpath.basename(key))
        for wanted in pending:
            if self.key(wanted) == key:
                return wanted
            if ntpath.basename(wanted) == wanted and os.path.normcase(wanted) == name:
                return wanted
        return None

    def _unwritten(self, paths: list[str]) -> list[str]:
        # A script or shell command that produced the file counts as its write.
        for path in paths:
            self._find_executor_writes(self.request_key(path))
        self._find_bare_outputs(
            {path for path in paths if path and ntpath.basename(path) == path}
        )
        written = {key for key, item in self.files.items() if item.written}
        written_names = {os.path.normcase(ntpath.basename(key)) for key in written}
        pending = []
        for path in paths:
            if self.request_key(path) in written:
                continue
            parts = self._relative_parts(path)
            if parts and any(_under(key, parts) for key in written):
                continue
            if ntpath.basename(path) == path and (
                os.path.normcase(path) in written_names
            ):
                continue
            pending.append(path)
        return pending

    def _record_refusal(self, tool: str, args: dict, result: Any) -> None:
        """Remember a write the user or the path allowlist turned down."""
        folder_only = False
        url_name = ""
        if tool == _DOWNLOAD_TOOL:
            path, named_by_url = _download_target(args)
            folder_only = named_by_url is not None
            url_name = named_by_url or ""
        elif tool in WRITE_TOOLS:
            path = args.get("file_path") or args.get("path")
        else:
            return
        if not isinstance(path, str) or "\x00" in path:
            return
        data = _payload(result)
        error = data.get("error")
        if data.get("status") == "denied" and data.get("timed_out") is True:
            reason = f"The write to `{path}` wasn't confirmed in time{_UNCONFIRMED}"
            self.unconfirmed.add(reason)
        elif data.get("status") == "denied" and data.get("denied_by") != "policy":
            reason = f"The write to `{path}` was declined{_REFUSED}"
        elif data.get("status") == "denied" or (
            isinstance(error, str) and error.startswith(_PERMISSION_REFUSALS)
        ):
            reason = f"Writing `{path}` was not permitted{_REFUSED}"
        else:
            return  # A preflight like "read it first" is a step, not a refusal.
        key = self.key(path, args.get("project_dir"))
        self.refused[key] = reason
        if folder_only:
            self.refused_folders[key] = url_name
        if tool == _DOWNLOAD_TOOL:
            self.refused_downloads.add(key)

    def read_by_framework(self, key: str) -> None:
        """The framework read this output in full after its latest write."""
        item = self.files.get(key) or self._written_by_executor(key)
        if item is not None and item.written:
            item.verified = True

    def _written_by_executor(self, key: str) -> FileEvidence | None:
        """A file last modified during a successful shell or Python run."""
        if self._compared_every_run(key):
            return None
        stamp = self._stamp(key)
        if not isinstance(stamp, tuple):
            return None
        during = [
            (ok, run)
            for start, end, ok, run in self.exec_windows
            if _changed_in(stamp, start, end)
        ]
        if not during or not all(ok for ok, _ in during):
            return None
        # Dated by the run that wrote it, so a later run can be its check.
        self.files[key] = FileEvidence(
            key, max(run for _, run in during), True, inferred=True, by_script=True
        )
        return self.files[key]

    def _compared_every_run(self, key: str) -> bool:
        """Every executor run had *key* stat'ed before and after: that beats mtime.

        A coarse file clock dates a write made just before a run inside it.
        """
        runs = len(self.exec_windows)
        return runs > 0 and self.compared.get(key, 0) >= runs

    def written_files(self) -> list[str]:
        """Files this turn wrote that are still on disk, outside the scratch folder.

        A requested file a script wrote without naming it counts too; it is
        not recorded, so the completion gate's view of the turn is unchanged.
        """
        keys = [key for key, item in self.files.items() if item.written]
        for path in self.requested:
            key = self.request_key(path)
            if key in self.files or self._compared_every_run(key):
                continue
            stamp = self._stamp(key)
            if isinstance(stamp, tuple) and any(
                ok and _changed_in(stamp, start, end)
                for start, end, ok, _ in self.exec_windows
            ):
                keys.append(key)
        scratch = (self.scratch or "").rstrip("/\\")
        return [
            key
            for key in dict.fromkeys(keys)
            if key not in self.removed
            and not (scratch and key.startswith((scratch + "/", scratch + "\\")))
            and os.path.isfile(key)
        ]

    def inputs_for(self, outputs: list[str]) -> list[str]:
        """The files this turn's tools were given to read, other than *outputs*."""
        written = {self.key(path) for path in outputs}
        scratch = (self.scratch or "").rstrip("/\\")
        return sorted(
            key
            for key in self.read_paths
            if key not in written
            and not (scratch and key.startswith((scratch + "/", scratch + "\\")))
            and os.path.isfile(key)
        )

    def _find_executor_writes(self, key: str) -> None:
        """Record what a script wrote at *key*, or inside it when it is a folder.

        A script builds its output paths at run time, so no tool reports them;
        the file's modification time inside a successful run is the evidence.
        """
        if not any(window[2] for window in self.exec_windows):
            return
        readable = self._readable(key, self.validator)
        if not readable and not self._named_output(key, self.validator):
            return
        if os.path.isfile(key):
            if key not in self.files:
                self._written_by_executor(key)
            return
        # Listing a folder outside the grant reveals more than one named file.
        if not readable or not os.path.isdir(key):
            return
        seen = 0
        for folder, _, names in os.walk(key):
            for name in names:
                seen += 1
                if seen > _MAX_FOLDER_FILES:
                    return
                path = self.key(os.path.join(folder, name))
                if path not in self.files and not (
                    self.scratch and _inside(path, self.scratch)
                ):
                    self._written_by_executor(path)

    def _wrote(self, path: str) -> bool:
        """Whether this turn wrote *path* (a bare name: any file so named)."""
        key = self.request_key(path)
        name = os.path.normcase(path) if ntpath.basename(path) == path else None

        def hit() -> bool:
            return any(
                item.written
                and not (self.scratch and _inside(found, self.scratch))
                and (
                    found == key
                    or (name and os.path.normcase(os.path.basename(found)) == name)
                )
                for found, item in self.files.items()
            )

        if not hit():
            self._find_executor_writes(key)
        return hit()

    def _find_bare_outputs(self, bare: set[str]) -> None:
        """Look for a script-written bare output in the folders the turn named.

        "Also make tables.xlsx" beside a named input lands in that input's
        folder, not the agent's working directory.
        """
        written = {
            os.path.normcase(os.path.basename(key))
            for key, item in self.files.items()
            if item.written
        }
        folders = list(
            dict.fromkeys(
                [
                    os.path.dirname(key)
                    for key, item in self.files.items()
                    if item.written
                ]
                + self.named_folders
                + self.exec_folders
            )
        )
        for path in bare:
            name = os.path.basename(path)
            if os.path.normcase(name) in written:
                continue
            for folder in folders:
                if not (
                    self.scratch
                    and (folder == self.scratch or _inside(folder, self.scratch))
                ):
                    self._find_executor_writes(self.key(os.path.join(folder, name)))

    def delivered(self, tool: str, args: dict, original: Any, delivered: Any) -> None:
        data = _payload(delivered)
        if tool == "read_tool_output":
            archive = self.archives.get(args.get("artifact"))
            if not archive or not isinstance(data.get("content"), str):
                return
            key, version, pages, source_start, source_end, source_total = archive
            item = self.files.get(key)
            if item is None or item.written != version:
                return
            start = data.get("offset", 0)
            pages.page(start, start + len(data["content"]), data.get("total_chars"))
            if pages.observed:
                item.page(source_start, source_end, source_total)
            return
        if tool not in READ_TOOLS:
            return
        raw = _payload(original)
        path = raw.get("file_path") or args.get("file_path") or args.get("path")
        if not isinstance(path, str) or "\x00" in path:
            return
        key = self.key(path, args.get("project_dir"))
        item = self.files.get(key) or self._written_by_executor(key)
        if item is None or not item.written or raw.get("is_binary"):
            return
        content = raw.get("content")
        if isinstance(content, str) and content.strip():
            item.spot_checked = True
        # A numbered line window is not the file's bytes: never a full readback.
        if not isinstance(content, str) or raw.get("start_line") is not None:
            return
        start = raw.get("offset", 0)
        end = start + len(content)
        total = None if raw.get("next_offset") is not None else end
        if data.get("artifact") and data.get("continuation"):
            self.archives[data["artifact"]] = (
                key,
                item.written,
                FileEvidence(key),
                start,
                end,
                total,
            )
            return
        if data.get("truncated") or data.get("content") != content:
            return
        item.page(start, end, total)

    def gaps(
        self,
        answer: str,
        claims_file_write: Callable[[str], bool],
        soft: list[str] | None = None,
        readback: bool = True,
        asserts_file_write: Callable[[str], bool] | None = None,
    ) -> list[str]:
        """Missing work that makes the turn incomplete.

        With no save asked for, nothing written and no "I/we saved", a save
        claim may be information ("downloads are saved to ~/Downloads"); its
        gap goes to *soft*, worth one correction but never an incomplete turn.
        ``readback=False`` drops the read-it-back check, for a turn the model
        call ended before the model could read anything back.
        *asserts_file_write* is *claims_file_write* minus denials ("nothing
        was saved"); it decides whether an answer owned up to a save that was
        refused or failed, and defaults to *claims_file_write*.
        """
        if not self.can_save:
            return []
        asserts_file_write = asserts_file_write or claims_file_write
        required = {self.request_key(path) for path in self.requested}
        # "out\res.csv" with no folder to tie it to: any write ending in it counts.
        relative = {
            self.request_key(path): parts
            for path in self.requested
            if (parts := self._relative_parts(path))
        }
        # "Save it as notes.md in my Documents folder" names the file, not its
        # folder: a write of that file anywhere this turn fulfils it.
        bare = {
            self.key(path)
            for path in self.requested
            if path and ntpath.basename(path) == path
        }
        # A bare or relative name keyed against the cwd is not a path the user gave.
        shown = {
            self.request_key(path): path
            for path in self.requested
            if path and (ntpath.basename(path) == path or self._typed_only(path))
        }
        asserted: set[str] = set()
        claim_without_path = asserted_without_path = False
        admitted = bool(_ADMITS_UNSAVED.search(answer.replace("’", "'")))
        checkable = self.instructed or self.disk_tool_ran
        prose = _drop_refused_quotes(_FENCES.sub("", answer))
        known_names = self._bare_names()
        for sentence in re.split(r"(?<=[.!?])\s+|\n", prose):
            if _EARLIER.search(sentence):
                continue
            sentence = _CODE_BEHAVIOUR.sub(
                "", _CONDITION.sub("", _drop_counterfactual(sentence))
            )
            if not claims_file_write(sentence):
                continue
            named = destination_paths(
                claimed_clause(sentence, claims_file_write), bare_names=known_names
            )
            # A write tool's own backup is its by-product, not a claimed output.
            paths = [path for path in named if not self._is_backup(path)]
            if named and not paths:
                continue
            # "Saved report.json with the errors in app.log": the log it read,
            # but only beside a save this run really made.
            cited = _cited_paths(sentence, known_names) & set(paths)
            if cited:
                saved = [
                    path
                    for path in mentioned_paths(sentence, known_names)
                    if path not in cited and self._wrote(path)
                ]
                if saved:
                    paths = [p for p in paths if p not in cited] or saved
            if not checkable and not _FIRST_PERSON.search(sentence):
                if soft is not None:
                    soft.extend(
                        f"The answer says `{path}` was saved, but no tool wrote it this turn."
                        for path in paths
                    )
                    if not paths:
                        soft.append(
                            "The answer says a file was saved, but no tool wrote one this turn."
                        )
                continue
            required.update(self.request_key(path) for path in paths)
            if asserts_file_write(sentence):
                asserted.update(self.request_key(path) for path in paths)
                asserted_without_path |= not paths
            relative.update(
                (self.request_key(path), parts)
                for path in paths
                if (parts := self._relative_parts(path))
            )
            bare.update(self.key(p) for p in paths if ntpath.basename(p) == p)
            shown.update(
                (self.request_key(p), p)
                for p in paths
                if ntpath.basename(p) == p or self._typed_only(p)
            )
            claim_without_path |= not paths
        gaps = self.cleanup_gaps(answer)
        for path in required:
            if not any(
                item.written and (key == path or _inside(key, path))
                for key, item in self.files.items()
            ):
                self._find_executor_writes(path)
        self._find_bare_outputs(bare)

        bare_names = {os.path.basename(path) for path in bare}

        def requested(path: str) -> bool:
            # A named folder is fulfilled by the files written inside it.
            return (
                path in required
                or any(_inside(path, f) for f in required)
                or any(_under(path, parts) for parts in relative.values())
                or os.path.normcase(ntpath.basename(path)) in bare_names
                or (
                    _in_named_folder(path, bare_names)
                    and not (self.scratch and _inside(path, self.scratch))
                )
            )

        written = [
            key
            for key, item in self.files.items()
            if item.written and not (self.scratch and _inside(key, self.scratch))
        ]
        written_names = {os.path.basename(key) for key in written}

        def aimed_at(key: str, path: str) -> bool:
            """Whether the write or download recorded under *key* was for *path*."""
            return (
                key == path
                or _inside(key, path)
                or (path in bare and os.path.basename(key) == os.path.basename(path))
            )

        def refusal(path: str) -> str | None:
            """Why the user's side turned down the write this obligation names."""
            for key, reason in self.refused.items():
                if aimed_at(key, path) or (
                    key in self.refused_folders and folder_target(path, key)
                ):
                    return reason
            return None

        def folder_target(path: str, folder: str) -> bool:
            """Whether *path* is the file a download refused at *folder* would write."""
            url_name = self.refused_folders[folder]
            if url_name:
                # The URL names the file, so no other file was this download's.
                return (path in bare or _inside(path, folder)) and os.path.normcase(
                    os.path.basename(path)
                ) == os.path.normcase(url_name)
            # No file name anywhere: only the name the request gives the download.
            return (path in bare or _inside(path, folder)) and _named_as_download(
                self.query, path, folder
            )

        def download_failed(path: str) -> bool:
            """Whether a download that ran and failed was the save *path* names."""
            for key, url_name in self.failed_downloads.items():
                if aimed_at(key, path):
                    return True
                if url_name is None or not (path in bare or _inside(path, key)):
                    continue
                same = os.path.normcase(os.path.basename(path)) == os.path.normcase(
                    url_name
                )
                if same or _named_as_download(self.query, path, key):
                    return True
            return False

        def unwritten(path: str) -> bool:
            if path in bare and (
                os.path.basename(path) in written_names
                # "Saved in `reports`": a bare folder name, wherever it is.
                or any(
                    _in_named_folder(key, {os.path.basename(path)}) for key in written
                )
            ):
                return False
            if path in relative and any(_under(key, relative[path]) for key in written):
                return False
            return not any(
                item.written and (key == path or _inside(key, path))
                for key, item in self.files.items()
            )

        # A folder the request names only as where a bare file goes.
        files_for = {
            path: [name for name in bare if _named_as_download(self.query, name, path)]
            for path in required - bare
        }
        download_folders = set(self.refused_folders) | {
            key
            for key, url_name in self.failed_downloads.items()
            if url_name is not None
        }

        for path in sorted(required):
            if unwritten(path):
                refused = refusal(path)
                if (
                    (refused or download_failed(path))
                    and admitted
                    and not asserted_without_path
                    and (path not in asserted)
                ):
                    # "No" is a finished answer once the reply says so.
                    continue
                reason = self.uninspectable.get(path)
                name = shown.get(path, path)
                if refused:
                    if refused not in gaps:
                        gaps.append(refused)
                elif reason:
                    gaps.append(f"Could not inspect `{name}`: {reason}")
                elif any(unwritten(name) for name in files_for.get(path, ())):
                    # The folder's missing file is listed under its own name.
                    continue
                elif files_for.get(path) or path in download_folders:
                    gaps.append(f"Nothing was saved in `{name}` this turn.")
                else:
                    gaps.append(
                        f"No successful write to `{name}` is recorded for this turn."
                    )
        pathless_open = not required and (
            claim_without_path
            or (
                self.save_requested
                and not (admitted and set(self.refused) - self.refused_downloads)
            )
        )
        # A file the request names ("Write C:\w\inventory.csv with ...") that a
        # script produced is that save, though no tool reported its path.
        named = (
            {self.request_key(path) for path in named_outputs(self.query)}
            if pathless_open
            else set()
        )
        for key in named - set(self.files):
            self._find_executor_writes(key)
        if pathless_open and not any(
            item.direct
            and item.written
            and (not item.inferred or item.path in named)
            and not (self.scratch and _inside(item.path, self.scratch))
            for item in self.files.values()
        ):
            gaps.append(
                "The requested output file has no recorded successful write; an earlier side-effect file does not fulfill that save."
            )
        pathless_save = not required and (self.save_requested or claim_without_path)
        for item in self.files.values() if readback else ():
            # Requested or claimed outputs need readback; an ordinary edit does not.
            data_output = (
                pathless_save
                and item.direct
                and os.path.splitext(item.path)[1].lower() not in _CODE_SUFFIXES
            )
            needs_text_readback = (
                os.path.splitext(item.path)[1].lower() not in _BINARY_SUFFIXES
            )
            if (
                needs_text_readback
                and (data_output or requested(item.path))
                and not item.observed
                and not item.verified
                and not item.checked
                and not item.known
                and not self._large_and_checked(item)
            ):
                gaps.append(f"`{item.path}`{_UNREAD}")
        return gaps

    def _is_backup(self, path: str) -> bool:
        """Whether *path* names a backup a write tool made, this turn or before.

        By file name too: answers shorten the backup folder ("backups\\...\\").
        A file on disk in GAIA's backup folder is one an earlier turn made.
        """
        key = self.key(path)
        if (
            key in self.backups
            or os.path.normcase(ntpath.basename(path)) in self.backup_names
        ):
            return True
        cache_dir = getattr(self.validator, "cache_dir", None)
        folder = self.key(str((cache_dir or gaia_home() / "cache") / "backups"))
        return _inside(key, folder) and os.path.isfile(key)

    def _large_and_checked(self, item: FileEvidence) -> bool:
        """A large script output shown in part counts; a small one is read whole."""
        named = re.compile(
            rf"(?<![\w.-]){re.escape(os.path.basename(item.path))}(?![\w-])"
        )
        if not item.by_script or not (
            item.spot_checked
            or any(
                run > item.written and named.search(text)
                for run, text in self.summaries
            )
        ):
            return False
        try:
            return os.path.getsize(item.path) > _FULL_READ_LIMIT
        except OSError:
            return False

    def read_coverage_gap(self, answer: str) -> str | None:
        """An "I read every one of N files" claim that far outruns the reads on record.

        Files this turn wrote are outputs, not sources, so reading them back
        does not count. After a script or indexer ran, any file may have been
        read, so nothing is claimed against it.
        """
        claimed = claimed_full_read(answer)
        if claimed is None or claimed < 3 or self.bulk_read:
            return None
        written = {key for key, item in self.files.items() if item.written}
        opened = len(self.read_paths - written)
        if opened * 2 >= claimed:
            return None
        return (
            f"The answer says all {claimed} files were read, but only {opened} "
            f"{'was' if opened == 1 else 'were'} opened this turn."
        )

    def cleanup_gaps(self, answer: str) -> list[str]:
        """A deletion claim needs a concrete path observed disappearing."""
        gaps = []
        bare_names = self._bare_names()
        for sentence in re.split(r"(?<=[.!?])\s+|\n", _FENCES.sub("", answer)):
            if re.search(
                r"\b(?:not|never|unable|couldn't|didn't|would|should|if)\b",
                sentence,
                re.I,
            ):
                continue
            # A report of this turn's action, not "deleted files go to the bin".
            claim = re.search(
                r"\b(?:I|I've|I have|we|we've|we have|successfully|also)\s+"
                r"(?:\w+\s+)?(?:removed|deleted|cleaned up)\s+",
                sentence,
                re.I,
            )
            terse = (
                None
                if claim
                else re.match(r"\s*(?:removed|deleted|cleaned up)\s+", sentence, re.I)
            )
            match = claim or terse
            if not match:
                continue
            tail = sentence[match.end() :]
            # Removing a file from an index or a list leaves it on disk.
            if _FROM_COLLECTION.search(tail):
                continue
            first = _TARGET.search(tail)
            # A terse "Deleted x" report must name a path, not a category.
            if terse and (
                not first
                or first.start()
                or _path_token(first, bare_names, True) is None
            ):
                continue
            is_file = re.match(
                r"(?:the |all |my |temporary |scratch |temp )*(?:files?|artifacts?)\b",
                tail,
                re.I,
            )
            if not is_file and (
                not first or _path_token(first, bare_names, True) is None
            ):
                continue
            if first and first.group(4) and _path_token(first, bare_names, True):
                after = tail[first.end() :].split(None, 1)
                # "removed README.md references": the path modifies another noun.
                if after and after[0].strip(".,;:!?").lower() not in {
                    "",
                    "and",
                    "or",
                    "from",
                    "in",
                    "at",
                    "to",
                    "as",
                    "too",
                }:
                    continue
            paths = destination_paths(tail, bare_names=bare_names, allow_bare=True)
            if not paths:
                gaps.append(
                    "The cleanup claim names no concrete files whose removal can be verified. Name the removed paths or omit that claim."
                )
            for path in paths:
                key = self.key(path)
                # An absent, untouched path already agrees with the claim.
                if key not in self.removed and (
                    key in self.files or os.path.lexists(key)
                ):
                    gaps.append(f"No removal of `{key}` was observed this turn.")
        return gaps


def blocking_gaps(gaps: list[str]) -> list[str]:
    """The *gaps* that leave the turn unfinished.

    A file that was written and not read back afterwards exists: that is a
    caveat to state, not missing work.
    """
    return [gap for gap in gaps if not gap.endswith(_UNREAD)]


def caveated_answer(answer: str | None, gaps: list[str]) -> str:
    """Keep the model's answer and name what could not be confirmed after it."""
    if not answer or not answer.strip():
        return incomplete_answer(gaps)
    if all(gap.endswith((_REFUSED, _UNCONFIRMED)) for gap in gaps):
        return f"{answer.rstrip()}\n\n" + "\n".join(gaps)
    if not blocking_gaps(gaps):
        return f"{answer.rstrip()}\n\n" + "\n".join(
            f"Not checked: {gap}" for gap in gaps
        )
    return f"{answer.rstrip()}\n\nI couldn't confirm all of this:\n\n" + "\n".join(
        f"- {gap[:1].upper()}{gap[1:]}" for gap in gaps
    )


def saved_before_error(paths: list[str]) -> str:
    """Name the files a turn saved before a failed model call ended it."""
    if len(paths) == 1:
        return f"Saved before the error: `{paths[0]}`."
    return "Saved before the error:\n\n" + "\n".join(f"- `{p}`" for p in paths)


def incomplete_answer(gaps: list[str]) -> str:
    """Framework-owned result for a turn that produced no answer to keep."""
    if gaps and all(gap.endswith((_REFUSED, _UNCONFIRMED)) for gap in gaps):
        # Nothing is left to finish: the user's side turned the write down.
        return "\n".join(gaps)
    return (
        "I can't confirm this is done:\n\n"
        + "\n".join(f"- {gap[:1].upper()}{gap[1:]}" for gap in gaps)
        + "\n\nTreat it as unfinished — ask me to pick it up and I'll finish "
        "the missing parts."
    )
