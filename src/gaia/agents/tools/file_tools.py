# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Shared File Search and Management Tools.

Provides common file search and read operations that can be used across multiple agents.
These tools are agent-agnostic and don't depend on specific agent functionality.
"""

import ast
import codecs
import csv
import fnmatch
import heapq
import itertools
import math
import mimetypes
import os
import platform
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Optional

from gaia.agents.base.file_snapshots import before_change
from gaia.agents.base.verification import NOT_EXECUTED
from gaia.agents.install_hints import missing_package_hint
from gaia.agents.tools import search_scope
from gaia.agents.tools.document_text import (
    document_type,
    index_only_error,
    read_document,
    text_page_notes,
    with_small_limit_warning,
)
from gaia.agents.tools.file_edit import (
    after_excerpt,
    apply_unique_replacement,
    file_read_record,
    masked_secret_refusal,
    read_first_preflight,
    stamp_of,
    turn_of,
)
from gaia.agents.tools.path_access import (
    missing_file_error,
    read_access_error,
    readable_entry,
)
from gaia.agents.tools.protected_folders import (
    ASKING,
    DENIED,
    ProtectedFolders,
    macos_access,
)
from gaia.agents.tools.search_scope import (
    DEEP_ROOT_DEPTH,
    confine_roots,
    is_broad_root,
    is_link,
    root_depth,
    search_roots,
)
from gaia.agents.tools.text_files import (
    match_excerpt,
    read_exact,
    read_text,
    text_encoding,
    write_exact,
)
from gaia.agents.tools.workspace_paths import _resolve_target, _workspace_default
from gaia.filesystem.name_match import fold_name, strip_accents
from gaia.logger import get_logger
from gaia.security import BackupError
from gaia.utils.image_formats import IMAGE_EXTENSIONS
from gaia.utils.sizes import format_size
from gaia.utils.text_decoding import TRIED_ENCODINGS, decode_text
from gaia.utils.user_folders import documents_dir

logger = get_logger(__name__)


def _read_delimited_rows(content: str, delimiter: str) -> tuple:
    """Rows, column names and a note on the header.

    A first row that holds a number where the rows below do, and that the
    sniffer doesn't take for a header, is data: every row is read and the
    columns are numbered 1, 2, …, because local models trust the totals they
    are given. Numbers that look like years (``Region,2024,2025``)
    keep the header, with a note that it may be data.
    """
    lines = content.splitlines()
    first_rows = list(itertools.islice(csv.reader(lines, delimiter=delimiter), 2))
    if not first_rows:
        return [], [], None

    header_note = None
    fieldnames = None
    if len(first_rows) > 1:
        try:
            sniffer_says_header = csv.Sniffer().has_header(content[:4096])
        except (csv.Error, ValueError):
            sniffer_says_header = True

        def numeric(value: str) -> bool:
            try:
                float(value.strip())
                return True
            except ValueError:
                return False

        def year_like(value: str) -> bool:
            value = value.strip()
            return value.isdigit() and 1900 <= int(value) <= 2100

        repeated_numeric = [
            first
            for i, first in enumerate(first_rows[0])
            if numeric(first) and i < len(first_rows[1]) and numeric(first_rows[1][i])
        ]
        if not sniffer_says_header and repeated_numeric:
            if not all(year_like(v) for v in repeated_numeric):
                fieldnames = [str(i + 1) for i in range(len(first_rows[0]))]
                header_note = (
                    "This file has no header row, so every row was read as data "
                    "and the columns are numbered 1, 2, … in file order."
                )
            else:
                first_row_preview = repr(first_rows[0][:10])
                if len(first_rows[0]) > 10 or len(first_row_preview) > 200:
                    first_row_preview = first_row_preview[:200] + "..."
                header_note = (
                    "The first row was read as column names. If it is actually data, "
                    "row counts and totals exclude it; check the file to confirm. "
                    f"First row: {first_row_preview}."
                )

    reader = csv.DictReader(lines, fieldnames=fieldnames, delimiter=delimiter)
    rows = [dict(row) for row in reader]
    return rows, reader.fieldnames or [], header_note


def _canonical_tool_already_registered(tool_name: str, module_name: str) -> bool:
    """Return whether a canonical implementation already owns *tool_name*.

    File-search is composed with the file-I/O and filesystem mixins in several
    profiles. Those mixins provide the authoritative implementations for the
    overlapping generic tools; checking the registry before defining another
    closure makes the result independent of registrar order.
    """
    from gaia.agents.base.tools import _BUILD_NAMES, _TOOL_REGISTRY

    # The process-wide registry outlives an Agent.  Only reuse a canonical
    # implementation that was registered earlier in this same build; an entry
    # left by a different Agent belongs to that Agent's workspace and policy.
    build = _BUILD_NAMES.get()
    if build is None or tool_name not in build:
        return False

    entry = _TOOL_REGISTRY.get(tool_name)
    function = entry.get("function") if entry else None
    return getattr(function, "__module__", None) == module_name


def _tool_or_reuse(tool_name: str, canonical_module: str, **kwargs):
    """Register a tool unless its canonical sibling is already registered."""
    from gaia.agents.base.tools import tool

    if _canonical_tool_already_registered(tool_name, canonical_module):
        return lambda function: function
    return tool(**kwargs)


#: Root-level operating-system trees a deep search walks last, so they cannot
#: spend the budget before user folders. Applied only at a filesystem root,
#: never to a named folder such as ``~/Library``.
_DEEP_SYSTEM_DIRS = frozenset(
    {"System", "Library", "private", "usr", "opt", "proc", "sys", "dev", "run", "snap"}
)

#: Version-control and dependency folders content search does not descend into
#: (thousands of files, none the user wrote); searching one directly still works.
_CONTENT_SEARCH_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
    }
)

#: Never text, so content search skips them without opening them.
_BINARY_SUFFIXES = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".tif",
        ".tiff",
        ".pdf",
        ".zip",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".tar",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".pyd",
        ".pyc",
        ".o",
        ".obj",
        ".a",
        ".lib",
        ".bin",
        ".db",
        ".sqlite",
        ".mp3",
        ".mp4",
        ".wav",
        ".mov",
        ".mkv",
        ".avi",
        ".m4a",
        ".flac",
        ".ogg",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".xls",
        ".doc",
        ".ppt",
        ".odt",
        ".ods",
        ".odp",
        ".jar",
        ".class",
        ".whl",
        ".npy",
        ".pkl",
        ".parquet",
        ".onnx",
        ".gguf",
        ".safetensors",
    }
)


def _looks_like_text(path: Path) -> bool:
    """No NUL in the first 4 KB, which is how grep tells text from binary.

    UTF-16/32 text is full of NUL bytes, so a file with one of their BOMs is
    judged on its decoded characters instead.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError as exc:
        logger.debug("Could not sniff %s: %s", path, exc)
        return False
    for boms, encoding in (
        ((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE), "utf-32"),
        ((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE), "utf-16"),
    ):
        if head.startswith(boms):
            return "\x00" not in head.decode(encoding, errors="ignore")
    return b"\x00" not in head


#: Rows searched for a table's header below title and note rows.
HEADER_SEARCH_ROWS = 20


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _relative_time(dt: datetime) -> str:
    """Convert a datetime to a human-readable relative time string."""
    now = datetime.now()
    diff = now - dt
    seconds = diff.total_seconds()

    if seconds < 60:
        return "just now"
    elif seconds < 3600:
        minutes = int(seconds / 60)
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    elif seconds < 86400:
        hours = int(seconds / 3600)
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    elif seconds < 172800:
        return "yesterday"
    elif seconds < 604800:
        days = int(seconds / 86400)
        return f"{days} days ago"
    elif seconds < 2592000:
        weeks = int(seconds / 604800)
        return f"{weeks} week{'s' if weeks != 1 else ''} ago"
    else:
        return dt.strftime("%Y-%m-%d")


def _header_row_index(rows: List[tuple]) -> int:
    """The row that names a sheet's columns, below any title or note rows.

    Real spreadsheets put a title ("FY2024 Budget vs Actual by Department") and
    notes above the table. Taking row 0 as the header turned every column into
    Column_1..Column_4 and a model filled the values it could not see.

    The header is the first row that spans the table's full width with text in
    every cell. A sheet with no such row keeps row 0, as before.

    Row 0 is also kept whenever it already looks like a header (2+ filled,
    all-text cells) — otherwise a text-only sheet whose header has an unused
    trailing column narrower than its data rows would skip row 0 for the
    first data row, silently dropping it from the results.
    """
    head = rows[:HEADER_SEARCH_ROWS]
    filled = [[c for c in r if c is not None and str(c).strip()] for r in head]
    if len(filled[0]) >= 2 and all(isinstance(c, str) for c in filled[0]):
        return 0
    width = max((len(cells) for cells in filled), default=0)
    if width < 2:
        return 0
    for i, cells in enumerate(filled):
        if len(cells) == width and all(isinstance(c, str) for c in cells):
            return i
    return 0


def _match_column(name: str, columns: List[str]) -> str | None:
    """The column *name* means: exact, else the one column equal ignoring case."""
    name = name.strip()
    if name in columns:
        return name
    folded = [c for c in columns if c.strip().casefold() == name.casefold()]
    return folded[0] if len(folded) == 1 else None


def _python_syntax_error(source: str, filename: str) -> str | None:
    """The SyntaxError *source* would raise on import, or None if it is valid.

    Uses ``compile`` rather than ``ast.parse``: the parser accepts a dedented
    ``return``, a stray ``yield``/``await``, ``break`` outside a loop and
    duplicate argument names — all of which fail at import. #3733's own
    corruption (``return 0`` dedented out of ``main()``) is one of them.
    Grammar is the running interpreter's, so syntax newer than the host
    Python reads as invalid.
    """
    try:
        compile(source, filename, "exec")
    except (SyntaxError, ValueError) as e:  # ValueError: source has null bytes
        return str(e)
    return None


DATE_RANGE_FORMATS = (
    "quarter ('2025-Q1', 'Q1 2025', 'Q1-2025', '2025 Q1', \"Q1'25\", "
    "'first quarter 2025'), year ('2025'), month ('2025-03'), "
    "day ('2025-03-15'), or a range of those joined by ' to ' or ':' "
    "('2025-01 to 2025-06')"
)

_QUARTER_MONTHS = {1: (1, 3), 2: (4, 6), 3: (7, 9), 4: (10, 12)}
_ORDINAL_QUARTERS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
}
_QUARTER_NUM = r"(?:Q|Qtr\.?|Quarter)\s*(?P<q>[1-4])"
_YEAR4 = r"(?P<year>\d{4})"
_QUARTER_PATTERNS = (
    (re.compile(rf"^{_YEAR4}\s*[-/]?\s*{_QUARTER_NUM}$", re.I), False),
    (re.compile(rf"^{_QUARTER_NUM}\s*[-/,]?\s*{_YEAR4}$", re.I), False),
    (re.compile(rf"^{_QUARTER_NUM}\s*['’](?P<year>\d{{2}})$", re.I), True),
    (re.compile(rf"^(?P<q>[1-4])Q\s*[-/]?\s*{_YEAR4}$", re.I), False),
    (re.compile(r"^(?P<q>[1-4])Q\s*['’]?(?P<year>\d{2})$", re.I), True),
)
_ORDINAL_QUARTER_RE = re.compile(
    r"^(?P<ord>first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\s+"
    r"(?:of\s+)?(?P<year>\d{4})$",
    re.I,
)
_RANGE_SPLIT_RE = re.compile(r"\s+to\s+|\s*:\s*", re.I)
# Quarter-looking text the patterns above can't read; dateutil would misplace it.
_QUARTER_TOKEN_RE = re.compile(r"\bQ[1-4]\b|\b[1-4]Q|\bqtrs?\b|\bquarter", re.I)


def _parse_date_value(value: str):
    """Parse one date expression into an inclusive ("YYYY-MM", "YYYY-MM") span.

    Returns None when *value* is not one of the supported forms.
    """
    v = value.strip()
    for pattern, two_digit_year in _QUARTER_PATTERNS:
        m = pattern.match(v)
        if m:
            if two_digit_year:
                # Python's %y pivot: '69-'99 are 1900s, '00-'68 are 2000s.
                year = datetime.strptime(m.group("year"), "%y").year
            else:
                year = int(m.group("year"))
            start, end = _QUARTER_MONTHS[int(m.group("q"))]
            return f"{year:04d}-{start:02d}", f"{year:04d}-{end:02d}"
    m = _ORDINAL_QUARTER_RE.match(v)
    if m:
        year = int(m.group("year"))
        start, end = _QUARTER_MONTHS[_ORDINAL_QUARTERS[m.group("ord").lower()]]
        return f"{year:04d}-{start:02d}", f"{year:04d}-{end:02d}"
    if re.fullmatch(r"\d{4}", v):
        return f"{v}-01", f"{v}-12"
    for fmt in ("%Y-%m", "%Y-%m-%d"):
        try:
            ym = datetime.strptime(v, fmt).strftime("%Y-%m")
        except ValueError:
            continue
        return ym, ym
    return None


def _read_cell_date(value):
    """Read a data cell as (("YYYY-MM", "YYYY-MM"), day), or None.

    The span is inclusive: a quarter, year or month cell ('2025-Q1', '2025')
    spans its whole period; any other date dateutil can read spans its one
    month. ``day`` is the datetime when the cell names a day, else None.
    Quarter-looking text no pattern reads ('Q1', 'Q3 FY25') is None:
    dateutil would file it under a made-up month.
    """
    if isinstance(value, datetime):
        ym = value.strftime("%Y-%m")
        return (ym, ym), value
    text = str(value).strip()
    span = _parse_date_value(text)
    if span is not None:
        try:
            return span, datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return span, None
    if _QUARTER_TOKEN_RE.search(text):
        return None
    from dateutil import parser as date_parser

    try:
        dt = date_parser.parse(text, fuzzy=True)
    except (ValueError, TypeError, OverflowError):
        return None
    ym = dt.strftime("%Y-%m")
    return (ym, ym), dt


def _cell_month_span(value):
    """The inclusive ("YYYY-MM", "YYYY-MM") span a data cell is dated in, or None."""
    cell = _read_cell_date(value)
    return None if cell is None else cell[0]


def parse_date_range(date_range: str):
    """Parse an ``analyze_data_file`` date_range into inclusive month bounds.

    Returns ("YYYY-MM", "YYYY-MM") or None if the expression is unsupported
    (see ``DATE_RANGE_FORMATS``) or its start falls after its end.
    """
    parts = _RANGE_SPLIT_RE.split(date_range.strip())
    if len(parts) == 1:
        return _parse_date_value(parts[0])
    if len(parts) != 2:
        return None
    first, last = _parse_date_value(parts[0]), _parse_date_value(parts[1])
    if first is None or last is None or first[0] > last[1]:
        return None
    return first[0], last[1]


def _cell_period(value):
    """The breakdown period of a data cell, or None if it can't be placed.

    ("month", "YYYY-MM", day-or-None) for a month or date, and
    ("quarter", "YYYY-Qn", None) for a calendar quarter. A year cell spans
    no single month or quarter, so it is None too.
    """
    cell = _read_cell_date(value)
    if cell is None:
        return None
    (first, last), day = cell
    if first == last:
        return "month", first, day
    year, start, end = first[:4], int(first[5:]), int(last[5:])
    if last[:4] == year and start % 3 == 1 and end == start + 2:
        return "quarter", f"{year}-Q{end // 3}", None
    return None


class FileSearchToolsMixin:
    """
    Mixin providing shared file search and read operations.

    Tools provided:
    - search_file: Search filesystem for files by name/pattern
    - search_directory: Search filesystem for directories by name
    - read_file: Read any file with intelligent type-based analysis
    """

    def _format_file_list(self, file_paths: list) -> list:
        """Format file paths for numbered display to user."""
        file_list = []
        for i, fpath in enumerate(file_paths, 1):
            p = Path(fpath)
            name = p.name
            parent = str(p.parent)
            # On Linux, Path won't split Windows backslash paths properly.
            # Fall back to PureWindowsPath when the name still has backslashes.
            if "\\" in name:
                wp = PureWindowsPath(fpath)
                name = wp.name
                parent = str(wp.parent)
            file_list.append(
                {
                    "number": i,
                    "name": name,
                    "path": str(fpath),
                    "directory": parent,
                }
            )
        return file_list

    def _search_roots(self) -> List[Path]:
        """Where a filesystem search should look — see ``search_scope`` (#3576)."""
        workspace = _workspace_default(self)
        return search_roots(
            self,
            preferred_workspace=Path(workspace) if workspace else None,
        )

    def _resolve_search_directory(self, directory: str, allow_file: bool = False):
        """``(path, None)`` for a directory the model named, or ``(None, error)``.

        A relative directory ("tui/internal", ".") means a folder in the
        user's workspace, not one under whatever directory this process
        happens to have been spawned in, so it is resolved against the search
        roots, most specific first. With *allow_file*, a relative file
        resolves the same way.
        """
        scope = Path(directory).expanduser()
        if scope.is_absolute():
            return scope.resolve(), None
        workspace = self._search_roots()
        matched = next(
            (
                r
                for r in workspace
                if (r / scope).is_dir() or (allow_file and (r / scope).is_file())
            ),
            None,
        )
        if matched is None:
            # Safe to be specific: no absolute path was supplied, so this is
            # not an existence oracle.
            listed = ", ".join(str(r) for r in workspace)
            return None, {
                "status": "error",
                "error": (
                    f"Directory not found: '{directory}' is not under any "
                    f"workspace root ({listed}). Nothing was searched — this is "
                    "not an empty result. Pass an absolute path."
                ),
                "searched_paths": [],
                "workspace_roots": [str(r) for r in workspace],
            }
        return (matched / scope).resolve(), None

    def _read_access_error(self, path: str):
        """Enforce the ``--allowed-paths`` sandbox on read operations.

        Reads must honor the same allowlist boundary as ``write_file`` /
        ``edit_file`` — otherwise the documented security sandbox only
        restricts writes while any file readable by the process leaks
        through the read tools (CWE-862). ``FileIOToolsMixin`` already
        gates its reads this way; this mirrors it.

        The allowlist alone is not the whole gate: ``validate_read`` also
        refuses secrets sitting *inside* an allowed directory, so a scope that
        legitimately covers ``$HOME`` still cannot read ``~/.ssh/id_rsa``.

        Returns an error dict when ``path`` is outside the sandbox or is a
        credential file, or ``None`` when the read is permitted (or no
        validator is attached).
        """
        return read_access_error(self, path)

    def register_file_search_tools(self) -> None:
        """Register shared file search tools."""
        from gaia.agents.base.tools import tool

        @tool(
            atomic=True,
        )
        def search_file(
            file_pattern: str,
            directory: str = None,
            deep_search: bool = False,
            file_types: str = None,
        ) -> Dict[str, Any]:
            """
            Find files by name or pattern.

            Args:
                file_pattern: name, substring, glob ("*.go") or regex to match.
                directory: WHERE to look. Pass it whenever the user names a
                    folder ("under docs"); without it the search covers the
                    whole workspace and can match the wrong file.
                deep_search: also search common folders (Documents, Downloads,
                    Desktop) and entire drives. Slow; only use when the user
                    explicitly asks to search outside the working folder.
                file_types: comma-separated extensions to restrict to, e.g.
                    "go,md". Defaults to common document and source types.
            """
            try:
                # Document file extensions to search
                if file_types:
                    doc_extensions = {
                        f".{ext.strip().lower()}" for ext in file_types.split(",")
                    }
                else:
                    doc_extensions = {
                        ".pdf",
                        ".doc",
                        ".docx",
                        ".txt",
                        ".md",
                        ".csv",
                        ".json",
                        ".xlsx",
                        ".xls",
                        ".pptx",
                        ".epub",
                        ".py",
                        ".js",
                        ".ts",
                        ".java",
                        ".cpp",
                        ".c",
                        ".h",
                        ".go",
                        ".rs",
                        ".rb",
                        ".sh",
                        # Agent work reads logs and configs, not just source and
                        # documents: CI triage needs `ci.log`, a version bump needs
                        # `pyproject.toml`, and neither was reachable by name.
                        ".log",
                        ".toml",
                        ".yaml",
                        ".yml",
                        ".ini",
                        ".cfg",
                        ".xml",
                        ".sql",
                        ".html",
                        ".css",
                        ".tsx",
                        ".jsx",
                    }

                # An extension the caller wrote into the pattern is a named file, not a
                # fuzzy ask, so it outranks the DEFAULT allowlist above: "ci.log" and
                # "*.log" both mean .log, whatever the list holds. Two things do not
                # count as naming one -- a pattern built as a regex, whose tail only
                # looks like an extension ("(ci|build).xyz" is a pattern, not a request
                # for a .xyz file), and an explicit `file_types`, which stays
                # authoritative over the pattern.
                if not file_types:
                    _named_extension = re.search(
                        r"\.([A-Za-z][A-Za-z0-9]{0,9})$", file_pattern.strip()
                    )
                    if _named_extension and not (
                        set(file_pattern.strip()[: _named_extension.start()])
                        & set(r"+[](){}^$|\\")
                    ):
                        doc_extensions.add(f".{_named_extension.group(1).lower()}")

                matching_files = []
                # Folded, so "resume" finds "résumé.txt" and "CAFE" finds "Café".
                pattern_lower = fold_name(file_pattern)
                searched_locations = []

                # Detect pattern type: regex, glob, or plain text.
                # Regex is checked FIRST so patterns like "employ.*book" are treated
                # as regex (contains ".") rather than glob (contains "*").
                _REGEX_META = set(r".+[](){}^$|\\")
                is_regex = bool(_REGEX_META & set(file_pattern))
                _compiled_re = None
                if is_regex:
                    try:
                        # Accents only: casefolding would turn ``\D`` into ``\d``.
                        _compiled_re = re.compile(
                            strip_accents(file_pattern), re.IGNORECASE
                        )
                    except re.error:
                        is_regex = False  # Fall back if invalid regex
                # Glob: simple wildcards only when not already a regex pattern
                is_glob = not is_regex and ("*" in file_pattern or "?" in file_pattern)

                # For multi-word queries, support natural language patterns like
                # "employee handbook OR policy manual" → split on OR and match any alternative.
                # Each alternative is a set of words that must ALL appear in the filename.
                # Stop words ("the", "a", "an") are stripped from each alternative.
                _QUERY_STOP_WORDS = {"the", "a", "an"}
                if not is_glob and not is_regex and re.search(r"\bor\b", pattern_lower):
                    _alternatives = [
                        [w for w in alt.strip().split() if w not in _QUERY_STOP_WORDS]
                        for alt in re.split(r"\bor\b", pattern_lower)
                        if alt.strip()
                    ]
                else:
                    _alternatives = None
                query_words = (
                    pattern_lower.split() if not is_glob and not is_regex else []
                )

                def matches_pattern_and_type(file_path: Path) -> bool:
                    """Check if file matches pattern and is a document type."""
                    # Match against both filename and stem (without extension)
                    name_lower = fold_name(file_path.name)
                    stem_lower = fold_name(file_path.stem)
                    # Normalize separators so "employ.*book" matches "employee_handbook"
                    name_normalized = re.sub(r"[_\-.]", "", name_lower)
                    if is_glob:
                        name_match = fnmatch.fnmatchcase(name_lower, pattern_lower)
                    elif is_regex and _compiled_re:
                        # Regex: try against filename, stem, and normalized form
                        name_match = bool(
                            _compiled_re.search(name_lower)
                            or _compiled_re.search(stem_lower)
                            or _compiled_re.search(name_normalized)
                        )
                    elif _alternatives:
                        # OR alternation: match if ANY alternative's words all appear
                        name_match = any(
                            all(w in name_lower or w in name_normalized for w in alt)
                            for alt in _alternatives
                            if alt
                        )
                    elif len(query_words) > 1:
                        # Multi-word: all words must appear in filename or stem
                        name_match = all(
                            w in name_lower or w in name_normalized for w in query_words
                        )
                    else:
                        # Single word: substring match on filename or stem
                        name_match = (
                            pattern_lower in name_lower
                            or pattern_lower in name_normalized
                        )
                    type_match = file_path.suffix.lower() in doc_extensions
                    return name_match and type_match

                budget = search_scope.SearchBudget()

                def reset_budget():
                    nonlocal budget
                    budget = search_scope.SearchBudget()

                def with_truncation(result: Dict[str, Any]) -> Dict[str, Any]:
                    """Mark a result partial when the walk ran out of budget."""
                    if guard.skipped:
                        result["skipped_folders"] = guard.note()
                    if not budget.truncated:
                        return result
                    logger.info(
                        "search_file stopped (%s budget) after %d entries / %.1f s",
                        budget.reason,
                        budget.entries,
                        budget.elapsed(),
                    )
                    where = "a narrower `directory`" if directory else "`directory`"
                    hint = (
                        f"Search stopped {budget.stopped_after()} — pass {where} to "
                        "search a specific folder."
                    )
                    result["truncated"] = True
                    result["hint"] = hint
                    result["unfinished_paths"] = list(budget.unfinished_paths)
                    if not result.get("files"):
                        result["display_message"] = (
                            f"Search for '{file_pattern}' stopped before "
                            "finishing; nothing matched in the part searched"
                        )
                        result["suggestion"] = (
                            "This is NOT a complete zero: the search ran out of "
                            f"budget before covering searched_paths. {hint}"
                        )
                    return result

                walked = set()
                candidate_files: List[Path] = []
                guard = ProtectedFolders(self)

                def search_location(
                    location: Path,
                    max_depth: int = 999,
                    defer_root_dirs=frozenset(),
                    deferred=None,
                ):
                    """Search a specific location up to max_depth."""
                    if guard.blocks(location) or not location.exists():
                        return
                    if budget.exhausted():
                        budget.unfinished(location)
                        return

                    searched_locations.append(str(location))
                    walked.add(location)
                    logger.debug(f"Searching {location}...")
                    location_candidates = 0

                    def search_recursive(current_path: Path, depth: int):
                        nonlocal location_candidates
                        if depth > max_depth or len(matching_files) >= 20:
                            return

                        # Directories to skip — build artifacts, package caches,
                        # version control internals, and OS noise that contain
                        # thousands of files unlikely to be user documents.
                        _SKIP_DIRS = {
                            "node_modules",
                            ".git",
                            ".venv",
                            "venv",
                            "__pycache__",
                            ".tox",
                            "dist",
                            "build",
                            ".cache",
                            ".npm",
                            ".yarn",
                            "site-packages",
                            ".mypy_cache",
                            ".pytest_cache",
                        }

                        try:
                            for item in current_path.iterdir():
                                if budget.spend(current_path):
                                    return
                                # Skip system/hidden directories
                                if item.name.startswith(
                                    (".", "$", "Windows", "Program Files")
                                ):
                                    continue
                                if (
                                    deferred is not None
                                    and current_path == location
                                    and item.name in defer_root_dirs
                                    and item.is_dir()
                                ):
                                    deferred.append(item)
                                    continue
                                # Skip build/package directories
                                if item.is_dir() and item.name in _SKIP_DIRS:
                                    continue

                                if item.is_file():
                                    if matches_pattern_and_type(item):
                                        matching_files.append(str(item.resolve()))
                                        logger.debug(f"Found: {item.name}")
                                    elif not deep_search and location_candidates < 200:
                                        candidate_files.append(item)
                                        location_candidates += 1
                                elif (
                                    item.is_dir()
                                    and depth < max_depth
                                    and item not in walked
                                    and not is_link(item)
                                    and not guard.blocks(item)
                                ):
                                    search_recursive(item, depth + 1)
                                    if budget.truncated:
                                        return
                        except (PermissionError, OSError) as e:
                            logger.debug(f"Skipping {current_path}: {e}")

                    search_recursive(location, 0)
                    if budget.truncated:
                        budget.unfinished(location)

                home = Path.home()

                # An explicit directory is the whole scope: the user named a
                # place, so searching anywhere else can only return the wrong
                # file. It is sandbox-checked and must exist — a search that
                # silently skipped it would report an honest-looking zero.
                if directory:
                    # Resolve BEFORE the sandbox check, against the workspace.
                    scope, unresolved = self._resolve_search_directory(directory)
                    if unresolved:
                        return unresolved
                    # Sandbox before the existence probe, so an out-of-sandbox
                    # path cannot be used as a directory-existence oracle
                    # (same order as read_file / search_file_content).
                    denied = self._read_access_error(str(scope))
                    if denied:
                        return denied
                    guard = ProtectedFolders(self, named=[scope])
                    if not scope.is_dir():
                        return {
                            "status": "error",
                            "error": (
                                f"Directory not found: '{directory}'. Nothing was "
                                "searched — this is not an empty result."
                            ),
                            "searched_paths": [],
                        }
                    if hasattr(self, "console") and hasattr(
                        self.console, "start_progress"
                    ):
                        self.console.start_progress(
                            f"🔍 Searching {scope} for '{file_pattern}'..."
                        )
                    search_location(scope, max_depth=DEEP_ROOT_DEPTH)
                    roots = [scope]
                else:
                    # Phase 0+1: the agent's allowed paths AND common document
                    # locations (always both, so a Documents file isn't missed
                    # just because a workspace root had some matches).
                    roots = self._search_roots()
                    if hasattr(self, "console") and hasattr(
                        self.console, "start_progress"
                    ):
                        self.console.start_progress(
                            f"🔍 Searching the workspace for '{file_pattern}'..."
                        )
                    logger.debug("Phase 0: searching %s", [str(r) for r in roots])
                    for root in roots:
                        # Only the project gets an exhaustive walk. The rest of
                        # the sandbox is approvals that accumulated over time,
                        # and a zero-result search would traverse all of them.
                        search_location(root, max_depth=root_depth(root, roots))
                    for hidden in search_scope.hidden_granted_roots(self, roots):
                        search_location(
                            hidden, max_depth=search_scope.SHALLOW_ROOT_DEPTH
                        )

                    # Phase 1: Common folders (Documents, Downloads, etc.) — only
                    # when the user explicitly asks to search beyond the working
                    # folder (`deep_search=True`).
                    if deep_search:
                        if hasattr(self, "console") and hasattr(
                            self.console, "start_progress"
                        ):
                            self.console.start_progress(
                                "🔍 Searching common folders (Documents, Downloads, Desktop)..."
                            )

                        logger.debug("Phase 1: Searching common document locations...")

                        common_locations = confine_roots(
                            self,
                            [
                                documents_dir(home),
                                home / "Downloads",
                                home / "Desktop",
                                home / "OneDrive",
                                home / "Google Drive",
                                home / "Dropbox",
                            ],
                        )

                        # By path, not string prefix: a root ~/Doc must not cover ~/Documents.
                        for location in common_locations:
                            if len(matching_files) >= 20:
                                break
                            # Skip anything already covered by a searched root. A
                            # broad root was only walked shallowly, so it covers
                            # nothing.
                            try:
                                resolved = location.resolve()
                                if any(
                                    resolved.is_relative_to(root.resolve())
                                    for root in roots
                                    if not is_broad_root(root)
                                ):
                                    continue
                            except (OSError, ValueError) as e:
                                logger.debug(
                                    "Could not resolve %s, searching it anyway: %s",
                                    location,
                                    e,
                                )
                            search_location(location, max_depth=5)

                # Deduplicate results (CWD and common locations may overlap)
                unique_files = []
                unique_set = set()
                for f in matching_files:
                    resolved = str(Path(f).resolve())
                    if resolved not in unique_set:
                        unique_set.add(resolved)
                        unique_files.append(f)
                matching_files = unique_files

                # Stop progress indicator after quick search
                if hasattr(self, "console") and hasattr(self.console, "stop_progress"):
                    self.console.stop_progress()

                # If found in CWD + common locations, return immediately
                if matching_files:
                    limited_files = matching_files[:10]
                    return with_truncation(
                        {
                            "status": "success",
                            "files": limited_files,
                            "file_list": self._format_file_list(limited_files),
                            # Report only what the UI can actually access (avoid "count > returned files").
                            "count": len(limited_files),
                            "total_locations_searched": len(searched_locations),
                            "search_context": (
                                "directory"
                                if directory
                                else (
                                    "common_locations" if deep_search else "workspace"
                                )
                            ),
                            "display_message": f"✓ Found {len(limited_files)} file(s)",
                        }
                    )

                # Quick search found nothing. A named directory is the WHOLE
                # scope: a drive-wide sweep would answer about somewhere else,
                # which is the same wrong answer in a softer form — and the
                # deep_search docstring tells the model to reach for it after
                # exactly this result.
                if not deep_search or directory:
                    # Name the places that were searched. A bare zero reads as
                    # "there are none", and the model relays it that way.
                    where = ", ".join(str(r) for r in roots) or "nowhere"
                    close_matches: List[str] = []
                    if candidate_files and not any(ch in file_pattern for ch in "*?[]"):
                        import difflib

                        by_name: Dict[str, List[str]] = {}
                        for cand in candidate_files:
                            key = cand.name.lower()
                            by_name.setdefault(key, []).append(str(cand.resolve()))
                        matched_names = difflib.get_close_matches(
                            file_pattern.strip().lower(),
                            list(by_name.keys()),
                            n=5,
                            cutoff=0.5,
                        )
                        for m in matched_names:
                            for p in by_name[m]:
                                if p not in close_matches:
                                    close_matches.append(p)
                                    if len(close_matches) >= 5:
                                        break
                            if len(close_matches) >= 5:
                                break
                    display_msg = f"No files matching '{file_pattern}' under {where}"
                    if close_matches:
                        names = ", ".join(Path(p).name for p in close_matches)
                        display_msg += f" (close matches: {names})"
                    miss_result: Dict[str, Any] = {
                        "status": "success",
                        "files": [],
                        "count": 0,
                        "total_locations_searched": len(searched_locations),
                        "searched_paths": [str(p) for p in searched_locations],
                        "search_context": ("directory" if directory else "workspace"),
                        "display_message": display_msg,
                        "deep_search_available": not directory,
                        "suggestion": (
                            "Zero here means zero UNDER THE PATHS LISTED IN "
                            "searched_paths, not zero on the machine. Say where "
                            "you looked, report that the file is missing"
                            + (
                                " and mention the close matches"
                                if close_matches
                                else ""
                            )
                            + ", and only search elsewhere (e.g. deep_search=True) "
                            "if the user asks. If the user named a folder, pass "
                            "it as `directory`."
                        ),
                    }
                    if close_matches:
                        miss_result["close_matches"] = close_matches
                    return with_truncation(miss_result)

                # Phase 2: Deep drive search (only when explicitly requested).
                # Paths only, like phase 1; reading a hit is still checked.
                reset_budget()
                walked.clear()
                if hasattr(self, "console") and hasattr(self.console, "start_progress"):
                    self.console.start_progress(
                        "🔍 Deep search across all drives (this may take a minute)..."
                    )

                logger.debug("Phase 2: Deep search across drive(s)...")

                # Search the user's home first. A root-first walk can spend its
                # entire budget in /System, /Library, or /usr before reaching
                # the files the user actually means by "my computer".
                for home_root in confine_roots(self, [home]):
                    logger.debug("Searching home first: %s", home_root)
                    search_location(home_root, max_depth=999)
                    if len(matching_files) >= 10:
                        break

                if platform.system() == "Windows":
                    import string

                    drives = [
                        Path(f"{letter}:/")
                        for letter in string.ascii_uppercase
                        if Path(f"{letter}:/").exists()
                    ]
                else:
                    drives = [Path("/")]
                if len(matching_files) < 10:
                    for drive in confine_roots(self, drives):
                        drive = Path(drive)
                        # GAIA_ALLOWED_PATHS can confine "/" and home to the
                        # same folder; walking it twice would list each hit twice.
                        if any(drive.is_relative_to(done) for done in walked):
                            continue
                        logger.debug("Searching %s...", drive)
                        # A sandbox may confine ``/`` to a user-selected child
                        # directory. Only the actual filesystem root has OS
                        # trees to defer; a selected folder named Library is data.
                        deferred: List[Path] = []
                        search_location(
                            drive,
                            max_depth=999,
                            defer_root_dirs=(
                                _DEEP_SYSTEM_DIRS
                                if drive == Path(drive.anchor)
                                else frozenset()
                            ),
                            deferred=deferred,
                        )
                        # Walked last, not skipped: one the budget never reaches
                        # is reported in unfinished_paths, not counted as searched.
                        for os_tree in deferred:
                            if len(matching_files) >= 10:
                                break
                            search_location(os_tree, max_depth=999)
                        if len(matching_files) >= 10:
                            break

                # Stop progress indicator
                if hasattr(self, "console") and hasattr(self.console, "stop_progress"):
                    self.console.stop_progress()

                # Return final results
                if matching_files:
                    limited_files = matching_files[:10]
                    return with_truncation(
                        {
                            "status": "success",
                            "files": limited_files,
                            "file_list": self._format_file_list(limited_files),
                            # Report only what the UI can actually access (avoid "count > returned files").
                            "count": len(limited_files),
                            "total_locations_searched": len(searched_locations),
                            "display_message": f"✓ Found {len(limited_files)} file(s) after deep search",
                            "user_instruction": "If multiple files found, display numbered list and ask user to select one.",
                        }
                    )
                else:
                    searched_str = f"{len(searched_locations)} locations"
                    return with_truncation(
                        {
                            "status": "success",
                            "files": [],
                            "count": 0,
                            "total_locations_searched": len(searched_locations),
                            "searched_paths": [str(p) for p in searched_locations],
                            "search_summary": searched_str,
                            "display_message": f"❌ No files found matching '{file_pattern}'",
                            "searched": f"Searched {searched_str}",
                            "suggestion": "Try a different search term, check spelling, or provide the full file path if you know it.",
                        }
                    )

            except Exception as e:
                logger.error(f"Error searching for files: {e}")
                import traceback

                logger.error(traceback.format_exc())
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "search_file",
                }

        @tool(
            atomic=True,
        )
        def search_directory(
            directory_name: str, search_root: str = None, max_depth: int = 4
        ) -> Dict[str, Any]:
            """
            Search for directories by name.

            Returns list of matching directory paths.
            """
            try:
                if search_root is None:
                    roots = self._search_roots()
                else:
                    roots = [
                        _resolve_target(search_root, None, _workspace_default(self))
                    ]
                    # Before the existence probe, as in read_file.
                    denied = self._read_access_error(str(roots[0]))
                    if denied:
                        denied["has_errors"] = True
                        return denied

                if search_root is not None and not roots[0].exists():
                    return {
                        "status": "error",
                        "error": f"Search root does not exist: {search_root}",
                        "has_errors": True,
                    }

                logger.debug(
                    "Searching for directory '%s' under %s", directory_name, roots
                )

                matching_dirs = []
                guard = ProtectedFolders(
                    self, named=[] if search_root is None else roots
                )

                def search_recursive(current_path: Path, depth: int):
                    """Recursively search for matching directories."""
                    if depth > max_depth:
                        return

                    try:
                        for item in current_path.iterdir():
                            # A link may point out of the approved folder.
                            if item.is_symlink() or not item.is_dir():
                                continue
                            if directory_name.lower() in item.name.lower():
                                matching_dirs.append(str(item))
                                logger.debug(f"Found matching directory: {item}")
                            if depth < max_depth and not guard.blocks(item):
                                search_recursive(item, depth + 1)
                    except (PermissionError, OSError) as e:
                        # Skip directories we can't access
                        logger.debug(f"Skipping {current_path}: {e}")

                for root in roots:
                    if not guard.blocks(root) and root.exists():
                        search_recursive(root, 0)

                if matching_dirs:
                    result = {
                        "status": "success",
                        "directories": matching_dirs[:10],  # Limit to 10 results
                        "count": len(matching_dirs),
                        "message": f"Found {len(matching_dirs)} matching directories",
                    }
                else:
                    result = {
                        "status": "success",
                        "directories": [],
                        "count": 0,
                        "message": f"No directories matching '{directory_name}' found",
                    }
                if guard.skipped:
                    result["skipped_folders"] = guard.note()
                return result

            except Exception as e:
                logger.error(f"Error searching for directory: {e}")
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "search_directory",
                }

        # FileIOToolsMixin is canonical whenever this profile also has file I/O.
        # Keep FileSearchToolsMixin's version for doc-only profiles, but reuse
        # the already-registered implementation when composition order puts the
        # canonical mixin first.
        @_tool_or_reuse(
            "read_file", "gaia.agents.tools.file_io_tools", atomic=True, override=True
        )
        def read_file(
            file_path: str, offset: int = 0, limit: Optional[int] = None
        ) -> Dict[str, Any]:
            """Read any file and intelligently analyze based on file type.

            Automatically detects file type and provides appropriate analysis:
            - Python files (.py): Syntax validation + symbol extraction (functions/classes)
            - Word (.docx), PDF, Excel (.xlsx), PowerPoint (.pptx): extracted
              text, in parts when long; continue at next_offset until it is null
            - Other text files: Raw content

            Args:
                file_path: Path to the file to read
                offset: Zero-based character offset for a bounded text page.
                limit: Page size in characters, not lines (1..8000 for text files); omitted preserves full analysis.

            Returns:
                Dictionary with file content and type-specific metadata
            """
            file_path = str(_resolve_target(file_path, None, _workspace_default(self)))
            try:
                # Enforce the --allowed-paths sandbox on reads. Checked before
                # the existence probe so paths outside the sandbox can't be used
                # as a file-existence oracle.
                denied = self._read_access_error(file_path)
                if denied:
                    return denied

                if not os.path.exists(file_path):
                    return missing_file_error(file_path)

                # os.path.exists() is true for a directory too, so without this
                # check open() below raises IsADirectoryError into the generic
                # except Exception handler as a raw errno string.
                if os.path.isdir(file_path):
                    return {
                        "status": "error",
                        "error": (
                            f"'{file_path}' is a directory, not a file. Use "
                            "search_directory to list its contents, then call "
                            "read_file on a file inside it."
                        ),
                    }

                unreadable = index_only_error(file_path, self)
                if unreadable:
                    return unreadable
                if document_type(file_path) is not None:
                    return with_small_limit_warning(
                        read_document(self, file_path, offset, limit),
                        limit,
                        line_ranges=False,
                    )

                reads = file_read_record(self)
                seen = stamp_of(file_path)

                if offset or limit is not None:
                    from gaia.agents.base.artifacts import read_text_page

                    page = read_text_page(
                        file_path,
                        offset,
                        8000 if limit is None else limit,
                        encoding=text_encoding(file_path),
                    )
                    reads.note(file_path, seen)
                    return with_small_limit_warning(
                        {
                            "status": "success",
                            "file_path": file_path,
                            **text_page_notes(
                                page, os.path.getsize(file_path), line_ranges=False
                            ),
                        },
                        limit,
                        line_ranges=False,
                    )

                # Guard against reading very large files into memory
                file_size = os.path.getsize(file_path)
                if file_size > 10_000_000:  # 10 MB
                    return {
                        "status": "error",
                        "error": (
                            f"File too large ({file_size:,} bytes). "
                            "Use search_file_content for large files."
                        ),
                    }

                # Read file content
                try:
                    content, encoding = read_text(file_path)
                except UnicodeDecodeError:
                    # Binary file
                    with open(file_path, "rb") as f:
                        content_bytes = f.read()
                    # Recorded too: this is all a read can show of it.
                    reads.note(file_path, seen)
                    return {
                        "status": "success",
                        "file_path": file_path,
                        "file_type": "binary",
                        "content": f"[Binary file, {len(content_bytes)} bytes]",
                        "is_binary": True,
                        "size_bytes": len(content_bytes),
                    }

                reads.note(file_path, seen)

                # Detect file type by extension
                ext = os.path.splitext(file_path)[1].lower()

                # Base result with common fields
                result = {
                    "status": "success",
                    "file_path": file_path,
                    "content": content,
                    "line_count": len(content.splitlines()),
                    "size_bytes": os.path.getsize(file_path),
                }
                if encoding != "utf-8":
                    result["encoding"] = encoding

                # Python file - add symbol extraction
                if ext == ".py":
                    result["file_type"] = "python"

                    try:
                        tree = ast.parse(content)
                        result["is_valid"] = True
                        result["errors"] = []

                        # Extract symbols
                        symbols = []
                        for node in ast.walk(tree):
                            if isinstance(
                                node, (ast.FunctionDef, ast.AsyncFunctionDef)
                            ):
                                symbols.append(
                                    {
                                        "name": node.name,
                                        "type": "function",
                                        "line": node.lineno,
                                    }
                                )
                            elif isinstance(node, ast.ClassDef):
                                symbols.append(
                                    {
                                        "name": node.name,
                                        "type": "class",
                                        "line": node.lineno,
                                    }
                                )
                        result["symbols"] = symbols
                    except SyntaxError as e:
                        result["is_valid"] = False
                        result["errors"] = [str(e)]

                # No extracted headers/code blocks/links: they repeat the content
                # and push a long document past the result truncation cap.
                elif ext in (".md", ".mdx"):
                    result["file_type"] = "markdown"

                # Other text files
                else:
                    result["file_type"] = ext[1:] if ext else "text"

                return result

            except Exception as e:
                return {"status": "error", "error": str(e)}

        @tool(
            atomic=True,
        )
        def search_file_content(
            pattern: str,
            directory: str = ".",
            file_pattern: str = None,
            case_sensitive: bool = False,
            context_lines: int = 0,
        ) -> Dict[str, Any]:
            """
            Search for text patterns within files (grep-like functionality).

            Searches actual file contents on disk, not RAG indexed documents.
            A relative directory (including the default ".") is a folder in
            the workspace; a file path searches that one file. file_pattern
            filters file names, e.g. "*.py". Credentials and keys (.env,
            id_rsa, *.pem...) are never searched.
            """
            try:
                # Relative to the workspace, not this process's cwd.
                directory, unresolved = self._resolve_search_directory(
                    directory or ".", allow_file=True
                )
                if unresolved:
                    return unresolved
                # Enforce the --allowed-paths sandbox before the existence probe
                # so out-of-sandbox paths can't be used as a directory-existence
                # oracle (mirrors read_file / get_file_info). Grepping file
                # contents outside the sandbox leaks the same data as read_file.
                denied = self._read_access_error(str(directory))
                if denied:
                    return denied

                if not directory.exists():
                    return {
                        "status": "error",
                        "error": f"Directory not found: {directory}",
                    }

                # Text file extensions to search
                text_extensions = {
                    ".txt",
                    ".md",
                    ".py",
                    ".js",
                    ".java",
                    ".c",
                    ".cpp",
                    ".h",
                    ".json",
                    ".xml",
                    ".yaml",
                    ".yml",
                    ".csv",
                    ".log",
                    ".ini",
                    ".conf",
                    ".sh",
                    ".bat",
                    ".html",
                    ".css",
                    ".sql",
                }

                # "**/*.py" names files, not paths: match the part after "**/"
                # against the name, and anything still holding a "/" against
                # the path relative to the searched directory.
                name_pattern = None
                if file_pattern:
                    name_pattern = file_pattern.replace("\\", "/")
                    while name_pattern.startswith("**/"):
                        name_pattern = name_pattern[3:]

                # Paths, not a count: the regex-miss retry walks the tree again.
                protected = set()

                def named(file_path: Path) -> bool:
                    """Picked by file_pattern, or not a known binary type."""
                    if name_pattern:
                        if "/" in name_pattern:
                            rel = file_path.relative_to(directory).as_posix()
                            return fnmatch.fnmatch(rel, name_pattern)
                        return fnmatch.fnmatch(file_path.name, name_pattern)
                    return file_path.suffix.lower() not in _BINARY_SUFFIXES

                def wanted(file_path: Path, by_pattern: bool) -> bool:
                    # The read gate runs before the binary sniff opens the file.
                    if not readable_entry(self, file_path):
                        protected.add(file_path)
                        return False
                    if by_pattern or file_path.suffix.lower() in text_extensions:
                        return True
                    # Unlisted types (.ts, .go, .R, .toml, no extension...):
                    # text unless the first block holds a NUL byte.
                    return _looks_like_text(file_path)

                def candidates():
                    """Files to search, lazily, so a search that fills up early
                    never walks (or sniffs) the rest of the tree."""
                    if directory.is_file():
                        if directory.suffix.lower() not in _BINARY_SUFFIXES and wanted(
                            directory, by_pattern=False
                        ):
                            yield directory
                        return
                    for file_path in search_scope.walk_files(
                        directory, budget, skip_dirs=_CONTENT_SEARCH_SKIP_DIRS
                    ):
                        if named(file_path) and wanted(
                            file_path, by_pattern=bool(name_pattern)
                        ):
                            yield file_path

                matches = []
                files_searched = 0
                ctx = max(0, int(context_lines))

                # Support regex (like real grep) — fall back to plain substring if invalid
                _flags = 0 if case_sensitive else re.IGNORECASE
                try:
                    _regex = re.compile(pattern, _flags)
                    _use_regex = True
                except re.error:
                    _use_regex = False
                    _search_plain = pattern if case_sensitive else pattern.lower()

                def _match_span(line: str):
                    """``(start, end)`` of the first match in *line*, or ``None``."""
                    if _use_regex:
                        found = _regex.search(line)
                        return found.span() if found else None
                    at = (line if case_sensitive else line.lower()).find(_search_plain)
                    return None if at == -1 else (at, at + len(_search_plain))

                def search_file(file_path: Path):
                    """Search within a single file that candidates() let through."""
                    try:
                        with open(
                            file_path,
                            "r",
                            encoding=text_encoding(file_path),
                            errors="ignore",
                        ) as f:
                            lines = f.readlines() if ctx > 0 else f
                            for line_num, line in enumerate(lines, 1):
                                span = _match_span(line)
                                if span is None:
                                    continue
                                match = {
                                    "file": str(file_path),
                                    "line": line_num,
                                    "content": match_excerpt(line, *span),
                                }
                                if ctx > 0:
                                    start = max(0, line_num - 1 - ctx)
                                    end = min(len(lines), line_num + ctx)
                                    match["context"] = [
                                        (
                                            match_excerpt(lines[i], *span)
                                            if i == line_num - 1
                                            and len(lines[i].rstrip()) > 200
                                            else lines[i].rstrip()[:200]
                                        )
                                        for i in range(start, end)
                                    ]
                                matches.append(match)
                                if len(matches) >= 100:
                                    return False
                        return True
                    except (OSError, UnicodeError) as exc:
                        logger.warning("Could not search %s: %s", file_path, exc)
                        return True

                # Search files; both passes share one allowance.
                budget = search_scope.SearchBudget()
                for file_path in candidates():
                    files_searched += 1
                    if not search_file(file_path):
                        break  # Hit match limit

                # Dual-mode fallback: if regex compiled but returned 0 results,
                # retry as plain text. Handles patterns like "$14.2M" where "$"
                # is a regex end-of-line anchor but the user meant a literal.
                if _use_regex and not matches:
                    _use_regex = False
                    _search_plain = pattern if case_sensitive else pattern.lower()
                    for _fp2 in candidates():
                        if not search_file(_fp2):
                            break

                if matches:
                    result = {
                        "status": "success",
                        "pattern": pattern,
                        "matches": matches[:50],  # Return first 50
                        "total_matches": len(matches),
                        "files_searched": files_searched,
                        "directory": str(directory),
                        "message": f"Found {len(matches)} matches in {files_searched} files",
                    }
                else:
                    if not files_searched and directory.is_file():
                        message = (
                            f"Nothing was searched: {directory} is not a text "
                            "file this tool can search."
                        )
                    elif not files_searched and not budget.truncated:
                        which = (
                            f"matching '{file_pattern}'" if file_pattern else "of text"
                        )
                        message = (
                            f"Nothing was searched: {directory} holds no files "
                            f"{which}. This is not an empty result; check the "
                            "directory and file_pattern."
                        )
                    else:
                        message = (
                            f"No matches found for '{pattern}' in {files_searched} "
                            f"files under {directory}"
                        )
                    result = {
                        "status": "success",
                        "pattern": pattern,
                        "matches": [],
                        "total_matches": 0,
                        "files_searched": files_searched,
                        "directory": str(directory),
                        "message": message,
                    }
                if protected:
                    result["files_skipped_protected"] = len(protected)
                    result["message"] += (
                        f". {len(protected)} file(s) were not searched because "
                        "they hold credentials or keys, or lead outside the "
                        "allowed folders"
                    )
                if budget.truncated:
                    result["truncated"] = True
                    result["unfinished_paths"] = list(budget.unfinished_paths)
                    result["message"] += (
                        f". {budget.note()} Pass a narrower `directory` to "
                        "search it fully."
                    )
                return result

            except Exception as e:
                logger.error(f"Error searching file content: {e}")
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "search_file_content",
                }

        def _workspace_target(args: Dict[str, Any]) -> Path:
            return _resolve_target(args["file_path"], None, _workspace_default(self))

        @_tool_or_reuse(
            "write_file",
            "gaia.agents.tools.file_io_tools",
            atomic=True,
            preflight=read_first_preflight(self, _workspace_target, "overwriting"),
        )
        def write_file(
            file_path: str, content: str, create_dirs: bool = True
        ) -> Dict[str, Any]:
            """
            Write content to a file with full security guardrails.

            Overwriting an existing file requires reading it with read_file first.

            Security checks performed:
            1. Path allowlist validation (PathValidator)
            2. Blocked directory enforcement (system dirs, .ssh, etc.)
            3. Sensitive file protection (.env, credentials, keys)
            4. Content size limit (10 MB max)
            5. Overwrite confirmation for existing files
            6. Backup creation before overwrite
            7. Audit logging of all write operations
            """
            file_path = str(_resolve_target(file_path, None, _workspace_default(self)))
            try:
                resolved_path = Path(file_path).resolve()
                content_size = len(content.encode("utf-8"))

                # Get the PathValidator from the agent (if available)
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    path_validator = getattr(self, "_path_validator", None)

                backup_path = None

                if path_validator is not None:
                    # Full write validation: allowlist + blocklist + size + overwrite
                    is_allowed, reason = path_validator.validate_write(
                        str(resolved_path), content_size=content_size
                    )
                    if not is_allowed:
                        path_validator.audit_write(
                            "write", str(resolved_path), content_size, "denied", reason
                        )
                        logger.warning(f"Write denied: {reason}")
                        return {
                            **NOT_EXECUTED,
                            "status": "error",
                            "error": reason,
                            "operation": "write_file",
                        }
                else:
                    logger.warning(
                        "No PathValidator available — write_file proceeding without "
                        "security checks for: %s",
                        resolved_path,
                    )

                reads = file_read_record(self)
                refusal = reads.refusal(
                    resolved_path, "overwriting"
                ) or masked_secret_refusal(resolved_path, {"content": content})
                if refusal is not None:
                    if path_validator is not None:
                        path_validator.audit_write(
                            "write",
                            str(resolved_path),
                            content_size,
                            "denied",
                            refusal.get("error_type", "read_required"),
                        )
                    return {**refusal, "operation": "write_file"}

                before_change(resolved_path, "write_file")
                # Create backup of existing file before overwriting
                if path_validator is not None and resolved_path.exists():
                    backup_path = path_validator.create_backup(str(resolved_path))

                # Create parent directories if needed
                if create_dirs and resolved_path.parent:
                    resolved_path.parent.mkdir(parents=True, exist_ok=True)

                # Write the file
                with open(resolved_path, "w", encoding="utf-8", newline="") as f:
                    f.write(content)
                reads.note(resolved_path)

                # Audit the successful write
                if path_validator is not None:
                    detail = ""
                    if backup_path:
                        detail = f"backup={backup_path}"
                    path_validator.audit_write(
                        "write", str(resolved_path), content_size, "success", detail
                    )

                logger.info(f"File written: {resolved_path} ({content_size} bytes)")

                result = {
                    "status": "success",
                    "file_path": str(resolved_path),
                    "bytes_written": content_size,
                    "line_count": len(content.splitlines()),
                }
                if backup_path:
                    result["backup_path"] = backup_path
                return result

            except BackupError as e:
                # Nothing was written, so this must not enter the agent's
                # memory as a durable 'writing here fails' lesson.
                path_validator = getattr(self, "path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("write", file_path, 0, "denied", str(e))
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": str(e),
                    "operation": "write_file",
                }
            except PermissionError:
                logger.error(f"Permission denied writing to: {file_path}")
                return {
                    "status": "error",
                    "error": f"Permission denied: cannot write to '{file_path}'. "
                    "This folder may be protected by the operating system. "
                    "Try writing to a different location such as the Downloads folder.",
                    "operation": "write_file",
                }
            except FileNotFoundError:
                logger.error(f"Path not found for writing: {file_path}")
                return {
                    "status": "error",
                    "error": f"Path not found: '{file_path}'. "
                    "The parent directory does not exist and could not be created.",
                    "operation": "write_file",
                }
            except OSError as e:
                logger.error(f"OS error writing file: {e}")
                hint = ""
                if "read-only" in str(e).lower():
                    hint = " The file or folder may be read-only."
                elif "No space" in str(e) or "ENOSPC" in str(e):
                    hint = " The disk may be full."
                return {
                    "status": "error",
                    "error": f"Cannot write to '{file_path}': {e}.{hint}",
                    "operation": "write_file",
                }
            except Exception as e:
                logger.error(f"Error writing file: {e}")
                # Audit the failed write
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    path_validator = getattr(self, "_path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("write", file_path, 0, "error", str(e))
                return {
                    "status": "error",
                    "error": str(e),
                    "operation": "write_file",
                }

        # --- Helper functions for new file browsing/analysis tools ---

        def _read_tabular_file(file_path: str, sheet: Optional[str] = None) -> tuple:
            """
            Read a tabular data file (CSV, TSV, or Excel) into a list of dicts.

            Args:
                file_path: The file to read.
                sheet: For a workbook, the sheet to read (default: the active one).

            Returns:
                Tuple of (rows: List[Dict], columns: List[str], error: str or None,
                sheets: workbook sheet names and the one read, or for CSV/TSV
                an optional header_note when the first row may be data).
            """
            ext = Path(file_path).suffix.lower()
            rows: List[Dict[str, Any]] = []
            columns: List[str] = []
            error = None
            sheets = None

            if ext in (".xlsx", ".xls"):
                try:
                    import openpyxl

                    wb = openpyxl.load_workbook(
                        file_path, read_only=True, data_only=True
                    )
                    names = list(wb.sheetnames)
                    if sheet is None:
                        ws = wb.active
                    else:
                        wanted = sheet.strip().lower()
                        match = next(
                            (n for n in names if n.strip().lower() == wanted), None
                        )
                        if match is None:
                            wb.close()
                            return (
                                [],
                                [],
                                f"No sheet named {sheet!r}. Sheets: {', '.join(names)}",
                                {"sheets": names},
                            )
                        ws = wb[match]
                    sheets = {"sheet": ws.title, "sheets": names}
                    ws_rows = list(ws.iter_rows(values_only=True))
                    wb.close()
                    if not ws_rows:
                        return [], [], None, sheets
                    header = _header_row_index(ws_rows)
                    columns = [
                        str(c) if c is not None else f"Column_{i}"
                        for i, c in enumerate(ws_rows[header])
                    ]
                    for row_vals in ws_rows[header + 1 :]:
                        if all(v is None or not str(v).strip() for v in row_vals):
                            continue
                        row_dict = {}
                        for i, val in enumerate(row_vals):
                            col_name = columns[i] if i < len(columns) else f"Column_{i}"
                            row_dict[col_name] = val
                        rows.append(row_dict)
                except ImportError:
                    error = (
                        "Excel support requires openpyxl. "
                        f"{missing_package_hint('openpyxl')} "
                        "Alternatively, save the file as CSV and try again."
                    )
                except Exception as e:
                    error = f"Error reading Excel file: {e}"
            else:
                # CSV or TSV
                delimiter = "\t" if ext == ".tsv" else ","
                try:
                    with open(file_path, "rb") as f:
                        content = decode_text(f.read())[0]
                except UnicodeDecodeError as exc:
                    error = (
                        f"Could not decode {file_path} as text "
                        f"(tried {TRIED_ENCODINGS}): {exc.reason}. "
                        "Re-save it as UTF-8 CSV and try again."
                    )
                    return [], [], error, None

                try:
                    # Use csv.Sniffer to detect delimiter if possible
                    try:
                        sample = content[:4096]
                        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
                        delimiter = dialect.delimiter
                    except csv.Error:
                        pass  # Use default delimiter

                    rows, columns, header_note = _read_delimited_rows(
                        content, delimiter
                    )
                    sheets = {"header_note": header_note} if header_note else None
                except Exception as e:
                    error = f"Error parsing CSV/TSV file: {e}"

            return rows, columns, error, sheets

        def _infer_column_type(values: list) -> str:
            """Infer the data type of a column from its values."""
            numeric_count = 0
            date_count = 0
            total = 0

            for val in values:
                if val is None or (isinstance(val, str) and val.strip() == ""):
                    continue
                total += 1
                # Check numeric
                try:
                    cleaned = (
                        str(val)
                        .replace(",", "")
                        .replace("$", "")
                        .replace("£", "")
                        .replace("€", "")
                        .strip()
                    )
                    if cleaned.startswith("(") and cleaned.endswith(")"):
                        cleaned = cleaned[1:-1]  # Handle accounting negatives
                    float(cleaned)
                    numeric_count += 1
                    continue
                except (ValueError, TypeError):
                    pass
                # Check date-like
                val_str = str(val).strip()
                if any(sep in val_str for sep in ["/", "-"]) and len(val_str) >= 6:
                    date_count += 1

            if total == 0:
                return "empty"
            if numeric_count / total > 0.7:
                return "numeric"
            if date_count / total > 0.7:
                return "date"
            return "text"

        def _read_number(val) -> Optional[float]:
            """A cell as a float, or None when it holds no number ("N/A", "NaN", "").

            Handles currency symbols and accounting format.
            """
            if val is None:
                return None
            cleaned = (
                str(val)
                .replace(",", "")
                .replace("$", "")
                .replace("£", "")
                .replace("€", "")
                .strip()
            )
            negative = False
            if cleaned.startswith("(") and cleaned.endswith(")"):
                cleaned = cleaned[1:-1]
                negative = True
            if cleaned.startswith("-"):
                cleaned = cleaned[1:]
                negative = True
            try:
                result = float(cleaned)
            except (ValueError, TypeError):
                return None
            if not math.isfinite(result):
                return None
            return -result if negative else result

        def _parse_numeric(val) -> float:
            """A cell's amount for a running total; one without a number adds nothing."""
            return _read_number(val) or 0.0

        # --- New tool definitions ---

        @_tool_or_reuse(
            "edit_file",
            "gaia.agents.tools.file_io_tools",
            atomic=True,
            preflight=read_first_preflight(self, _workspace_target),
        )
        def edit_file(
            file_path: str, old_content: str, new_content: str
        ) -> Dict[str, Any]:
            """
            Edit a file by replacing old content with new content.

            Similar to Claude Code's Edit tool — performs a partial string replacement
            rather than overwriting the entire file. Includes all security guardrails.
            The file must have been read with read_file first.

            old_content must match exactly one location. Zero or several matches
            are errors that carry the file's current content, so a retry does not
            need a separate read. new_content replaces old_content only; to
            rewrite the whole file, use write_file. Repeating an edit already
            applied this turn is refused.

            Security checks performed:
            1. Path allowlist validation (PathValidator)
            2. Blocked directory enforcement
            3. Sensitive file protection
            4. Backup creation before edit
            5. Audit logging
            """
            file_path = str(_resolve_target(file_path, None, _workspace_default(self)))
            try:
                import difflib

                resolved_path = Path(file_path).resolve()

                # Get the PathValidator
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    path_validator = getattr(self, "_path_validator", None)

                if path_validator is not None:
                    # Validate write access (skip overwrite prompt since we're editing).
                    # Pass the *actual* size of the replacement string so
                    # MAX_WRITE_SIZE_BYTES is enforced — passing 0 here would
                    # silently bypass the size guardrail.
                    is_allowed, reason = path_validator.validate_write(
                        str(resolved_path),
                        content_size=len(new_content.encode("utf-8")),
                        prompt_user=False,
                    )
                    if (
                        not is_allowed
                        and "not in allowed paths" in reason
                        and path_validator.is_path_allowed(
                            str(resolved_path), prompt_user=True
                        )
                    ):
                        # Approval grants scope only; blocklist and size still apply.
                        is_allowed, reason = path_validator.validate_write(
                            str(resolved_path),
                            content_size=len(new_content.encode("utf-8")),
                            prompt_user=False,
                        )
                    if not is_allowed:
                        path_validator.audit_write(
                            "edit", str(resolved_path), 0, "denied", reason
                        )
                        return {
                            **NOT_EXECUTED,
                            "status": "error",
                            "error": reason,
                            "operation": "edit_file",
                        }

                # File must exist for editing
                if not resolved_path.exists():
                    return {
                        **missing_file_error(resolved_path),
                        "operation": "edit_file",
                    }

                reads = file_read_record(self)
                refusal = (
                    reads.refusal(resolved_path)
                    or reads.repeat_refusal(
                        resolved_path, old_content, new_content, turn_of(self)
                    )
                    or masked_secret_refusal(
                        resolved_path,
                        {"old_content": old_content, "new_content": new_content},
                    )
                )
                if refusal is not None:
                    return {**refusal, "operation": "edit_file"}

                # Read current content
                current_content = read_exact(resolved_path)

                updated_content, edit_error = apply_unique_replacement(
                    str(resolved_path), current_content, old_content, new_content
                )
                if edit_error is not None:
                    if path_validator is not None:
                        path_validator.audit_write(
                            "edit", str(resolved_path), 0, "denied", edit_error["error"]
                        )
                    return {**edit_error, "operation": "edit_file"}

                # Validate Python syntax before editing. Existing syntax errors
                # are allowed so an edit can repair a broken file incrementally.
                if resolved_path.suffix.lower() == ".py":
                    was_broken = _python_syntax_error(
                        current_content, str(resolved_path)
                    )
                    if was_broken is not None:
                        logger.debug(
                            "Allowing edit to already-invalid Python file %s: %s",
                            resolved_path,
                            was_broken,
                        )
                    else:
                        would_break = _python_syntax_error(
                            updated_content, str(resolved_path)
                        )
                        if would_break is not None:
                            return {
                                "status": "error",
                                "error": (
                                    f"Edit refused: it would leave {resolved_path} "
                                    f"with invalid Python syntax ({would_break}). "
                                    f"The file is unchanged — fix the replacement "
                                    f"text and retry."
                                ),
                                "syntax_errors": [would_break],
                                "file_path": str(resolved_path),
                                "operation": "edit_file",
                            }

                # Create backup before editing
                backup_path = None
                if path_validator is not None:
                    backup_path = path_validator.create_backup(str(resolved_path))

                # Generate diff for logging/display
                diff = "\n".join(
                    difflib.unified_diff(
                        current_content.splitlines(keepends=True),
                        updated_content.splitlines(keepends=True),
                        fromfile=str(resolved_path),
                        tofile=str(resolved_path),
                    )
                )

                before_change(resolved_path, "edit_file")
                # Write updated content
                write_exact(resolved_path, updated_content)
                reads.note(resolved_path)
                reads.note_edit(resolved_path, old_content, new_content, turn_of(self))

                # Audit the edit
                edit_size = len(updated_content.encode("utf-8"))
                if path_validator is not None:
                    detail = f"replaced {len(old_content)} chars with {len(new_content)} chars"
                    if backup_path:
                        detail += f", backup={backup_path}"
                    path_validator.audit_write(
                        "edit", str(resolved_path), edit_size, "success", detail
                    )

                logger.info(
                    f"File edited: {resolved_path} "
                    f"(replaced {len(old_content)} -> {len(new_content)} chars)"
                )

                result = {
                    "status": "success",
                    "operation": "edit_file",
                    "file_path": str(resolved_path),
                    "old_size": len(current_content),
                    "new_size": len(updated_content),
                    **after_excerpt(current_content, updated_content),
                    "diff": diff,
                }
                if backup_path:
                    result["backup_path"] = backup_path
                return result

            except BackupError as e:
                # Nothing was written, so this must not enter the agent's
                # memory as a durable 'writing here fails' lesson.
                path_validator = getattr(self, "path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("edit", file_path, 0, "denied", str(e))
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": str(e),
                    "operation": "edit_file",
                }
            except Exception as e:
                logger.error(f"Error editing file: {e}")
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    path_validator = getattr(self, "_path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("edit", file_path, 0, "error", str(e))
                return {
                    "status": "error",
                    "error": str(e),
                    "operation": "edit_file",
                }

        # Shares its name with FileSystemToolsMixin.browse_directory. Keep the
        # historical FileSearch schema here; changing the owner changes the
        # model-facing arguments and needs a separate eval-backed change.
        @tool(atomic=True, override=True)
        def browse_directory(
            directory_path: str = None, show_hidden: bool = False, sort_by: str = "name"
        ) -> Dict[str, Any]:
            """
            List files and folders in a directory for filesystem navigation.

            Provides detailed entry information including name, type, size, and
            modification date. Sorts folders first, then by the requested key.

            Args:
                directory_path: Directory path to browse (default: user's home directory)
                show_hidden: Whether to show hidden files/folders
                sort_by: Sort by 'name', 'size', 'modified', or 'type'

            Returns:
                Dictionary with entries list, path info, and counts
            """
            try:
                if directory_path is None:
                    directory_path = str(Path.home())

                dir_path = _resolve_target(
                    directory_path, None, _workspace_default(self)
                )

                # Before the existence probe, as in read_file.
                denied = self._read_access_error(str(dir_path))
                if denied:
                    denied.update({"has_errors": True, "operation": "browse_directory"})
                    return denied

                if not dir_path.exists():
                    return {
                        "status": "error",
                        "error": f"Directory not found: {directory_path}",
                        "has_errors": True,
                        "operation": "browse_directory",
                    }

                if not dir_path.is_dir():
                    return {
                        "status": "error",
                        "error": f"Path is not a directory: {directory_path}",
                        "has_errors": True,
                        "operation": "browse_directory",
                    }

                entries = []
                total_files = 0
                total_folders = 0

                try:
                    items = list(dir_path.iterdir())
                except PermissionError:
                    return {
                        "status": "error",
                        "error": f"Permission denied: {directory_path}",
                        "has_errors": True,
                        "operation": "browse_directory",
                    }

                for item in items:
                    try:
                        # Skip hidden files unless requested
                        if not show_hidden and item.name.startswith("."):
                            continue

                        stat_info = item.stat(follow_symlinks=False)
                        is_dir = item.is_dir()

                        if is_dir:
                            total_folders += 1
                        else:
                            total_files += 1

                        modified_dt = datetime.fromtimestamp(stat_info.st_mtime)

                        entry = {
                            "name": item.name,
                            "path": str(item),
                            "type": "folder" if is_dir else "file",
                            "size_bytes": stat_info.st_size if not is_dir else 0,
                            "size": (
                                format_size(stat_info.st_size, gb_decimals=2)
                                if not is_dir
                                else "-"
                            ),
                            "modified": modified_dt.strftime("%Y-%m-%d %H:%M"),
                            "modified_ago": _relative_time(modified_dt),
                            "extension": item.suffix.lower() if not is_dir else "",
                        }
                        entries.append(entry)

                    except (PermissionError, OSError) as e:
                        logger.debug(f"Skipping {item.name}: {e}")
                        continue

                # Sort: folders first, then by requested key
                def sort_key(entry):
                    is_folder = 0 if entry["type"] == "folder" else 1
                    if sort_by == "size":
                        return (is_folder, -entry["size_bytes"])
                    elif sort_by == "modified":
                        return (
                            is_folder,
                            entry["modified"],
                        )  # Ascending so reverse later
                    elif sort_by == "type":
                        return (is_folder, entry["extension"], entry["name"].lower())
                    else:  # name
                        return (is_folder, entry["name"].lower())

                entries.sort(key=sort_key)

                # For modified sort, reverse within each group (folders/files)
                # so most recent comes first
                if sort_by == "modified":
                    folders = [e for e in entries if e["type"] == "folder"]
                    files = [e for e in entries if e["type"] == "file"]
                    folders.sort(key=lambda e: e["modified"], reverse=True)
                    files.sort(key=lambda e: e["modified"], reverse=True)
                    entries = folders + files

                # Limit to 200 entries
                truncated = len(entries) > 200
                entries = entries[:200]

                # Compute parent path
                parent_path = (
                    str(dir_path.parent) if dir_path.parent != dir_path else None
                )

                return {
                    "status": "success",
                    "entries": entries,
                    "current_path": str(dir_path),
                    "parent_path": parent_path,
                    "total_files": total_files,
                    "total_folders": total_folders,
                    "total_entries": total_files + total_folders,
                    "entries_shown": len(entries),
                    "truncated": truncated,
                    "display_message": (
                        f"Listing {_count(len(entries), 'item')} in "
                        f"{dir_path.name or str(dir_path)} "
                        f"({_count(total_folders, 'folder')}, "
                        f"{_count(total_files, 'file')})"
                    ),
                }

            except Exception as e:
                logger.error(f"Error browsing directory: {e}")
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "browse_directory",
                }

        @tool(
            atomic=True,
        )
        def get_file_info(file_path: str) -> Dict[str, Any]:
            """
            Get detailed metadata and preview for a file.

            Returns file size, type, dates, and a content preview for text files.
            For CSV files, also returns column names and row count.

            Args:
                file_path: Path to the file

            Returns:
                Dictionary with file metadata and optional preview
            """
            try:
                fp = _resolve_target(file_path, None, _workspace_default(self))

                # Enforce the --allowed-paths sandbox: get_file_info returns a
                # content preview, so it must honor the same read boundary.
                denied = self._read_access_error(str(fp))
                if denied:
                    denied.update({"has_errors": True, "operation": "get_file_info"})
                    return denied

                if not fp.exists():
                    return {
                        **missing_file_error(file_path),
                        "has_errors": True,
                        "operation": "get_file_info",
                    }

                if not fp.is_file():
                    return {
                        "status": "error",
                        "error": f"Path is not a file: {file_path}",
                        "has_errors": True,
                        "operation": "get_file_info",
                    }

                stat_info = fp.stat()
                size_bytes = stat_info.st_size
                created_dt = datetime.fromtimestamp(stat_info.st_ctime)
                modified_dt = datetime.fromtimestamp(stat_info.st_mtime)

                # Determine MIME type
                mime_type, _ = mimetypes.guess_type(str(fp))
                if mime_type is None:
                    mime_type = "application/octet-stream"

                result = {
                    "status": "success",
                    "file_name": fp.name,
                    "file_path": str(fp.resolve()),
                    "file_size_bytes": size_bytes,
                    "file_size": format_size(size_bytes, gb_decimals=2),
                    "extension": fp.suffix.lower(),
                    "mime_type": mime_type,
                    "created": created_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "modified": modified_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "modified_ago": _relative_time(modified_dt),
                }

                # Determine if text file
                text_extensions = {
                    ".txt",
                    ".md",
                    ".py",
                    ".js",
                    ".ts",
                    ".java",
                    ".c",
                    ".cpp",
                    ".h",
                    ".json",
                    ".xml",
                    ".yaml",
                    ".yml",
                    ".csv",
                    ".tsv",
                    ".log",
                    ".ini",
                    ".conf",
                    ".sh",
                    ".bat",
                    ".html",
                    ".css",
                    ".sql",
                    ".toml",
                    ".cfg",
                    ".rst",
                    ".tex",
                }
                is_text = fp.suffix.lower() in text_extensions or (
                    mime_type and mime_type.startswith("text/")
                )
                result["is_text"] = is_text

                if is_text:
                    try:
                        file_content, used_encoding = read_text(fp)
                    except UnicodeDecodeError as exc:
                        file_content = None
                        result["encoding"] = "unknown"
                        result["preview"] = f"[Could not decode: {exc.reason}]"

                    if file_content is not None:
                        lines = file_content.splitlines()
                        result["encoding"] = used_encoding
                        result["line_count"] = len(lines)
                        result["preview"] = "\n".join(lines[:20])
                        if len(lines) > 20:
                            result["preview_note"] = (
                                f"Showing first 20 of {len(lines)} lines"
                            )

                        # CSV-specific info
                        if fp.suffix.lower() in (".csv", ".tsv"):
                            try:
                                delimiter = "\t" if fp.suffix.lower() == ".tsv" else ","
                                try:
                                    dialect = csv.Sniffer().sniff(
                                        file_content[:4096], delimiters=",\t;|"
                                    )
                                    delimiter = dialect.delimiter
                                except csv.Error:
                                    pass
                                csv_rows, csv_columns, header_note = (
                                    _read_delimited_rows(file_content, delimiter)
                                )
                                result["csv_columns"] = csv_columns
                                result["csv_row_count"] = len(csv_rows)
                                if header_note:
                                    result["header_note"] = header_note
                            except Exception as e:
                                logger.debug(f"Could not parse CSV structure: {e}")
                else:
                    result["encoding"] = "binary"
                    result["preview"] = (
                        f"[Binary file, {format_size(size_bytes, gb_decimals=2)}]"
                    )

                return result

            except Exception as e:
                logger.error(f"Error getting file info: {e}")
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "get_file_info",
                }

        @tool(
            atomic=True,
        )
        def analyze_data_file(
            file_path: str,
            analysis_type: str = "summary",
            columns: str = None,
            group_by: str = None,
            date_range: str = None,
            sheet: str = None,
        ) -> Dict[str, Any]:
            """
            Parse and analyze tabular data files with multiple analysis modes.

            Supports CSV, TSV, XLSX, and XLS files. Provides summary statistics,
            spending categorization, and trend analysis for financial data.
            A workbook is read one sheet at a time; the result's ``sheets``
            lists them all, so check it before saying data is not in the file.

            Args:
                file_path: Path to the data file
                analysis_type: 'summary', 'spending', 'trends', or 'full'
                columns: Comma-separated column names to focus on (optional)
                group_by: Column name to group rows by; numeric columns are
                    summed per group, largest first (optional)
                date_range: Rows dated in this period (optional): quarter
                    ('2025-Q1', "Q1'25"), year, month, day, or range
                    ('2025-01 to 2025-06'). Cells may use these forms. Else an
                    error.
                sheet: Workbook sheet to analyze (optional; default the sheet
                    the workbook opens on). Ignored for CSV/TSV.

            Returns:
                Dictionary with analysis results based on the requested type
            """
            try:
                raw_path = Path(file_path).expanduser()
                fp = _resolve_target(file_path, None, _workspace_default(self))

                def _resolve_indexed_basename(target: Path):
                    """Return an already-indexed document Path whose basename
                    matches *target*, or None. Consults only the in-sandbox index
                    — never *target*'s on-disk state — so it cannot be used to
                    probe files outside the sandbox."""
                    if hasattr(self, "rag") and self.rag and self.rag.indexed_files:
                        wanted = target.name.lower()
                        for indexed_path in self.rag.indexed_files:
                            if Path(indexed_path).name.lower() == wanted:
                                return Path(indexed_path)
                    return None

                # A bare name means the attachment, not a same-named file in the
                # working folder — so it needs no prompt.
                attached = None
                if (
                    not Path(file_path).is_absolute()
                    and len(Path(file_path).parts) == 1
                ):
                    attached = _resolve_indexed_basename(raw_path)
                if (
                    attached is not None
                    and attached.is_file()
                    and read_access_error(self, str(attached), prompt_user=False)
                    is None
                ):
                    fp = attached

                # Enforce the --allowed-paths sandbox FIRST — before any existence
                # or extension probe — so this tool adds no file-existence/type
                # oracle beyond the validator's own refusal. An out-of-sandbox path
                # proceeds only if its basename matches an indexed document that is
                # itself inside the sandbox (the fuzzy fallback below).
                denied = self._read_access_error(str(fp))
                if denied:
                    resolved = _resolve_indexed_basename(fp)
                    if (
                        resolved is None
                        or not resolved.exists()
                        or self._read_access_error(str(resolved))
                    ):
                        denied.update(
                            {"has_errors": True, "operation": "analyze_data_file"}
                        )
                        return denied
                    fp = resolved

                if not fp.exists():
                    # In-sandbox but missing: fuzzy-resolve to an indexed document
                    # by basename (re-validated against the sandbox).
                    resolved = _resolve_indexed_basename(fp)
                    if (
                        resolved
                        and resolved.exists()
                        and not self._read_access_error(str(resolved))
                    ):
                        fp = resolved
                    else:
                        return {
                            "status": "error",
                            "error": f"File not found: {file_path}",
                            "has_errors": True,
                            "operation": "analyze_data_file",
                            "hint": "Use list_indexed_documents to get the correct file path.",
                        }

                supported_extensions = {".csv", ".tsv", ".xlsx", ".xls"}
                if fp.suffix.lower() in IMAGE_EXTENSIONS:
                    return {
                        "status": "error",
                        "error": (
                            f"{fp.name} is an image, not a spreadsheet. If it is "
                            "attached or indexed, search its text with "
                            "query_documents. To look at it, call "
                            "answer_question_about_image with image_path set to "
                            f"{fp} and question set to what the user asked."
                        ),
                        "has_errors": True,
                        "operation": "analyze_data_file",
                    }
                if fp.suffix.lower() not in supported_extensions:
                    return {
                        "status": "error",
                        "error": (
                            f"Unsupported file type: {fp.suffix}. "
                            f"Supported types: {', '.join(sorted(supported_extensions))}"
                        ),
                        "has_errors": True,
                        "operation": "analyze_data_file",
                    }

                # Read the file (use resolved fp path in case of fallback)
                rows, all_columns, read_error, sheet_info = _read_tabular_file(
                    str(fp), sheet
                )
                sheet_fields = {}
                if sheet_info and "header_note" in sheet_info:
                    sheet_fields["header_note"] = sheet_info["header_note"]
                if sheet_info and "sheet" in sheet_info:
                    read, names = sheet_info["sheet"], sheet_info["sheets"]
                    sheet_fields = {"sheet": read, "sheets": names}
                    others = [n for n in names if n != read]
                    if others:
                        sheet_fields["other_sheets_note"] = (
                            f"This covers sheet {read!r} only. The workbook also "
                            f"has {', '.join(repr(n) for n in others)}; pass "
                            "sheet=<name> to analyze one."
                        )

                if read_error:
                    return {
                        "status": "error",
                        "error": read_error,
                        "has_errors": True,
                        "operation": "analyze_data_file",
                    }

                if not rows:
                    return {
                        "status": "success",
                        "file": fp.name,
                        "row_count": 0,
                        "columns": all_columns,
                        **sheet_fields,
                        "message": "File is empty or contains only headers.",
                    }

                # --- Date range filtering ---
                if date_range:
                    parsed_range = parse_date_range(date_range)
                    if parsed_range is None:
                        return {
                            "status": "error",
                            "error": (
                                f"Unsupported date_range: {date_range!r}. "
                                f"Use a {DATE_RANGE_FORMATS}."
                            ),
                            "has_errors": True,
                            "operation": "analyze_data_file",
                        }
                    start_ym, end_ym = parsed_range

                    # Find a date column
                    date_col_candidates = [
                        c
                        for c in all_columns
                        if any(
                            kw in c.lower()
                            for kw in (
                                "date",
                                "time",
                                "posted",
                                "period",
                                "month",
                                "year",
                                "quarter",
                            )
                        )
                    ]
                    if not date_col_candidates:
                        return {
                            "status": "error",
                            "error": (
                                f"date_range {date_range!r} given, but no date "
                                "column was found (looked for a column name "
                                "containing date/time/posted/period/month/year/"
                                f"quarter). Available columns: {', '.join(all_columns)}"
                            ),
                            "has_errors": True,
                            "operation": "analyze_data_file",
                        }
                    date_col_filter = date_col_candidates[0]

                    filtered = []
                    unreadable = []
                    dated = 0
                    for row in rows:
                        dv = row.get(date_col_filter)
                        if dv is None or str(dv).strip() == "":
                            continue
                        span = _cell_month_span(dv)
                        if span is None:
                            unreadable.append(str(dv))
                            continue
                        dated += 1
                        if start_ym <= span[0] and span[1] <= end_ym:
                            filtered.append(row)
                    if unreadable and not dated:
                        examples = ", ".join(repr(v) for v in unreadable[:3])
                        return {
                            "status": "error",
                            "error": (
                                f"date_range {date_range!r} could not be applied: "
                                f"no value in column '{date_col_filter}' reads as "
                                f"a date (e.g. {examples}). Cells must hold a "
                                "quarter ('2025-Q1', 'Q1 2025'), year, month "
                                "('2025-03') or date. Call again without "
                                "date_range, using group_by="
                                f"'{date_col_filter}' to split the rows by it."
                            ),
                            "has_errors": True,
                            "operation": "analyze_data_file",
                        }
                    rows = filtered
                    if not rows:
                        return {
                            "status": "success",
                            "file": fp.name,
                            "row_count": 0,
                            "date_filter_applied": date_range,
                            "date_filter_parsed": {"start": start_ym, "end": end_ym},
                            "date_column": date_col_filter,
                            **(
                                {"date_rows_unreadable": len(unreadable)}
                                if unreadable
                                else {}
                            ),
                            "message": (
                                f"No rows in column '{date_col_filter}' fall "
                                f"between {start_ym} and {end_ym} (inclusive), "
                                f"parsed from date_range {date_range!r}."
                            ),
                        }

                # Filter columns if specified
                focus_columns = all_columns
                if columns:
                    requested = [c.strip() for c in columns.split(",")]
                    focus_columns = [
                        m
                        for m in (_match_column(c, all_columns) for c in requested)
                        if m
                    ]
                    if not focus_columns:
                        return {
                            "status": "error",
                            "error": (
                                f"None of the requested columns found. "
                                f"Available columns: {', '.join(all_columns)}"
                            ),
                            "has_errors": True,
                            "operation": "analyze_data_file",
                        }

                result = {
                    "status": "success",
                    "file": fp.name,
                    "file_path": str(fp.resolve()),
                    **sheet_fields,
                    "row_count": len(rows),
                    "columns": all_columns,
                    "column_count": len(all_columns),
                }
                if date_range:
                    result["date_filter_applied"] = date_range
                    result["date_filter_parsed"] = {"start": start_ym, "end": end_ym}
                    result["date_column"] = date_col_filter
                    if unreadable:
                        result["date_rows_unreadable"] = len(unreadable)

                # Infer column types
                column_types = {}
                for col in all_columns:
                    col_values = [row.get(col) for row in rows]
                    column_types[col] = _infer_column_type(col_values)
                result["column_types"] = column_types

                # --- Summary analysis ---
                if analysis_type in ("summary", "full"):
                    summary = {}
                    for col in focus_columns:
                        col_values = [row.get(col) for row in rows]
                        col_type = column_types.get(col, "text")

                        col_summary: Dict[str, Any] = {"type": col_type}

                        if col_type == "numeric":
                            filled = [
                                v
                                for v in col_values
                                if v is not None and str(v).strip() != ""
                            ]
                            numeric_vals = [
                                n for n in map(_read_number, filled) if n is not None
                            ]
                            if len(numeric_vals) < len(filled):
                                col_summary["cells_without_number"] = len(filled) - len(
                                    numeric_vals
                                )
                            if numeric_vals:
                                numeric_vals_sorted = sorted(numeric_vals)
                                col_summary["min"] = round(min(numeric_vals), 2)
                                col_summary["max"] = round(max(numeric_vals), 2)
                                col_summary["sum"] = round(sum(numeric_vals), 2)
                                col_summary["mean"] = round(
                                    sum(numeric_vals) / len(numeric_vals), 2
                                )
                                mid = len(numeric_vals_sorted) // 2
                                if (
                                    len(numeric_vals_sorted) % 2 == 0
                                    and len(numeric_vals_sorted) > 1
                                ):
                                    col_summary["median"] = round(
                                        (
                                            numeric_vals_sorted[mid - 1]
                                            + numeric_vals_sorted[mid]
                                        )
                                        / 2,
                                        2,
                                    )
                                else:
                                    col_summary["median"] = round(
                                        numeric_vals_sorted[mid], 2
                                    )
                                col_summary["count"] = len(numeric_vals)
                        else:
                            # Text or date column
                            non_empty = [
                                str(v).strip()
                                for v in col_values
                                if v is not None and str(v).strip()
                            ]
                            col_summary["unique_values"] = len(set(non_empty))
                            counter = Counter(non_empty)
                            col_summary["top_values"] = [
                                {"value": val, "count": cnt}
                                for val, cnt in counter.most_common(10)
                            ]
                            col_summary["total_non_empty"] = len(non_empty)

                        summary[col] = col_summary

                    result["summary"] = summary
                    groupable = [
                        col
                        for col, info in summary.items()
                        if info["type"] != "numeric"
                        and 1 < info.get("unique_values", 0) <= 20
                    ]
                    has_numeric = any(
                        info["type"] == "numeric" for info in summary.values()
                    )
                    if groupable and has_numeric and not group_by:
                        # Models read the overall sum as the answer to "which X has the most".
                        result["per_group_totals"] = (
                            "Not computed in this summary. Call analyze_data_file "
                            f"again with group_by set to one of {groupable} to sum "
                            "every numeric column per value."
                        )

                    # Sample rows (first 5)
                    result["sample_rows"] = rows[:5]

                # --- Spending analysis ---
                if analysis_type in ("spending", "full"):
                    spending = {}

                    # Auto-detect amount columns
                    amount_keywords = {
                        "amount",
                        "debit",
                        "credit",
                        "total",
                        "balance",
                        "price",
                        "cost",
                        "payment",
                        "charge",
                        "withdrawal",
                        "deposit",
                        "net",
                        "gross",
                        "fee",
                    }
                    date_keywords = {
                        "date",
                        "time",
                        "posted",
                        "transaction",
                        "effective",
                        "settlement",
                        "booking",
                    }
                    desc_keywords = {
                        "description",
                        "desc",
                        "memo",
                        "merchant",
                        "payee",
                        "category",
                        "name",
                        "vendor",
                        "details",
                        "narrative",
                        "reference",
                        "particulars",
                    }

                    def _find_columns(keywords: set) -> List[str]:
                        found = []
                        for col in all_columns:
                            col_lower = col.lower()
                            for kw in keywords:
                                if kw in col_lower:
                                    found.append(col)
                                    break
                        return found

                    amount_cols = _find_columns(amount_keywords)
                    date_cols = _find_columns(date_keywords)
                    desc_cols = _find_columns(desc_keywords)

                    # Also consider numeric columns as potential amount columns
                    if not amount_cols:
                        amount_cols = [
                            col
                            for col in all_columns
                            if column_types.get(col) == "numeric"
                        ]

                    spending["detected_amount_columns"] = amount_cols
                    spending["detected_date_columns"] = date_cols
                    spending["detected_description_columns"] = desc_cols

                    if amount_cols:
                        # Use the first amount column for primary analysis
                        primary_amount_col = amount_cols[0]
                        amounts = []
                        for row in rows:
                            amount = _read_number(row.get(primary_amount_col))
                            if amount is not None:
                                amounts.append(amount)

                        debits = [a for a in amounts if a < 0]
                        credits = [a for a in amounts if a > 0]

                        spending["primary_amount_column"] = primary_amount_col
                        spending["total_transactions"] = len(amounts)
                        spending["total_spending"] = (
                            round(abs(sum(debits)), 2) if debits else 0
                        )
                        spending["total_income"] = (
                            round(sum(credits), 2) if credits else 0
                        )
                        spending["net"] = round(sum(amounts), 2)
                        spending["avg_transaction"] = (
                            round(sum(amounts) / len(amounts), 2) if amounts else 0
                        )
                        spending["largest_expense"] = (
                            round(min(debits), 2) if debits else 0
                        )
                        spending["largest_income"] = (
                            round(max(credits), 2) if credits else 0
                        )

                        # Check for separate debit/credit columns
                        debit_cols = [
                            c
                            for c in amount_cols
                            if "debit" in c.lower()
                            or "withdrawal" in c.lower()
                            or "charge" in c.lower()
                        ]
                        credit_cols = [
                            c
                            for c in amount_cols
                            if "credit" in c.lower() or "deposit" in c.lower()
                        ]

                        if debit_cols and credit_cols:
                            debit_col = debit_cols[0]
                            credit_col = credit_cols[0]
                            total_debits = 0.0
                            total_credits = 0.0
                            for row in rows:
                                dv = row.get(debit_col)
                                cv = row.get(credit_col)
                                if dv is not None and str(dv).strip():
                                    total_debits += abs(_parse_numeric(dv))
                                if cv is not None and str(cv).strip():
                                    total_credits += abs(_parse_numeric(cv))
                            spending["separate_columns_detected"] = True
                            spending["debit_column"] = debit_col
                            spending["credit_column"] = credit_col
                            spending["total_debits"] = round(total_debits, 2)
                            spending["total_credits"] = round(total_credits, 2)

                        # Group by category/merchant
                        if desc_cols:
                            primary_desc_col = desc_cols[0]
                            category_spending: Dict[str, float] = {}
                            for row in rows:
                                desc = str(row.get(primary_desc_col, "")).strip()
                                if not desc:
                                    desc = "Unknown"
                                amount_val = _parse_numeric(row.get(primary_amount_col))
                                if amount_val < 0:
                                    # Accumulate spending (as positive values)
                                    category_spending[desc] = category_spending.get(
                                        desc, 0
                                    ) + abs(amount_val)

                            # Sort by total spending, top 20
                            sorted_categories = sorted(
                                category_spending.items(),
                                key=lambda x: x[1],
                                reverse=True,
                            )[:20]
                            spending["spending_by_category"] = [
                                {"category": cat, "total": round(total, 2)}
                                for cat, total in sorted_categories
                            ]
                            spending["description_column"] = primary_desc_col

                        # Monthly breakdown if dates detected
                        if date_cols:
                            primary_date_col = date_cols[0]
                            monthly_totals: Dict[str, float] = {}
                            monthly_spending: Dict[str, float] = {}
                            monthly_income: Dict[str, float] = {}
                            quarterly_totals: Dict[str, float] = {}
                            quarterly_spending: Dict[str, float] = {}
                            quarterly_income: Dict[str, float] = {}
                            unplaced = 0

                            for row in rows:
                                date_val = row.get(primary_date_col)
                                amount_val = _parse_numeric(row.get(primary_amount_col))
                                period = (
                                    None
                                    if date_val is None or str(date_val).strip() == ""
                                    else _cell_period(date_val)
                                )
                                if period is None:
                                    unplaced += 1
                                    continue
                                kind, key, _day = period
                                if kind == "quarter":
                                    totals, spent, income = (
                                        quarterly_totals,
                                        quarterly_spending,
                                        quarterly_income,
                                    )
                                else:
                                    totals, spent, income = (
                                        monthly_totals,
                                        monthly_spending,
                                        monthly_income,
                                    )
                                totals[key] = totals.get(key, 0) + amount_val
                                if amount_val < 0:
                                    spent[key] = spent.get(key, 0) + abs(amount_val)
                                else:
                                    income[key] = income.get(key, 0) + amount_val

                            for name, label, totals, spent, income in (
                                (
                                    "monthly_breakdown",
                                    "month",
                                    monthly_totals,
                                    monthly_spending,
                                    monthly_income,
                                ),
                                (
                                    "quarterly_breakdown",
                                    "quarter",
                                    quarterly_totals,
                                    quarterly_spending,
                                    quarterly_income,
                                ),
                            ):
                                if not totals:
                                    continue
                                spending[name] = [
                                    {
                                        label: k,
                                        "net": round(totals.get(k, 0), 2),
                                        "spending": round(spent.get(k, 0), 2),
                                        "income": round(income.get(k, 0), 2),
                                    }
                                    for k in sorted(totals)
                                ]
                                spending["date_column"] = primary_date_col
                            if unplaced:
                                spending["date_rows_unplaced"] = unplaced
                    else:
                        spending["message"] = (
                            "Could not auto-detect amount columns. "
                            "Try specifying columns manually with the 'columns' parameter."
                        )

                    result["spending_analysis"] = spending

                # --- Trends analysis ---
                if analysis_type in ("trends", "full"):
                    trends: Dict[str, Any] = {}

                    # Find date and amount columns
                    date_keywords_t = {
                        "date",
                        "time",
                        "posted",
                        "transaction",
                        "effective",
                    }
                    amount_keywords_t = {
                        "amount",
                        "debit",
                        "credit",
                        "total",
                        "price",
                        "cost",
                        "payment",
                    }

                    def _find_cols(keywords: set) -> List[str]:
                        found = []
                        for col in all_columns:
                            cl = col.lower()
                            for kw in keywords:
                                if kw in cl:
                                    found.append(col)
                                    break
                        return found

                    trend_date_cols = _find_cols(date_keywords_t)
                    trend_amount_cols = _find_cols(amount_keywords_t)

                    if not trend_amount_cols:
                        trend_amount_cols = [
                            col
                            for col in all_columns
                            if column_types.get(col) == "numeric"
                        ]

                    if trend_date_cols and trend_amount_cols:
                        date_col = trend_date_cols[0]
                        amount_col = trend_amount_cols[0]

                        monthly_data: Dict[str, List[float]] = {}
                        weekly_data: Dict[str, List[float]] = {}
                        quarterly_data: Dict[str, List[float]] = {}
                        trend_unplaced = 0

                        for row in rows:
                            date_val = row.get(date_col)
                            amount_val = _read_number(row.get(amount_col))
                            period = (
                                None
                                if date_val is None or str(date_val).strip() == ""
                                else _cell_period(date_val)
                            )
                            if period is None:
                                trend_unplaced += 1
                                continue
                            if amount_val is None:
                                continue
                            kind, key, day = period
                            if kind == "quarter":
                                quarterly_data.setdefault(key, []).append(amount_val)
                                continue
                            monthly_data.setdefault(key, []).append(amount_val)
                            if day is not None:
                                weekly_data.setdefault(
                                    day.strftime("%Y-W%W"), []
                                ).append(amount_val)

                        if monthly_data:
                            monthly_summary = []
                            for month in sorted(monthly_data.keys()):
                                vals = monthly_data[month]
                                monthly_summary.append(
                                    {
                                        "period": month,
                                        "total": round(sum(vals), 2),
                                        "count": len(vals),
                                        "average": (
                                            round(sum(vals) / len(vals), 2)
                                            if vals
                                            else 0
                                        ),
                                    }
                                )
                            trends["monthly"] = monthly_summary

                            # Identify highest/lowest periods
                            if len(monthly_summary) > 1:
                                by_total = sorted(
                                    monthly_summary, key=lambda x: x["total"]
                                )
                                trends["lowest_period"] = by_total[0]
                                trends["highest_period"] = by_total[-1]

                        if weekly_data:
                            weekly_summary = []
                            for week in sorted(weekly_data.keys()):
                                vals = weekly_data[week]
                                weekly_summary.append(
                                    {
                                        "period": week,
                                        "total": round(sum(vals), 2),
                                        "count": len(vals),
                                    }
                                )
                            # Limit weekly to most recent 20 weeks
                            trends["weekly"] = weekly_summary[-20:]

                        if quarterly_data:
                            trends["quarterly"] = [
                                {
                                    "period": quarter,
                                    "total": round(sum(vals), 2),
                                    "count": len(vals),
                                    "average": round(sum(vals) / len(vals), 2),
                                }
                                for quarter, vals in sorted(quarterly_data.items())
                            ]
                        if trend_unplaced:
                            trends["date_rows_unplaced"] = trend_unplaced

                        trends["date_column"] = date_col
                        trends["amount_column"] = amount_col
                    else:
                        trends["message"] = (
                            "Could not detect both date and amount columns for trend analysis. "
                            f"Date columns found: {trend_date_cols}, "
                            f"Amount columns found: {trend_amount_cols}"
                        )

                    result["trends_analysis"] = trends

                # --- GROUP BY aggregation ---
                if group_by:
                    group_by = _match_column(group_by, all_columns) or group_by
                    if group_by not in all_columns:
                        result["group_by_error"] = (
                            f"Column '{group_by}' not found. Available: {', '.join(all_columns)}"
                        )
                    else:
                        # Determine which numeric columns to aggregate
                        agg_columns = focus_columns if columns else all_columns
                        numeric_agg_cols = [
                            c
                            for c in agg_columns
                            if column_types.get(c) == "numeric" and c != group_by
                        ]
                        # Group and sum
                        group_sums: Dict[str, Dict[str, float]] = {}
                        group_counts: Dict[str, int] = {}
                        for row in rows:
                            key = str(row.get(group_by, "")).strip() or "(empty)"
                            if key not in group_sums:
                                group_sums[key] = {c: 0.0 for c in numeric_agg_cols}
                                group_counts[key] = 0
                            group_counts[key] += 1
                            for c in numeric_agg_cols:
                                raw = row.get(c)
                                if raw is not None and str(raw).strip():
                                    group_sums[key][c] += _parse_numeric(raw)
                        # Sort by the most "revenue-like" numeric column first.
                        # Try keywords in priority order so "revenue" beats "unit_price".
                        _SORT_PRIORITY = (
                            "revenue",
                            "sales",
                            "total",
                            "amount",
                            "gross",
                            "net",
                            "value",
                        )
                        sort_col = None
                        for _kw in _SORT_PRIORITY:
                            _match = next(
                                (c for c in numeric_agg_cols if _kw in c.lower()), None
                            )
                            if _match:
                                sort_col = _match
                                break
                        if sort_col is None:
                            sort_col = numeric_agg_cols[0] if numeric_agg_cols else None
                        sorted_groups = sorted(
                            group_sums.items(),
                            key=lambda kv: kv[1].get(sort_col, 0) if sort_col else 0,
                            reverse=True,
                        )
                        group_by_result = []
                        for grp_key, grp_sums in sorted_groups[:25]:
                            entry: Dict[str, Any] = {
                                group_by: grp_key,
                                "row_count": group_counts[grp_key],
                            }
                            for c in numeric_agg_cols:
                                entry[f"{c}_total"] = round(grp_sums[c], 2)
                            group_by_result.append(entry)
                        result["group_by"] = group_by
                        result["group_by_sort_column"] = sort_col
                        result["group_by_results"] = group_by_result
                        if group_by_result:
                            result["top_1"] = group_by_result[0]

                # Limit output size for LLM context
                # Truncate sample_rows if too many columns
                if "sample_rows" in result and len(all_columns) > 20:
                    for i, row in enumerate(result["sample_rows"]):
                        truncated_row = {k: row[k] for k in list(row.keys())[:20]}
                        truncated_row["_note"] = (
                            f"Showing 20 of {len(all_columns)} columns"
                        )
                        result["sample_rows"][i] = truncated_row

                return result

            except ImportError as e:
                logger.error(f"Missing dependency for data analysis: {e}")
                return {
                    "status": "error",
                    "error": (
                        f"Missing dependency: {e}. "
                        f"{missing_package_hint('python-dateutil', 'openpyxl')}"
                    ),
                    "has_errors": True,
                    "operation": "analyze_data_file",
                }
            except Exception as e:
                logger.error(f"Error analyzing data file: {e}")
                import traceback

                logger.error(traceback.format_exc())
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "analyze_data_file",
                }

        @tool(
            atomic=True,
        )
        def list_recent_files(
            location: str = "all",
            file_types: str = None,
            max_results: int = 20,
            days: int = 30,
        ) -> Dict[str, Any]:
            """
            Find recently modified files in common user directories.

            Scans Documents, Downloads, Desktop, and other common locations
            for files modified within the specified time range.

            Args:
                location: 'all', 'documents', 'downloads', or 'desktop'
                file_types: Comma-separated extensions to filter
                max_results: Maximum results across all output fields (1-200)
                days: Only show files modified within this many days

            Returns:
                Dictionary with list of recent files sorted by modification time
            """
            try:
                if (
                    not isinstance(max_results, int)
                    or isinstance(max_results, bool)
                    or not 1 <= max_results <= 200
                ):
                    raise ValueError("max_results must be an integer between 1 and 200")
                home = Path.home()

                # Determine directories to scan
                location_map = {
                    "documents": [documents_dir(home)],
                    "downloads": [home / "Downloads"],
                    "desktop": [home / "Desktop"],
                    "all": [
                        documents_dir(home),
                        home / "Downloads",
                        home / "Desktop",
                        home / "OneDrive",
                    ],
                }

                dirs_to_scan = location_map.get(location.lower(), location_map["all"])

                # Filter extensions
                if file_types:
                    allowed_extensions = {
                        f".{ext.strip().lower()}" for ext in file_types.split(",")
                    }
                else:
                    allowed_extensions = {
                        ".pdf",
                        ".doc",
                        ".docx",
                        ".txt",
                        ".md",
                        ".csv",
                        ".json",
                        ".xlsx",
                        ".xls",
                        ".pptx",
                        ".ppt",
                        ".odt",
                        ".epub",
                        ".rtf",
                        ".html",
                        ".xml",
                        ".yaml",
                        ".yml",
                        ".py",
                        ".js",
                        ".ts",
                        ".jpg",
                        ".jpeg",
                        ".png",
                        ".gif",
                        ".bmp",
                        ".svg",
                        ".zip",
                        ".rar",
                        ".7z",
                        ".mp3",
                        ".mp4",
                        ".wav",
                    }

                cutoff = datetime.now() - timedelta(days=days)
                recent_files = []
                total_found = 0
                other_types: Counter = Counter()
                denied_locations = {}
                waiting_on_macos: List[str] = []
                denied_by_macos: List[str] = []

                readable = []
                for scan_dir in dirs_to_scan:
                    if not scan_dir.exists():
                        continue
                    denied = self._read_access_error(str(scan_dir))
                    if denied:
                        denied_locations[scan_dir.name] = denied["error"]
                        continue
                    readable.append(scan_dir)
                # Listing these is the job, so ask first instead of freezing the turn.
                access = macos_access(readable)

                for scan_dir in readable:
                    state = access.get(scan_dir.resolve())
                    if state == ASKING:
                        waiting_on_macos.append(scan_dir.name)
                        continue
                    if state == DENIED:
                        denied_by_macos.append(scan_dir.name)
                        continue

                    try:
                        for item in scan_dir.rglob("*"):
                            if item.is_symlink() or not item.is_file():
                                continue

                            # Skip hidden files
                            if item.name.startswith("."):
                                continue

                            try:
                                stat_info = item.stat()
                                modified_dt = datetime.fromtimestamp(stat_info.st_mtime)

                                # Check if within date range
                                if modified_dt < cutoff:
                                    continue

                                # Counted, so the answer can say what the type filter left out.
                                if item.suffix.lower() not in allowed_extensions:
                                    other_types[item.suffix.lower() or "(none)"] += 1
                                    continue

                                total_found += 1
                                item_info = {
                                    "file_name": item.name,
                                    "file_path": str(item),
                                    "size_bytes": stat_info.st_size,
                                    "size": format_size(
                                        stat_info.st_size, gb_decimals=2
                                    ),
                                    "modified": modified_dt.strftime("%Y-%m-%d %H:%M"),
                                    "modified_ago": _relative_time(modified_dt),
                                    "extension": item.suffix.lower(),
                                    "directory": str(item.parent),
                                }
                                entry = (stat_info.st_mtime_ns, total_found, item_info)
                                if len(recent_files) < max_results:
                                    heapq.heappush(recent_files, entry)
                                else:
                                    heapq.heappushpop(recent_files, entry)
                            except (PermissionError, OSError) as exc:
                                logger.debug("Could not inspect %s: %s", item, exc)
                                continue

                    except (PermissionError, OSError) as e:
                        logger.debug(f"Could not scan {scan_dir}: {e}")
                        continue

                shown = [entry[2] for entry in sorted(recent_files, reverse=True)]
                locations_searched = [
                    d.name
                    for d in dirs_to_scan
                    if d.exists()
                    and d.name not in denied_locations
                    and d.name not in waiting_on_macos
                    and d.name not in denied_by_macos
                ]
                waiting_note = (
                    "macOS is asking whether GAIA may read "
                    + ", ".join(f"~/{name}" for name in waiting_on_macos)
                    + ". Ask the user to answer that dialog, then call "
                    "list_recent_files again."
                    if waiting_on_macos
                    else ""
                )
                macos_denied_note = (
                    "macOS denied GAIA access to "
                    + ", ".join(f"~/{name}" for name in denied_by_macos)
                    + ". The user can allow it in System Settings > Privacy & "
                    "Security > Files and Folders, then ask again."
                    if denied_by_macos
                    else ""
                )
                if (
                    denied_locations or waiting_on_macos or denied_by_macos
                ) and not locations_searched:
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": " ".join(
                            [
                                *denied_locations.values(),
                                waiting_note,
                                macos_denied_note,
                            ]
                        ).strip(),
                        "has_errors": True,
                        "operation": "list_recent_files",
                    }
                truncated = total_found > len(shown)

                # Build display_message with collapsible extra files
                loc_str = ", ".join(locations_searched)
                display_parts = [
                    f"Found {total_found} recent file(s) in {loc_str} (last {days} days)"
                ]
                for f in shown:
                    display_parts.append(f"  {f['file_name']} ({f['directory']})")
                if truncated:
                    display_parts.append(
                        f"Showing {len(shown)} of {total_found}; {total_found - len(shown)} "
                        "files omitted. Narrow location, file_types, or days to see other matches."
                    )
                if other_types:
                    kinds = ", ".join(
                        f"{count} {ext}" for ext, count in other_types.most_common(8)
                    )
                    display_parts.append(
                        f"Not listed: {sum(other_types.values())} other recent "
                        f"file(s) of types outside the filter ({kinds}). Pass "
                        "file_types to include them."
                    )
                if denied_locations:
                    display_parts.append(
                        "Not searched (outside the allowed folders): "
                        + ", ".join(denied_locations)
                    )
                if waiting_note:
                    display_parts.append(f"Not searched yet: {waiting_note}")
                if macos_denied_note:
                    display_parts.append(f"Not searched: {macos_denied_note}")

                result = {
                    "status": "success",
                    "files": shown,
                    "truncated": truncated,
                    "count": len(shown),
                    "total_found": total_found,
                    "locations_searched": locations_searched,
                    "days_range": days,
                    "display_message": "\n".join(display_parts),
                }
                if other_types:
                    # Bounded: any text after a dot counts as a type, so a big tree has many.
                    result["other_types_not_listed"] = dict(other_types.most_common(20))
                if denied_locations:
                    result["locations_not_searched"] = denied_locations
                if waiting_on_macos:
                    result["locations_waiting_for_macos"] = waiting_on_macos
                if denied_by_macos:
                    result["locations_denied_by_macos"] = denied_by_macos
                return result

            except Exception as e:
                logger.error(f"Error listing recent files: {e}")
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "list_recent_files",
                }
