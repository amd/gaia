#!/usr/bin/env python
# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
File I/O tools mixin.

This module provides a mixin class with file I/O operations that can be
inherited by agents that need file manipulation capabilities.
"""

import ast
import difflib
import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from gaia.agents.base.errors import missing_host_attr_message, require_host_attr
from gaia.agents.base.file_snapshots import before_change
from gaia.agents.base.tools import tool
from gaia.agents.base.verification import NOT_EXECUTED
from gaia.agents.tools.document_text import (
    HTML_PAGES,
    DocumentTooLong,
    cached_document_text,
    document_type,
    index_only_error,
    read_budget,
    read_document,
    read_html_text,
    text_page_notes,
    too_long_error,
    with_small_limit_warning,
)
from gaia.agents.tools.edit_impact import edit_impact
from gaia.agents.tools.file_edit import (
    after_excerpt,
    apply_unique_replacement,
    file_read_record,
    masked_secret_refusal,
    read_first_preflight,
    stamp_of,
    turn_of,
)
from gaia.agents.tools.file_outline import outline_entries, render_outline
from gaia.agents.tools.file_registration import current_owner, file_tool
from gaia.agents.tools.path_access import (
    locked_file_error,
    missing_file_error,
    read_permission_error,
    read_refusal,
    readable_entry,
)
from gaia.agents.tools.search_scope import path_validator_of
from gaia.agents.tools.text_files import (
    match_excerpt,
    read_exact,
    read_text,
    text_encoding,
    write_exact,
)
from gaia.agents.tools.workspace_paths import (
    _project_target_for,
    _resolve_target,
    _workspace_default,
    _workspace_target,
)
from gaia.logger import get_logger
from gaia.security import BackupError

logger = get_logger(__name__)


def _match_newlines(block: str, reference: str) -> str:
    """Rewrite *block*'s line endings to the ones *reference* already uses.

    Generated text arrives LF-terminated. Splicing it into a CRLF file
    unchanged would leave that file with two different line endings, which
    is worse than consistently either one.
    """
    if "\r\n" not in reference:
        return block
    return block.replace("\r\n", "\n").replace("\n", "\r\n")


def _python_syntax_error(path: Path, content: str) -> Optional[str]:
    """Why a just-written .py file will not run, or ``None`` when it parses.

    Reported with the write itself: a model told only "success" wrote a stray
    backslash into a print call, then called the later "unterminated string
    literal" a parsing artifact and described output the file cannot produce.
    """
    if path.suffix != ".py":
        return None
    try:
        ast.parse(content)
    except SyntaxError as e:
        return (
            f"line {e.lineno}: {e.msg} — the file was saved but will not run. "
            "Fix it before answering."
        )
    except ValueError as e:
        # Python 3.10/3.11 raise ValueError (not SyntaxError) for null bytes;
        # 3.12+ raises SyntaxError. Catch both so the check itself can't crash
        # a successful write into a reported failure.
        return f"{e} — the file was saved but will not run. Fix it before answering."
    return None


def _python_compile_error(source: str, filename: str) -> str | None:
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


def _directory_path_error(file_path: str) -> Dict[str, Any]:
    """Error payload for a tool that expects a file but was given a directory.

    ``os.path.exists`` is true for a directory, so the existing-path guard lets
    it through to ``open()``, which raises ``IsADirectoryError`` into the
    generic exception handler as a raw errno string (#3890). The message here
    stays tool-agnostic rather than naming a specific listing tool, since
    ``browse_directory`` isn't registered for every agent that composes this
    mixin.
    """
    return {
        "status": "error",
        "error": (
            f"'{file_path}' is a directory, not a file. List its contents "
            "first, then use this tool on a file inside it."
        ),
    }


def _show_after_write(console: Any, show: Callable[[Any], None]) -> Optional[str]:
    """Run a post-write display step and report, never raise (#3676).

    The bytes are on disk before any of these run, so a failure here is a
    display failure, not a failed edit. Letting it reach the tool's ``except``
    turned a completed write into ``{"status": "error"}``, and the model then
    told the user the file was untouched.
    """
    if console is None:
        return None
    try:
        show(console)
        return None
    except Exception as e:
        logger.warning("Could not display the change (the write succeeded): %s", e)
        return f"the file was written; displaying the change failed: {e}"


class FunctionLookupError(Exception):
    """``replace_function`` could not resolve the name to exactly one definition."""


def _qualified_functions(tree: ast.Module) -> Dict[str, list]:
    """Map every ``def`` in a module to its dotted qualified name.

    ``foo`` for a module-level function, ``Runner.run`` for a method,
    ``outer.helper`` for a nested one. Statements that do not open a scope
    (``if``/``try``/``with``/``for``) are transparent, so a function guarded by
    ``if TYPE_CHECKING:`` is still module-level.
    """
    found: Dict[str, list] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = f"{prefix}{child.name}"
                found.setdefault(qualname, []).append(child)
                walk(child, f"{qualname}.")
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            else:
                walk(child, prefix)

    walk(tree, "")
    return found


def _resolve_function_node(tree: ast.Module, function_name: str):
    """Find the one definition ``function_name`` names, or raise.

    A bare name resolves against module-level functions only; a nested or
    method-level definition must be named ``Class.method`` / ``outer.inner``.
    Guessing is what let ``replace_function("run")`` rewrite the first ``run``
    anywhere in the file.
    """
    name = (function_name or "").strip()
    table = _qualified_functions(tree)
    matches = table.get(name, [])

    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        where = ", ".join(str(node.lineno) for node in matches)
        raise FunctionLookupError(
            f"'{name}' is defined more than once (lines {where}). Refusing to "
            "guess which definition to replace — for an @overload stack or a "
            "conditional definition, edit the file with edit_python_file instead."
        )

    if "." not in name:
        nested = sorted(q for q in table if q.rsplit(".", 1)[-1] == name)
        if nested:
            options = ", ".join(repr(q) for q in nested)
            raise FunctionLookupError(
                f"No module-level function named '{name}'. It is defined as "
                f"{options}. Pass the qualified name so the right definition is "
                "replaced."
            )

    raise FunctionLookupError(f"Function '{function_name}' not found in file")


def _misplaced_target(new_tree: ast.Module, qualname: str) -> Optional[str]:
    """Why the rewritten module no longer defines ``qualname``; ``None`` if fine.

    An exact span is not enough on its own: a de-indented method parses cleanly
    at module level, so the syntax gate passes while the definition quietly
    leaves its class. The qualified name encodes the scope, so resolving it again
    in the rewritten tree checks placement, not just presence.
    """
    table = _qualified_functions(new_tree)
    found = table.get(qualname, [])
    if len(found) == 1:
        return None

    if len(found) > 1:
        return (
            f"The replacement defines '{qualname}' {len(found)} times; it must "
            "define it exactly once."
        )

    basename = qualname.rsplit(".", 1)[-1]
    moved = sorted(q for q in table if q.rsplit(".", 1)[-1] == basename)
    if moved:
        return (
            f"The replacement moves '{qualname}' to "
            f"{', '.join(repr(q) for q in moved)}. Indent new_implementation to "
            f"match the definition it replaces — nothing was written."
        )
    return (
        f"The replacement does not define '{qualname}'. It must define the same "
        "function in the same scope; replace_function does not rename or move "
        "one. Nothing was written."
    )


def _function_span(node, lines: list) -> tuple:
    """0-based half-open ``(start, end)`` line span covering decorators + body.

    Uses the AST's own end position. Scanning forward for the next same-indent
    ``def``/``class`` swept up everything in between — module constants and the
    next function's decorators — and deleted it.
    """
    start = node.lineno - 1
    if node.decorator_list:
        start = min(start, node.decorator_list[0].lineno - 1)
        # PEP 614 parenthesized decorators put the '@' on its own line, above
        # where the decorator expression starts.
        while start > 0 and lines[start - 1].lstrip().startswith("@"):
            start -= 1
    return start, node.end_lineno


#: Lines one ranged read returns at most.
MAX_READ_LINES = 400
#: Lines a past-the-end read is pointed at instead: the end of the file.
TAIL_LINES = 50


def _line_window(
    lines: list, start_line: Optional[int], end_line: Optional[int], max_chars: int
) -> Dict[str, Any]:
    """Lines *start_line*..*end_line* (1-based, inclusive), numbered like ``cat -n``.

    A *start_line* of 0 is the first line: counting from 0 is an easy slip.
    """
    total = len(lines)
    start = 1 if not start_line else start_line
    if start < 1:
        return {"error": "start_line is 1-based: the first line is 1."}
    if total == 0:
        return {"content": "", "start_line": 1, "end_line": 0, "total_lines": 0}
    if start > total:
        tail = max(1, total - TAIL_LINES + 1)
        return {
            "error": (
                f"start_line {start} is past the end: the file has {total} lines "
                f"(1-{total}). Use a start_line from 1 to {total}; for the last "
                f"{total - tail + 1} lines, start_line={tail}."
            ),
            "total_lines": total,
            "suggested_start_line": tail,
            # The error says exactly how to fix the call: a retry is a correction.
            "correctable": True,
        }
    end = total if end_line is None else min(end_line, total)
    if end < start:
        return {"error": f"end_line {end_line} is before start_line {start}."}
    end = min(end, start + MAX_READ_LINES - 1)
    out, size = [], 0
    for number in range(start, end + 1):
        line = f"{number:>6}\t{lines[number - 1]}\n"
        if out and size + len(line) > max_chars:
            end = number - 1
            break
        out.append(line)
        size += len(line)
    window = {
        "content": "".join(out),
        "start_line": start,
        "end_line": end,
        "total_lines": total,
    }
    if end < total:
        window["next_start_line"] = end + 1
        window["note"] = (
            f"Partial: lines {start}-{end} of {total}. Continue with "
            f"start_line={end + 1} if you need the rest."
        )
    return window


def _written_this_turn(host: Any, file_path: str) -> bool:
    """True when this turn wrote *file_path*: a read of it is a read-back."""
    evidence = getattr(host, "_completion_evidence", None)
    files = getattr(evidence, "files", None) or {}
    if not files:
        return False
    item = files.get(evidence.key(file_path))
    return item is not None and bool(item.written)


def _outlined_if_oversized(host: Any, result: Dict[str, Any]) -> Optional[Dict]:
    """A whole-file read too large for one tool result, as an outline plus its head.

    ``None`` when the result fits the host's tool-result cap, the host has no
    cap, or not even the first line fits; the caller's result stands then.
    """
    budget = getattr(host, "_truncation_budget", None)
    if not callable(budget):
        return None
    threshold, target = budget()
    if len(json.dumps(result, ensure_ascii=False, default=str)) <= threshold:
        return None
    # A file this turn wrote keeps the archived form: its pages prove a read-back.
    if _written_this_turn(host, result["file_path"]):
        return None
    content = result["content"]
    lines = content.splitlines()
    outline = render_outline(
        outline_entries(content, str(result.get("file_type") or "")), target // 3
    )
    base = {k: v for k, v in result.items() if k not in ("content", "symbols")}
    room = target - len(json.dumps(base, ensure_ascii=False)) - len(outline) - 600
    while room >= 200:
        window = _line_window(lines, 1, None, room)
        end = window["end_line"]
        shown = {
            **base,
            "outline": outline,
            **{k: v for k, v in window.items() if k != "note"},
            "note": (
                f"Too large for one result ({len(content):,} chars, {len(lines)} "
                f"lines): this is lines 1-{end}"
                + (
                    " and an outline of the whole file with line numbers"
                    if outline
                    else ""
                )
                + ". Read the part you need with start_line/end_line (up to "
                f"{MAX_READ_LINES} lines per call); search_file_content finds a name."
            ),
        }
        if len(json.dumps(shown, ensure_ascii=False, default=str)) <= target:
            return shown
        room //= 2
    return None


_PATH_VALIDATOR_HINT = "Set self.path_validator = <PathValidator instance>."
_PATH_VALIDATOR_DOC_ANCHOR = "docs/spec/file-io-tools-mixin.mdx#host-agent-contract"


def _require_path_validator(host: Any) -> Any:
    """Read ``host.path_validator``, raising loudly if never bound."""
    return require_host_attr(
        host,
        "path_validator",
        "FileIOToolsMixin",
        _PATH_VALIDATOR_HINT,
        _PATH_VALIDATOR_DOC_ANCHOR,
    )


def _missing_path_validator_write_error(
    host: Any, *, search_only: bool = False
) -> Dict[str, Any]:
    """Structured error for a write tool whose host never bound path_validator.

    Write tools report this instead of raising so a caller mid-loop gets a
    normal tool result to react to, using the same message shape as every
    other reporting path in this module.
    """
    return {
        "status": "error",
        "error": missing_host_attr_message(
            host,
            "path_validator",
            "FileSearchToolsMixin" if search_only else "FileIOToolsMixin",
            _PATH_VALIDATOR_HINT,
            _PATH_VALIDATOR_DOC_ANCHOR,
        ),
    }


class FileIOToolsMixin:
    """Mixin class providing file I/O tools.

    This class provides a collection of file I/O operations as tools that can be
    registered and used by agents. It includes reading, writing, editing, searching,
    and diffing capabilities for Python files.
    """

    def get_file_editing_system_prompt(self) -> str:
        """Tell the agent the edit tools exist and when to reach for them.

        Auto-discovered by ``Agent._get_mixin_prompts``. Static text, so it lands
        in the cacheable head of the prompt rather than the volatile tail.

        Measured on 30 corpus moments whose correct next action was an edit, with
        the target file already held: the shipped prompt named the shell seven
        times with worked recipes and ``edit_file`` not once, and the agent
        shelled out or re-read instead of editing on 23 of them. Adding this took
        working edits from 1 to 6. It does not close the gap — shell is still
        preferred about half the time (#3600) — but the omission was not
        deliberate and this is the largest single lever measured.
        """
        registry = getattr(self, "_tools_registry", {})
        # edit_file alone, not both: ChatAgent pops edit_python_file out of
        # every profile that registers this mixin, so requiring the pair would
        # silence the fragment everywhere it is supposed to apply.
        if "edit_file" not in registry:
            return ""
        python_clause = (
            ", or edit_python_file for .py when you want the edit syntax-checked"
            if "edit_python_file" in registry
            else ""
        )
        return (
            "==== CHANGING A FILE ====\n"
            "To change a file, call edit_file with the exact existing text as "
            f"old_content{python_clause}. It works on any text file — source, "
            "documentation, configuration.\n"
            "Do not shell out to sed, awk, python or a heredoc to rewrite a file: "
            "the edit tools validate the path, keep a backup and report what "
            "changed, and a shell rewrite does none of that.\n"
            "Read a file with read_file before you change it. The edit tools "
            "refuse a file you have not read this way — content you already "
            "hold from a search hit or a shell command does not count, and the "
            "file may have changed since."
        )

    def get_document_reading_system_prompt(self) -> str:
        """Read a few documents in full rather than through retrieved snippets.

        Auto-discovered by ``Agent._get_mixin_prompts``; static text, so it sits
        in the cacheable head of the prompt. Only rendered when the agent has
        both ways to read a document, since the rule is a choice between them.
        """
        registry = getattr(self, "_tools_registry", {})
        if "read_file" not in registry or "index_document" not in registry:
            return ""
        return (
            "==== READING DOCUMENTS ====\n"
            "To review, compare, reconcile, audit or summarise a few documents, "
            "read each one in full with read_file instead of indexing it — it "
            "returns the text of .docx, .pdf, .xlsx and .pptx files, in parts when long "
            "(continue at next_offset until it is null). Retrieved snippets miss "
            "what no query asked for, such as a date that differs between two "
            "documents. For these tasks this replaces the index-then-query "
            "rules; index and query only a large collection, or to look up one "
            "fact."
        )

    def register_file_io_tools(self) -> None:
        """Register all file I/O tools."""

        def target_of(args: Dict[str, Any]) -> Path:
            return _project_target_for(self, args)

        @file_tool(self)
        def read_file(
            file_path: str,
            offset: int = 0,
            limit: Optional[int] = None,
            start_line: Optional[int] = None,
            end_line: Optional[int] = None,
            raw: bool = False,
        ) -> Dict[str, Any]:
            """Read any file, analyzed by type.

            - Python (.py): syntax validation + functions/classes
            - Word (.docx), PDF, Excel (.xlsx), PowerPoint (.pptx): extracted
              text, in parts when long; continue at next_offset until it is null
            - HTML: the page's text, without markup
            - Other text files: raw content

            Read the part you need with start_line/end_line, e.g. the line a
            search reported.

            Args:
                file_path: Path to the file to read
                offset: Zero-based character offset for a bounded text page.
                limit: Page size in characters (1..8000 for text files); omitted preserves full analysis. With start_line: how many lines.
                start_line: First line to return (1-based); the result is line-numbered.
                end_line: Last line to return, inclusive (at most 400 lines per read).
                raw: True returns an HTML file's markup instead of its text.

            Returns:
                Dictionary with file content and type-specific metadata
            """
            file_path = str(target_of({"file_path": file_path}))
            path_validator = _require_path_validator(self)
            try:
                # Scope *and* secrets: being in an allowed directory never made
                # a private key safe to read into the conversation.
                is_allowed, reason = path_validator.validate_read(file_path)
                if not is_allowed:
                    return read_refusal(reason)

                if not os.path.exists(file_path):
                    return missing_file_error(file_path)
                if os.path.isdir(file_path):
                    return _directory_path_error(file_path)
                locked = locked_file_error(file_path)
                if locked:
                    return locked

                unreadable = index_only_error(file_path, self)
                if unreadable:
                    return unreadable
                is_document = document_type(file_path) is not None

                reads = file_read_record(self)
                seen = stamp_of(file_path)

                if start_line is not None or end_line is not None:
                    if offset:
                        return {
                            "status": "error",
                            "error": "offset counts characters and "
                            "start_line/end_line count lines: use one or the "
                            "other. To read lines, drop offset.",
                        }
                    if limit is not None and end_line is None:
                        # Beside a start line, a limit is a number of lines.
                        if isinstance(limit, bool) or not isinstance(limit, int):
                            return {
                                "status": "error",
                                "error": "limit must be a whole number of lines.",
                            }
                        if limit < 1:
                            return {
                                "status": "error",
                                "error": "limit must be 1 or more lines.",
                            }
                        end_line = max(start_line or 1, 1) + limit - 1
                    try:
                        if is_document:
                            text = cached_document_text(self, file_path)[0]
                        else:
                            text = read_text(file_path)[0]
                        lines = text.splitlines()
                    except UnicodeDecodeError:
                        return {
                            "status": "error",
                            "error": f"{file_path} is binary: it has no lines to read.",
                        }
                    except DocumentTooLong as e:
                        return too_long_error(self, file_path, e)
                    except (ImportError, ValueError) as e:
                        return {"status": "error", "error": str(e)}
                    page = _line_window(lines, start_line, end_line, read_budget(self))
                    if "error" in page:
                        return {"status": "error", **page}
                    reads.note(file_path, seen)
                    return {"status": "success", "file_path": file_path, **page}

                if is_document:
                    return with_small_limit_warning(
                        read_document(self, file_path, offset, limit), limit
                    )

                # The text is what a reader wants from a page; its markup is
                # several times the size. A file this turn wrote reads back as
                # written, and edits need the markup: neither is recorded here.
                if (
                    os.path.splitext(file_path)[1].lower() in HTML_PAGES
                    and not raw
                    and not _written_this_turn(self, file_path)
                ):
                    return with_small_limit_warning(
                        read_html_text(self, file_path, offset, limit), limit
                    )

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
                            **text_page_notes(page, os.path.getsize(file_path)),
                        },
                        limit,
                    )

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

                # Python file - add syntax validation and symbol extraction
                if ext == ".py":
                    result["file_type"] = "python"

                    try:
                        ast.parse(content)
                        result["is_valid"] = True
                        result["errors"] = []
                        is_valid = True
                    except SyntaxError as e:
                        result["is_valid"] = False
                        result["errors"] = [str(e)]
                        is_valid = False

                    # Extract symbols
                    if is_valid:
                        tree = ast.parse(content)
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

                # No extracted headers/code blocks/links: they repeat the content
                # and push a long document past the result truncation cap.
                elif ext in (".md", ".mdx"):
                    result["file_type"] = "markdown"

                # Other text files
                else:
                    result["file_type"] = ext[1:] if ext else "text"

                return _outlined_if_oversized(self, result) or result

            except PermissionError as e:
                return read_permission_error(file_path) or {
                    "status": "error",
                    "error": str(e),
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

        @tool(preflight=read_first_preflight(self, target_of, "overwriting"))
        def write_python_file(
            file_path: str,
            content: str,
            validate: bool = True,
            create_dirs: bool = True,
        ) -> Dict[str, Any]:
            """Write Python code to a file.

            Overwriting an existing file requires reading it with read_file first.

            Includes security guardrails: path validation, blocked directory enforcement,
            sensitive file protection, size limits, backup creation, and audit logging.

            Args:
                file_path: Path where to write the file
                content: Python code content
                validate: Whether to validate syntax before writing
                create_dirs: Whether to create parent directories

            Returns:
                Dictionary with write operation results
            """
            file_path = str(target_of({"file_path": file_path}))
            try:
                # Validate syntax if requested
                if validate:
                    try:
                        ast.parse(content)
                        validation = {"is_valid": True, "errors": []}
                    except SyntaxError as e:
                        validation = {"is_valid": False, "errors": [str(e)]}
                    if not validation["is_valid"]:
                        return {
                            "status": "error",
                            "error": "Invalid Python syntax",
                            "syntax_errors": validation.get("errors", []),
                        }

                content_size = len(content.encode("utf-8"))

                # Security: validate write access (path, blocklist, size).
                # Report missing setup instead of writing without a check.
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    return _missing_path_validator_write_error(self)

                is_allowed, reason = path_validator.validate_write(
                    str(file_path), content_size=content_size
                )
                if not is_allowed:
                    path_validator.audit_write(
                        "write", str(file_path), content_size, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                reads = file_read_record(self)
                refusal = reads.refusal(
                    file_path, "overwriting"
                ) or masked_secret_refusal(file_path, {"content": content})
                if refusal is not None:
                    path_validator.audit_write(
                        "write",
                        str(file_path),
                        content_size,
                        "denied",
                        refusal.get("error_type", "read_required"),
                    )
                    return refusal

                before_change(file_path, "write_python_file")
                # Backup existing file before overwrite
                backup_path = None
                if os.path.exists(file_path):
                    backup_path = path_validator.create_backup(str(file_path))

                # Create parent directories if needed
                if create_dirs and os.path.dirname(file_path):
                    os.makedirs(os.path.dirname(file_path), exist_ok=True)

                # Write the file
                with open(file_path, "w", encoding="utf-8", newline="") as f:
                    f.write(content)
                reads.note(file_path)

                # Audit successful write
                detail = f"backup={backup_path}" if backup_path else ""
                path_validator.audit_write(
                    "write", str(file_path), content_size, "success", detail
                )

                result = {
                    "status": "success",
                    "file_path": file_path,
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
                }
            except Exception as e:
                path_validator = getattr(self, "path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("write", file_path, 0, "error", str(e))
                return {"status": "error", "error": str(e)}

        @tool(preflight=read_first_preflight(self, target_of))
        def edit_python_file(
            file_path: str,
            old_content: str,
            new_content: str,
            backup: bool = True,
            dry_run: bool = False,
        ) -> Dict[str, Any]:
            """Edit a Python file by replacing content.

            The file must have been read with read_file first.

            Includes security guardrails: path validation, blocked directory enforcement,
            sensitive file protection, size limits, backup creation, and audit logging.

            old_content must match exactly one location. Zero or several matches
            are errors that carry the file's current content, so a retry does not
            need a separate read. Repeating an edit already applied this turn
            is refused.

            Args:
                file_path: Path to the file to edit
                old_content: Content to find and replace; must be unique in the file
                new_content: Text that replaces old_content only, not the whole file
                backup: Whether to create a backup
                dry_run: Whether to only simulate the edit

            Returns:
                Dictionary with edit operation results
            """
            file_path = str(target_of({"file_path": file_path}))
            try:
                # Security: validate write access.
                # Report missing setup instead of writing without a check.
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    return _missing_path_validator_write_error(self)

                # Check blocklist
                is_blocked, reason = path_validator.is_write_blocked(str(file_path))
                if is_blocked:
                    path_validator.audit_write(
                        "edit", str(file_path), 0, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                # Check allowlist
                if not path_validator.is_path_allowed(str(file_path)):
                    reason = (
                        f"Access denied: {file_path} is not in allowed paths."
                        f"{path_validator.scratch_hint(str(file_path))}"
                    )
                    path_validator.audit_write(
                        "edit", str(file_path), 0, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                # Enforce size limit on replacement content
                new_size = len(new_content.encode("utf-8"))
                from gaia.security import MAX_WRITE_SIZE_BYTES

                if new_size > MAX_WRITE_SIZE_BYTES:
                    reason = (
                        f"Edit blocked: replacement content "
                        f"({new_size / (1024 * 1024):.1f} MB) exceeds "
                        f"maximum allowed size "
                        f"({MAX_WRITE_SIZE_BYTES / (1024 * 1024):.0f} MB)"
                    )
                    path_validator.audit_write(
                        "edit", str(file_path), new_size, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                # Read current content
                if not os.path.exists(file_path):
                    return missing_file_error(file_path)
                if os.path.isdir(file_path):
                    return _directory_path_error(file_path)

                reads = file_read_record(self)
                refusal = (
                    reads.refusal(file_path)
                    or reads.repeat_refusal(
                        file_path, old_content, new_content, turn_of(self)
                    )
                    or masked_secret_refusal(
                        file_path,
                        {"old_content": old_content, "new_content": new_content},
                    )
                )
                if refusal is not None:
                    return refusal

                with open(file_path, "r", encoding="utf-8", newline="") as f:
                    current_content = f.read()

                modified_content, edit_error = apply_unique_replacement(
                    str(file_path), current_content, old_content, new_content
                )
                if edit_error is not None:
                    if path_validator is not None:
                        path_validator.audit_write(
                            "edit", str(file_path), 0, "denied", edit_error["error"]
                        )
                    return edit_error

                # Validate new content
                try:
                    ast.parse(modified_content)
                    validation = {"is_valid": True, "errors": []}
                except SyntaxError as e:
                    validation = {"is_valid": False, "errors": [str(e)]}
                if not validation["is_valid"]:
                    return {
                        "status": "error",
                        "error": "Edit would result in invalid Python syntax",
                        "syntax_errors": validation.get("errors", []),
                    }

                # Generate diff
                diff = "\n".join(
                    difflib.unified_diff(
                        current_content.splitlines(keepends=True),
                        modified_content.splitlines(keepends=True),
                        fromfile=file_path,
                        tofile=file_path,
                    )
                )

                if dry_run:
                    return {
                        "status": "success",
                        "dry_run": True,
                        "diff": diff,
                        "would_change": current_content != modified_content,
                    }

                # Create backup via path_validator
                backup_path = None
                if backup:
                    backup_path = path_validator.create_backup(str(file_path))

                before_change(file_path, "edit_python_file")
                # Write the modified content
                with open(file_path, "w", encoding="utf-8", newline="") as f:
                    f.write(modified_content)
                reads.note(file_path)
                reads.note_edit(file_path, old_content, new_content, turn_of(self))

                # Audit successful edit
                detail = (
                    f"replaced {len(old_content)} chars with "
                    f"{len(new_content)} chars"
                )
                if backup_path:
                    detail += f", backup={backup_path}"
                path_validator.audit_write(
                    "edit",
                    str(file_path),
                    len(modified_content),
                    "success",
                    detail,
                )

                impact = edit_impact(Path(file_path), current_content, modified_content)
                return {
                    "status": "success",
                    "file_path": file_path,
                    **({"impact": impact} if impact else {}),
                    "diff": diff,
                    "backup_created": backup_path is not None,
                    "backup_path": backup_path,
                }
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
                }
            except Exception as e:
                path_validator = getattr(self, "path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("edit", file_path, 0, "error", str(e))
                return {"status": "error", "error": str(e)}

        @tool
        def search_code(
            directory: str = ".",
            pattern: str = "",
            file_extension: str = ".py",
            max_results: int = 100,
        ) -> Dict[str, Any]:
            """Search for patterns in code files.

            Args:
                directory: Directory to search in
                pattern: Pattern to search for
                file_extension: File extension to filter
                max_results: Maximum number of results

            Returns:
                Dictionary with search results
            """
            path_validator = _require_path_validator(self)
            directory = str(_workspace_target(self, directory))
            try:
                is_allowed, reason = path_validator.validate_read(directory)
                if not is_allowed:
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                results = []
                files_searched = 0
                files_with_matches = 0

                for root, _, files in os.walk(directory):
                    for file in files:
                        if not file.endswith(file_extension):
                            continue

                        file_path = os.path.join(root, file)
                        # A link out of the folder, or a secret in it, is not grepped.
                        if not readable_entry(self, file_path):
                            continue
                        files_searched += 1

                        try:
                            content = read_text(file_path)[0]

                            if pattern in content:
                                files_with_matches += 1
                                # Find line numbers with matches
                                matches = []
                                for i, line in enumerate(content.splitlines(), 1):
                                    at = line.find(pattern)
                                    if at != -1:
                                        matches.append(
                                            {
                                                "line": i,
                                                "content": match_excerpt(
                                                    line, at, at + len(pattern)
                                                ),
                                            }
                                        )

                                results.append(
                                    {
                                        "file": os.path.relpath(file_path, directory),
                                        "matches": matches[
                                            :10
                                        ],  # Limit matches per file
                                    }
                                )

                                if len(results) >= max_results:
                                    break
                        except (OSError, UnicodeDecodeError) as e:
                            logger.warning("search_code skipped %s: %s", file_path, e)
                            continue

                    if len(results) >= max_results:
                        break

                return {
                    "status": "success",
                    "pattern": pattern,
                    "directory": directory,
                    "files_searched": files_searched,
                    "files_with_matches": files_with_matches,
                    "results": results,
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

        @tool
        def generate_diff(
            file_path: str, new_content: str, context_lines: int = 3
        ) -> Dict[str, Any]:
            """Generate a unified diff for a file.

            Args:
                file_path: Path to the original file
                new_content: New content to compare
                context_lines: Number of context lines in diff

            Both sides are compared with LF line endings, so a change that
            only converts CRLF to LF (or back) reports ``has_changes: False``
            even though writing ``new_content`` would change the file's bytes.

            Returns:
                Dictionary with diff information
            """
            path_validator = _require_path_validator(self)
            file_path = str(target_of({"file_path": file_path}))
            try:
                # A diff prints the original file, so it is a read.
                is_allowed, reason = path_validator.validate_read(file_path)
                if not is_allowed:
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                # Read original content. A diff is a preview, not a write round
                # trip, so both sides are compared with LF endings: otherwise a
                # CRLF file diffed against the model's LF text shows every line
                # as changed.
                if os.path.exists(file_path):
                    with open(file_path, "r", encoding="utf-8") as f:
                        original_content = f.read()
                else:
                    original_content = ""
                new_content = new_content.replace("\r\n", "\n")

                # Generate unified diff
                diff = list(
                    difflib.unified_diff(
                        original_content.splitlines(keepends=True),
                        new_content.splitlines(keepends=True),
                        fromfile=file_path,
                        tofile=file_path,
                        n=context_lines,
                    )
                )

                # Count changes
                additions = sum(
                    1
                    for line in diff
                    if line.startswith("+") and not line.startswith("+++")
                )
                deletions = sum(
                    1
                    for line in diff
                    if line.startswith("-") and not line.startswith("---")
                )

                return {
                    "status": "success",
                    "file_path": file_path,
                    "diff": "".join(diff),
                    "additions": additions,
                    "deletions": deletions,
                    "has_changes": bool(diff),
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

        @tool(
            preflight=read_first_preflight(self, target_of, "overwriting"),
            draft_argument="content",
            draft_target=target_of,
        )
        def write_markdown_file(
            file_path: str, content: str, create_dirs: bool = True
        ) -> Dict[str, Any]:
            """Write content to a markdown file.

            Overwriting an existing file requires reading it with read_file first.

            Includes security guardrails: path validation, blocked directory enforcement,
            sensitive file protection, size limits, backup creation, and audit logging.

            Args:
                file_path: Path where to write the file
                content: Markdown content
                create_dirs: Whether to create parent directories

            Returns:
                Dictionary with write operation results
            """
            file_path = str(target_of({"file_path": file_path}))
            try:
                content_size = len(content.encode("utf-8"))

                # Security: validate write access (path, blocklist, size).
                # Report missing setup instead of writing without a check.
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    return _missing_path_validator_write_error(self)

                is_allowed, reason = path_validator.validate_write(
                    str(file_path), content_size=content_size
                )
                if not is_allowed:
                    path_validator.audit_write(
                        "write", str(file_path), content_size, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                reads = file_read_record(self)
                refusal = reads.refusal(
                    file_path, "overwriting"
                ) or masked_secret_refusal(file_path, {"content": content})
                if refusal is not None:
                    path_validator.audit_write(
                        "write",
                        str(file_path),
                        content_size,
                        "denied",
                        refusal.get("error_type", "read_required"),
                    )
                    return refusal

                before_change(file_path, "write_markdown_file")
                # Backup existing file before overwrite
                backup_path = None
                if os.path.exists(file_path):
                    backup_path = path_validator.create_backup(str(file_path))

                # Create parent directories if needed
                if create_dirs:
                    dir_name = os.path.dirname(file_path)
                    if dir_name:
                        os.makedirs(dir_name, exist_ok=True)

                # Write the file
                with open(file_path, "w", encoding="utf-8", newline="") as f:
                    f.write(content)
                reads.note(file_path)

                # Audit successful write
                detail = f"backup={backup_path}" if backup_path else ""
                path_validator.audit_write(
                    "write", str(file_path), content_size, "success", detail
                )

                result = {
                    "status": "success",
                    "file_path": file_path,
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
                }
            except Exception as e:
                path_validator = getattr(self, "path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("write", file_path, 0, "error", str(e))
                return {"status": "error", "error": str(e)}

        FileIOToolsMixin.register_file_changes(self, search_only=False)
        FileIOToolsMixin._register_source_updates(self, target_of)

    @staticmethod
    def register_file_changes(host: Any, *, search_only: bool) -> None:
        """Share validation, approvals, backups and edits with File Search."""
        # File I/O also offers a dedicated Python editor. Keep its choices
        # when File Search joins the same agent later.
        if (
            search_only
            and current_owner(host, "read_file") == __name__
            and current_owner(host, "write_file")
            == current_owner(host, "edit_file")
            == __name__
        ):
            return

        def target_of(args: Dict[str, Any]) -> Path:
            return _project_target_for(host, args)

        # Preserve File Search's operation names on errors and edit results.
        write_error = {"operation": "write_file"} if search_only else {}
        edit_fields = {"operation": "edit_file"} if search_only else {}

        @file_tool(
            host,
            preflight=read_first_preflight(host, target_of, "overwriting"),
            atomic=search_only,
            draft_argument=None if search_only else "content",
            draft_target=None if search_only else target_of,
        )
        def write_file(
            file_path: str,
            content: str,
            create_dirs: bool = True,
            project_dir: Optional[str] = None,
        ) -> Dict[str, Any]:
            """Create a text file, or replace one wholesale, without validation.

            Any text file — .md, .py, .yml, .go, .json. Prefer edit_file to
            change PART of an existing file; this replaces the whole thing.
            When available, write_python_file refuses invalid Python.
            Overwriting an existing file requires reading it with read_file first.

            Args:
                file_path: Path where to write the file.
                content: Content to write to the file.
                create_dirs: Create missing parent directories.
                project_dir: Project root for resolving a relative file_path.

            Returns:
                Status, the resolved path, size, and any backup made.
            """
            try:
                path = _resolve_target(file_path, project_dir, _workspace_default(host))
                content_size = len(content.encode("utf-8"))

                # Security: validate write access.
                # Report missing setup instead of writing without a check.
                path_validator = path_validator_of(host)
                if path_validator is None:
                    return {
                        **write_error,
                        **NOT_EXECUTED,
                        **_missing_path_validator_write_error(
                            host, search_only=search_only
                        ),
                    }

                is_allowed, reason = path_validator.validate_write(
                    str(path), content_size=content_size
                )
                if not is_allowed:
                    path_validator.audit_write(
                        "write", str(path), content_size, "denied", reason
                    )
                    return {
                        **write_error,
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": reason,
                    }

                reads = file_read_record(host)
                refusal = reads.refusal(path, "overwriting") or masked_secret_refusal(
                    path, {"content": content}
                )
                if refusal is not None:
                    path_validator.audit_write(
                        "write",
                        str(path),
                        content_size,
                        "denied",
                        refusal.get("error_type", "read_required"),
                    )
                    return {**write_error, **refusal}

                before_change(path, "write_file")
                # Backup existing file before overwrite
                backup_path = None
                if path.exists():
                    backup_path = path_validator.create_backup(str(path))

                # Create parent directories if requested
                if create_dirs and not path.parent.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)

                # Write content to file
                write_exact(path, content)
                reads.note(path)

                console = getattr(host, "console", None)
                if content.strip():
                    display_error = _show_after_write(
                        console,
                        lambda c: c.print_prompt(
                            content, title=f"✏️ write_file → {path}"
                        ),
                    )
                else:
                    display_error = _show_after_write(
                        console,
                        lambda c: c.print_info(
                            f"write_file: {path} was created but no content was written."
                        ),
                    )

                # Audit successful write
                detail = ""
                if backup_path:
                    detail = f"backup={backup_path}"
                path_validator.audit_write(
                    "write", str(path), content_size, "success", detail
                )

                result = {
                    "status": "success",
                    "file_path": str(path),
                    "size_bytes": content_size,
                    "file_type": path.suffix[1:] if path.suffix else "unknown",
                }
                if search_only:
                    result.update(
                        bytes_written=content_size, line_count=len(content.splitlines())
                    )
                syntax_error = _python_syntax_error(path, content)
                if syntax_error:
                    result["syntax_error"] = syntax_error
                if backup_path:
                    result["backup_path"] = backup_path
                if display_error:
                    result["display_error"] = display_error
                return result
            except BackupError as e:
                # Nothing was written, so this must not enter the agent's
                # memory as a durable 'writing here fails' lesson.
                path_validator = path_validator_of(host)
                if path_validator is not None:
                    path_validator.audit_write("write", file_path, 0, "denied", str(e))
                return {
                    **write_error,
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": str(e),
                }
            except Exception as e:
                path_validator = path_validator_of(host)
                if path_validator is not None:
                    path_validator.audit_write("write", file_path, 0, "error", str(e))
                return {**write_error, "status": "error", "error": str(e)}

        @file_tool(
            host, preflight=read_first_preflight(host, target_of), atomic=search_only
        )
        def edit_file(
            file_path: str,
            old_content: str,
            new_content: str,
            project_dir: Optional[str] = None,
        ) -> Dict[str, Any]:
            """Change part of a text file in place, without rewriting the rest.

            The default way to edit any text file — .md, .py, .yml, .go, .json
            — ahead of rewriting it with write_file or shelling out to sed.
            Requires a prior read_file. When available, edit_python_file
            refuses a syntax-breaking edit. old_content must match exactly one
            location; zero or several matches return the current content,
            so a retry needs no re-read. Repeating an edit already applied
            this turn is refused.

            Args:
                file_path: Path to the file to edit.
                old_content: Exact text to replace; must be unique in the file.
                new_content: Only the text that replaces old_content, never
                    the whole file; for that, use write_file.
                project_dir: Project root for resolving a relative file_path.
            """
            try:
                path = _resolve_target(file_path, project_dir, _workspace_default(host))

                # Security: validate write access.
                # Report missing setup instead of writing without a check.
                path_validator = path_validator_of(host)
                if path_validator is None:
                    return {
                        **edit_fields,
                        **NOT_EXECUTED,
                        **_missing_path_validator_write_error(
                            host, search_only=search_only
                        ),
                    }

                # Check blocklist (no overwrite prompt needed for edit)
                is_blocked, reason = path_validator.is_write_blocked(str(path))
                if is_blocked:
                    path_validator.audit_write("edit", str(path), 0, "denied", reason)
                    return {
                        **edit_fields,
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": reason,
                    }

                # Check allowlist
                if not path_validator.is_path_allowed(str(path)):
                    reason = (
                        f"Access denied: {path} is not in allowed paths."
                        f"{path_validator.scratch_hint(str(path))}"
                    )
                    path_validator.audit_write("edit", str(path), 0, "denied", reason)
                    return {
                        **edit_fields,
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": reason,
                    }

                # Enforce MAX_WRITE_SIZE_BYTES on the replacement content.
                # Previously this path only ran is_path_allowed + is_write_blocked,
                # so a model could push a 50 MB `new_content` via edit_file even
                # though the same payload via write_file is blocked.
                new_size = len(new_content.encode("utf-8"))
                from gaia.security import MAX_WRITE_SIZE_BYTES

                if new_size > MAX_WRITE_SIZE_BYTES:
                    reason = (
                        f"Edit blocked: replacement content "
                        f"({new_size / (1024 * 1024):.1f} MB) exceeds "
                        f"maximum allowed size "
                        f"({MAX_WRITE_SIZE_BYTES / (1024 * 1024):.0f} MB)"
                    )
                    path_validator.audit_write(
                        "edit", str(path), new_size, "denied", reason
                    )
                    return {
                        **edit_fields,
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": reason,
                    }

                if not path.exists():
                    return {**edit_fields, **missing_file_error(file_path)}

                reads = file_read_record(host)
                refusal = (
                    reads.refusal(path)
                    or reads.repeat_refusal(
                        path, old_content, new_content, turn_of(host)
                    )
                    or masked_secret_refusal(
                        path, {"old_content": old_content, "new_content": new_content}
                    )
                )
                if refusal is not None:
                    return {**edit_fields, **refusal}

                # Read current content
                current_content = read_exact(path)

                updated_content, edit_error = apply_unique_replacement(
                    str(path), current_content, old_content, new_content
                )
                if edit_error is not None:
                    path_validator.audit_write(
                        "edit", str(path), 0, "denied", edit_error["error"]
                    )
                    return {**edit_fields, **edit_error}

                # Search-only hosts have no separate syntax-checked edit_python_file.
                # Keep their guard, but allow repairs to an already broken file.
                if search_only and path.suffix.lower() == ".py":
                    if _python_compile_error(current_content, str(path)) is None:
                        problem = _python_compile_error(updated_content, str(path))
                        if problem is not None:
                            return {
                                **NOT_EXECUTED,
                                "status": "error",
                                "error": (
                                    f"Edit refused: it would leave {path} with invalid "
                                    f"Python syntax ({problem}). The file is unchanged "
                                    "— fix the replacement text and retry."
                                ),
                                "syntax_errors": [problem],
                                "file_path": str(path),
                                **edit_fields,
                            }

                # Backup before editing
                backup_path = path_validator.create_backup(str(path))

                # Generate diff before writing. keepends lets a line-ending-only
                # change still diff; stripping it terminates each line once.
                diff = "\n".join(
                    line.rstrip("\r\n")
                    for line in difflib.unified_diff(
                        current_content.splitlines(keepends=True),
                        updated_content.splitlines(keepends=True),
                        fromfile=f"a/{os.path.basename(str(path))}",
                        tofile=f"b/{os.path.basename(str(path))}",
                        lineterm="",
                    )
                )

                before_change(path, "edit_file")
                # Write updated content
                write_exact(path, updated_content)
                reads.note(path)
                reads.note_edit(path, old_content, new_content, turn_of(host))

                console = getattr(host, "console", None)
                if diff.strip():
                    display_error = _show_after_write(
                        console,
                        lambda c: c.print_diff(diff, os.path.basename(str(path))),
                    )
                else:
                    display_error = _show_after_write(
                        console,
                        lambda c: c.print_info(
                            f"edit_file: No changes were made to {path}"
                        ),
                    )

                # Audit successful edit
                detail = (
                    f"replaced {len(old_content)} chars with {len(new_content)} chars"
                )
                if backup_path:
                    detail += f", backup={backup_path}"
                path_validator.audit_write(
                    "edit",
                    str(path),
                    len(updated_content.encode("utf-8")),
                    "success",
                    detail,
                )

                impact = edit_impact(path, current_content, updated_content)
                result = {
                    **edit_fields,
                    "status": "success",
                    "file_path": str(path),
                    # Ahead of the diff, so a truncated result still carries it.
                    **({"impact": impact} if impact else {}),
                    "old_size": len(current_content),
                    "new_size": len(updated_content),
                    "file_type": path.suffix[1:] if path.suffix else "unknown",
                    **(
                        {"syntax_error": syntax_error}
                        if (syntax_error := _python_syntax_error(path, updated_content))
                        else {}
                    ),
                    **after_excerpt(current_content, updated_content),
                    "diff": diff,
                }
                if backup_path:
                    result["backup_path"] = backup_path
                if display_error:
                    result["display_error"] = display_error
                return result
            except BackupError as e:
                # Nothing was written, so this must not enter the agent's
                # memory as a durable 'writing here fails' lesson.
                path_validator = path_validator_of(host)
                if path_validator is not None:
                    path_validator.audit_write("edit", file_path, 0, "denied", str(e))
                return {
                    **edit_fields,
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": str(e),
                }
            except Exception as e:
                path_validator = path_validator_of(host)
                if path_validator is not None:
                    path_validator.audit_write("edit", file_path, 0, "error", str(e))
                return {**edit_fields, "status": "error", "error": str(e)}

    def _register_source_updates(
        self, target_of: Callable[[Dict[str, Any]], Path]
    ) -> None:
        def _workspace_gaia_md_target(args: Dict[str, Any]) -> Path:
            return _workspace_target(self, args.get("project_root", ".")) / "GAIA.md"

        @tool(
            preflight=read_first_preflight(
                self, _workspace_gaia_md_target, "overwriting"
            )
        )
        def update_gaia_md(
            project_root: str = ".",
            project_name: str = None,
            description: str = None,
            structure: Dict[str, Any] = None,
            instructions: str = None,
        ) -> Dict[str, Any]:
            """Create or update GAIA.md file for project context.

            Updating an existing GAIA.md requires reading it with read_file first.

            Args:
                project_root: Root directory of the project
                project_name: Name of the project
                description: Project description
                structure: Project structure dictionary
                instructions: Special instructions for GAIA

            Returns:
                Dictionary with update results
            """
            # Report missing setup instead of writing without a check.
            path_validator = getattr(self, "path_validator", None)
            if path_validator is None:
                return _missing_path_validator_write_error(self)
            gaia_path = "GAIA.md"
            try:
                from datetime import datetime

                gaia_path = str(_workspace_target(self, project_root) / "GAIA.md")

                # Start building content
                content = "# GAIA.md\n\n"
                content += "This file provides guidance to the GAIA agent when working with code in this project.\n\n"

                if project_name:
                    content += f"## Project: {project_name}\n\n"

                if description:
                    content += f"## Description\n{description}\n\n"

                content += f"**Last Updated:** {datetime.now().isoformat()}\n\n"

                if structure:
                    content += "## Project Structure\n```\n"

                    def format_structure(struct, indent=""):
                        result = ""
                        if isinstance(struct, dict):
                            for key, value in struct.items():
                                if isinstance(value, dict):
                                    result += f"{indent}{key}\n"
                                    result += format_structure(value, indent + "  ")
                                else:
                                    result += f"{indent}{key} - {value}\n"
                        return result

                    content += format_structure(structure)
                    content += "```\n\n"

                if instructions:
                    content += f"## Special Instructions\n{instructions}\n\n"

                # Add default sections
                content += "## Development Guidelines\n"
                content += "- Follow PEP 8 style guidelines\n"
                content += "- Add docstrings to all functions and classes\n"
                content += "- Include type hints where appropriate\n"
                content += "- Write unit tests for new functionality\n\n"

                content += "## Code Quality\n"
                content += "- All code should pass pylint checks\n"
                content += "- Use Black formatter for consistent style\n"
                content += "- Ensure proper error handling\n\n"

                content_size = len(content.encode("utf-8"))
                is_allowed, reason = path_validator.validate_write(
                    gaia_path, content_size=content_size
                )
                if not is_allowed:
                    path_validator.audit_write(
                        "write", gaia_path, content_size, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                reads = file_read_record(self)
                refusal = reads.refusal(
                    gaia_path, "overwriting"
                ) or masked_secret_refusal(gaia_path, {"content": content})
                if refusal is not None:
                    path_validator.audit_write(
                        "write",
                        gaia_path,
                        content_size,
                        "denied",
                        refusal.get("error_type", "read_required"),
                    )
                    return refusal

                before_change(gaia_path, "update_gaia_md")
                # Check existence BEFORE writing for accurate created/updated msg
                is_new_file = not os.path.exists(gaia_path)
                backup_path = (
                    None if is_new_file else path_validator.create_backup(gaia_path)
                )

                with open(gaia_path, "w", encoding="utf-8", newline="") as f:
                    f.write(content)
                reads.note(gaia_path)

                path_validator.audit_write(
                    "write",
                    gaia_path,
                    content_size,
                    "success",
                    f"backup={backup_path}" if backup_path else "",
                )
                result = {
                    "status": "success",
                    "file_path": gaia_path,
                    "created": is_new_file,
                    "message": f"GAIA.md {'created' if is_new_file else 'updated'} at {gaia_path}",
                }
                if backup_path:
                    result["backup_path"] = backup_path
                return result
            except BackupError as e:
                # Nothing was written, so this must not become a durable lesson.
                path_validator.audit_write("write", gaia_path, 0, "denied", str(e))
                return {**NOT_EXECUTED, "status": "error", "error": str(e)}
            except Exception as e:
                path_validator.audit_write("write", gaia_path, 0, "error", str(e))
                return {"status": "error", "error": str(e)}

        @tool(preflight=read_first_preflight(self, target_of))
        def replace_function(
            file_path: str,
            function_name: str,
            new_implementation: str,
            backup: bool = True,
        ) -> Dict[str, Any]:
            """Replace one function definition in a Python file.

            Replaces the definition and its decorators, leaving the code around
            it untouched. The file must have been read with read_file first.

            Includes security guardrails: path validation, blocked directory enforcement,
            sensitive file protection, size limits, backup creation, and audit logging.

            Args:
                file_path: Path to the Python file
                function_name: Module-level name, or 'Class.method' for a nested one
                new_implementation: Complete new definition — include any decorator
                    it keeps, and match the indentation of the one it replaces
                backup: Whether to create backup

            Returns:
                Dictionary with replacement result
            """
            file_path = str(target_of({"file_path": file_path}))
            try:
                # Security: validate write access.
                # Report missing setup instead of writing without a check.
                path_validator = getattr(self, "path_validator", None)
                if path_validator is None:
                    return _missing_path_validator_write_error(self)

                # Check blocklist
                is_blocked, reason = path_validator.is_write_blocked(str(file_path))
                if is_blocked:
                    path_validator.audit_write(
                        "edit", str(file_path), 0, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                # Check allowlist
                if not path_validator.is_path_allowed(str(file_path)):
                    reason = (
                        f"Access denied: {file_path} is not in allowed paths."
                        f"{path_validator.scratch_hint(str(file_path))}"
                    )
                    path_validator.audit_write(
                        "edit", str(file_path), 0, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                # Enforce size limit on replacement content
                new_size = len(new_implementation.encode("utf-8"))
                from gaia.security import MAX_WRITE_SIZE_BYTES

                if new_size > MAX_WRITE_SIZE_BYTES:
                    reason = (
                        f"Edit blocked: replacement content "
                        f"({new_size / (1024 * 1024):.1f} MB) exceeds "
                        f"maximum allowed size "
                        f"({MAX_WRITE_SIZE_BYTES / (1024 * 1024):.0f} MB)"
                    )
                    path_validator.audit_write(
                        "edit", str(file_path), new_size, "denied", reason
                    )
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                if not os.path.exists(file_path):
                    return missing_file_error(file_path)
                if os.path.isdir(file_path):
                    return _directory_path_error(file_path)

                reads = file_read_record(self)
                refusal = reads.refusal(file_path) or masked_secret_refusal(
                    file_path, {"new_implementation": new_implementation}
                )
                if refusal is not None:
                    path_validator.audit_write(
                        "edit",
                        str(file_path),
                        new_size,
                        "denied",
                        refusal.get("error_type", "read_required"),
                    )
                    return refusal

                with open(file_path, "r", encoding="utf-8", newline="") as f:
                    content = f.read()

                # Parse the file to find the function
                try:
                    tree = ast.parse(content)
                except SyntaxError as e:
                    return {"status": "error", "error": f"File has syntax errors: {e}"}

                try:
                    function_node = _resolve_function_node(tree, function_name)
                except FunctionLookupError as e:
                    return {"status": "error", "error": str(e)}

                lines = content.splitlines(keepends=True)
                start_line, end_line = _function_span(function_node, lines)

                # Create backup via path_validator
                backup_path = None
                if backup:
                    backup_path = path_validator.create_backup(str(file_path))

                # Replace the function
                # The replacement always arrives LF-terminated. Splicing it into a
                # CRLF file unchanged would leave that file carrying both endings, so
                # it is converted to whatever the file already uses.
                replacement = _match_newlines(
                    new_implementation.replace("\r\n", "\n").rstrip("\n") + "\n",
                    content,
                )
                new_lines = lines[:start_line] + [replacement] + lines[end_line:]
                modified_content = "".join(new_lines)

                # Validate new content
                try:
                    ast.parse(modified_content)
                    validation = {"is_valid": True, "errors": []}
                except SyntaxError as e:
                    validation = {"is_valid": False, "errors": [str(e)]}
                if not validation["is_valid"]:
                    return {
                        "status": "error",
                        "error": "Replacement would result in invalid syntax",
                        "syntax_errors": validation.get("errors", []),
                    }

                # Parsing clean is not the same as landing in the right scope.
                try:
                    new_tree = ast.parse(modified_content)
                except SyntaxError as e:
                    return {
                        "status": "error",
                        "error": "Replacement would result in invalid syntax",
                        "syntax_errors": [str(e)],
                    }
                misplaced = _misplaced_target(new_tree, function_name.strip())
                if misplaced:
                    return {"status": "error", "error": misplaced}

                before_change(file_path, "replace_function")
                # Write the modified content
                with open(file_path, "w", encoding="utf-8", newline="") as f:
                    f.write(modified_content)
                reads.note(file_path)

                # Generate diff
                diff = "\n".join(
                    difflib.unified_diff(
                        content.splitlines(keepends=True),
                        modified_content.splitlines(keepends=True),
                        fromfile=file_path,
                        tofile=file_path,
                    )
                )

                # Audit successful edit
                detail = f"replaced function '{function_name}'"
                if backup_path:
                    detail += f", backup={backup_path}"
                path_validator.audit_write(
                    "edit",
                    str(file_path),
                    len(modified_content),
                    "success",
                    detail,
                )

                impact = edit_impact(Path(file_path), content, modified_content)
                return {
                    "status": "success",
                    "file_path": file_path,
                    "function_replaced": function_name,
                    **({"impact": impact} if impact else {}),
                    "backup_path": backup_path if backup else None,
                    "diff": diff,
                }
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
                }
            except Exception as e:
                path_validator = getattr(self, "path_validator", None)
                if path_validator is not None:
                    path_validator.audit_write("edit", file_path, 0, "error", str(e))
                return {"status": "error", "error": str(e)}

        # Return the list of registered tools for tracking
        return [
            "read_file",
            "write_python_file",
            "edit_python_file",
            "search_code",
            "generate_diff",
            "write_markdown_file",
            "update_gaia_md",
            "replace_function",
        ]
