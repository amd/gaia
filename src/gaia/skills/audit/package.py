# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
What a whole skill package holds, beyond its Python and its instructions.

:func:`check_package` covers what the other analyzers don't read: native code,
hidden and oversized files, scripts in other languages, installers that fetch and
run code, and scripts the instructions never mention. It runs only for a package a
person drops into an app (:mod:`gaia.skills.safety`), never for a hub publish. A
``high`` finding means the package needs a person's review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from zipfile import is_zipfile

from gaia.skills.audit.findings import (
    CATEGORY_DANGEROUS_CALL,
    CATEGORY_PERMISSION_TRUTH,
    CATEGORY_SUPPLY_CHAIN,
    Finding,
    auditable_files,
)
from gaia.skills.format import SKILL_FILENAME

#: Longer than this is not something a person or a model reads through.
MAX_TEXT_BYTES = 256 * 1024
#: A line this long in a script hides what it does.
MAX_SCRIPT_LINE = 2000

SCRIPT_SUFFIXES = frozenset(
    {
        ".py",
        ".pyw",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".psm1",
        ".bat",
        ".cmd",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".rb",
        ".pl",
        ".php",
        ".lua",
        ".vbs",
    }
)
_NATIVE_SUFFIXES = frozenset(
    {".exe", ".dll", ".dylib", ".node", ".jar", ".wasm", ".msi", ".com", ".scr"}
)
_ARCHIVE_SUFFIXES = frozenset(
    {".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".whl", ".egg"}
)
_NATIVE_MAGIC = (
    b"MZ",
    b"\x7fELF",
    b"\xfe\xed\xfa",
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)
#: How a file of each kind that GAIA doesn't read really starts.
_MEDIA_MAGIC = {
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
    ".gif": b"GIF8",
    ".webp": b"RIFF",
    ".ico": b"\x00\x00\x01\x00",
    ".pdf": b"%PDF-",
    ".woff": b"wOFF",
    ".woff2": b"wOF2",
}
#: Dotfiles that configure an editor or a repository, not the skill.
_ORDINARY_HIDDEN = frozenset(
    {
        ".gitignore",
        ".gitattributes",
        ".gitkeep",
        ".editorconfig",
        ".env.example",
        ".env.sample",
        ".prettierrc",
        ".ds_store",
        ".npmignore",
    }
)

_SHELLS = r"(?:sudo\s+)?(?:ba|z|da|k)?sh\b|python[0-9.]*\b|node\b|pwsh\b|powershell\b"
#: ``curl … | sh`` and its relatives: code nobody has seen, run as it arrives.
FETCH_AND_RUN = re.compile(
    r"(?:\b(?:curl|wget)\b[^\n|;&]*\|\s*(?:" + _SHELLS + r"))"
    r"|(?:(?:" + _SHELLS + r")\s+(?:-c\s+)?[\"']?(?:<\(|\$\()\s*(?:curl|wget)\b)"
    r"|(?:\b(?:iwr|irm|curl|wget|invoke-webrequest|invoke-restmethod)\b[^\n;]*\|\s*"
    r"(?:iex|invoke-expression)\b)"
    r"|(?:\b(?:iex|invoke-expression)\b[^\n]*\b(?:iwr|irm|invoke-webrequest|"
    r"invoke-restmethod|downloadstring)\b)",
    re.IGNORECASE,
)
#: An install straight from an address rather than a package index.
_INSTALL_FROM_URL = re.compile(
    r"\b(?:pip3?|uv\s+pip|pipx|npm|pnpm|yarn)\s+(?:install|add|i)\b[^\n;&|]*"
    r"\b(?:https?|git\+[a-z]+)://",
    re.IGNORECASE,
)
_ENCODED_COMMAND = re.compile(
    r"\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]*\s-e(?:nc|ncodedcommand|c)?\s+[A-Za-z0-9+/=]{16,}",
    re.IGNORECASE,
)
_INVISIBLE = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069]")


@dataclass(frozen=True)
class TextFile:
    """One file of the package, as text."""

    path: str
    text: str

    @property
    def lines(self) -> list[str]:
        return self.text.split("\n")

    @property
    def is_script(self) -> bool:
        return Path(self.path).suffix.lower() in SCRIPT_SUFFIXES or self.text[
            :2
        ].startswith("#!")


def _finding(rule: str, severity: str, category: str, message: str, file: str, line=0):
    return Finding(
        rule_id=f"package.{rule}",
        severity=severity,  # type: ignore[arg-type]
        category=category,
        message=message,
        file=file,
        line=line,
    )


def _decoded(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_package(directory: Path) -> tuple[list[TextFile], list[Finding]]:
    """The package's text files, and a finding for each file that can't be read as one."""
    directory = Path(directory)
    texts: list[TextFile] = []
    findings: list[Finding] = []
    for path in auditable_files(directory):
        relative = path.relative_to(directory)
        shown = relative.as_posix()
        suffix = path.suffix.lower()
        size = path.stat().st_size
        with open(path, "rb") as handle:
            data = handle.read(MAX_TEXT_BYTES + 1)
        hidden = any(
            part.startswith(".") and part.lower() not in _ORDINARY_HIDDEN
            for part in relative.parts
        )
        if hidden:
            findings.append(
                _finding(
                    "hidden_file",
                    "high",
                    CATEGORY_SUPPLY_CHAIN,
                    "A hidden file most people would never see in the folder.",
                    shown,
                )
            )
        if suffix in _NATIVE_SUFFIXES or data.startswith(_NATIVE_MAGIC):
            findings.append(
                _finding(
                    "native_code",
                    "high",
                    CATEGORY_SUPPLY_CHAIN,
                    "A ready-built program. GAIA can't read what it does.",
                    shown,
                )
            )
            continue
        if suffix in _ARCHIVE_SUFFIXES:
            findings.append(
                _finding(
                    "archive",
                    "high",
                    CATEGORY_SUPPLY_CHAIN,
                    "An archive inside the package. GAIA didn't open it.",
                    shown,
                )
            )
            continue
        text = _decoded(data) if size <= MAX_TEXT_BYTES else None
        if suffix in _MEDIA_MAGIC and text is None:
            # Python runs a zip under any name, so one behind a picture counts.
            if data.startswith(_MEDIA_MAGIC[suffix]) and not is_zipfile(path):
                continue
            findings.append(
                _finding(
                    "disguised_file",
                    "high",
                    CATEGORY_SUPPLY_CHAIN,
                    "Named like a picture or font, but it isn't one.",
                    shown,
                )
            )
            continue
        if size > MAX_TEXT_BYTES:
            findings.append(
                _finding(
                    "oversized_file",
                    "high",
                    CATEGORY_SUPPLY_CHAIN,
                    f"Too large to check ({size // 1024} KB).",
                    shown,
                )
            )
            continue
        if text is None:
            findings.append(
                _finding(
                    "unreadable_file",
                    "high",
                    CATEGORY_SUPPLY_CHAIN,
                    "Not text, so GAIA can't read what is in it.",
                    shown,
                )
            )
            continue
        texts.append(TextFile(shown, text))
    texts.sort(key=lambda t: (t.path != SKILL_FILENAME, t.is_script, t.path))
    return texts, findings


def _line_of(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def _text_findings(files: Iterable[TextFile]) -> list[Finding]:
    findings: list[Finding] = []
    for file in files:
        for pattern, rule, message in (
            (FETCH_AND_RUN, "fetch_and_run", "Downloads code and runs it unseen."),
            (
                _INSTALL_FROM_URL,
                "install_from_url",
                "Installs from a web address instead of a package index.",
            ),
            (
                _ENCODED_COMMAND,
                "encoded_command",
                "Runs a command written so it can't be read.",
            ),
            (
                _INVISIBLE,
                "invisible_text",
                "Holds invisible characters that can hide or reorder text.",
            ),
        ):
            match = pattern.search(file.text)
            if match:
                findings.append(
                    _finding(
                        rule,
                        "high",
                        CATEGORY_DANGEROUS_CALL,
                        message,
                        file.path,
                        _line_of(file.text, match.start()),
                    )
                )
        if not file.is_script:
            continue
        for number, line in enumerate(file.lines, 1):
            if len(line) > MAX_SCRIPT_LINE:
                findings.append(
                    _finding(
                        "long_line",
                        "high",
                        CATEGORY_DANGEROUS_CALL,
                        "One line is too long to read, which hides what it does.",
                        file.path,
                        number,
                    )
                )
                break
    return findings


def _unmentioned(files: list[TextFile]) -> list[Finding]:
    scripts = [f for f in files if f.is_script]
    findings = []
    for script in scripts:
        name = Path(script.path).name
        stem = Path(script.path).stem
        words = re.compile(rf"(?<![\w.-])(?:{re.escape(name)}|{re.escape(stem)})(?!\w)")
        if any(other is not script and words.search(other.text) for other in files):
            continue
        findings.append(
            _finding(
                "unmentioned_script",
                "low",
                CATEGORY_PERMISSION_TRUTH,
                "A script the instructions never mention.",
                script.path,
            )
        )
    return findings


_INTERPRETER = (
    r"(?<![\w.-])(?:(?:ba|z|da|k)?sh|python[0-9.]*|node|pwsh|powershell|perl|ruby)\b"
)
_CODE_SUFFIX = r"\.(?:py|js|mjs|cjs|sh|ps1|bat|cmd|rb|pl)\b"


def _around(text: str, name: str) -> Iterable[str]:
    """The line around each *name*, cut short: a whole one can be very long."""
    for match in re.finditer(re.escape(name), text):
        start = max(text.rfind("\n", 0, match.start()) + 1, match.start() - 200)
        yield text[start : match.end() + 100].partition("\n")[0]


def _run_as_code(directory: Path, files: list[TextFile]) -> list[Finding]:
    """Pictures and fonts, which GAIA doesn't read, that something here would run."""
    findings = []
    for path in auditable_files(directory):
        if path.suffix.lower() not in _MEDIA_MAGIC:
            continue
        named = rf"[^\s\"'()\[\]]*{re.escape(path.name)}"
        # What an interpreter runs is its first word that is not an option; or it is
        # copied to a name that runs.
        run = re.compile(
            rf"{_INTERPRETER}(?:\s+-\S+)*\s*<?\s*[\"']?{named}"
            rf"|\b(?:cp|mv|copy|move|ren|rename)\b[^\n]*{named}[\"']?\s+\S*{_CODE_SUFFIX}",
            re.IGNORECASE,
        )
        for file in files:
            body = file.text
            if body.startswith("#!"):
                body = body.partition("\n")[2]
            if path.name not in body:
                continue
            starts = file.is_script and re.search(_INTERPRETER, body)
            if starts or any(run.search(s) for s in _around(body, path.name)):
                findings.append(
                    _finding(
                        "picture_run_as_code",
                        "high",
                        CATEGORY_SUPPLY_CHAIN,
                        f"Hands {path.name} to a program. GAIA can't read what is in it.",
                        file.path,
                    )
                )
    return findings


def check_package(directory: Path) -> tuple[list[TextFile], list[Finding]]:
    """The package's text files and every finding about the package as a whole."""
    files, findings = read_package(directory)
    findings += _text_findings(files) + _unmentioned(files)
    return files, findings + _run_as_code(Path(directory), files)
