# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Documentation Code Example Validator

Scans all .mdx and .md files in docs/, extracts fenced code blocks,
and validates them:
  - Python blocks: checked with compile() for syntax errors
  - Import statements: optionally verified for module existence

Usage:
    python util/check_doc_code.py                    # Check all code blocks
    python util/check_doc_code.py --check-imports    # Also verify imports resolve
    python util/check_doc_code.py --strict-imports   # Fail on unresolved imports
    python util/check_doc_code.py --verbose          # Show all blocks checked
    python util/check_doc_code.py --lang python      # Only check Python blocks
"""

import argparse
import ast
import importlib.machinery
import os
import re
import sys
import textwrap
from pathlib import Path
from typing import List, NamedTuple, Optional, Sequence

# Matches opening code fence: ```lang title="..." or ```lang
FENCE_OPEN_RE = re.compile(
    r"^\s*```(?P<lang>\w[\w+-]*)(?:\s+title=[\"'](?P<title>[^\"']*)[\"'])?"
    r"(?:\s+.*)?$"
)
FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")

PYTHON_LANGS = {"python", "py", "python3"}
IMPORT_LINE_RE = re.compile(
    r"^\s*(?:from\s+([\w][\w.]*)\s+import\b|import\s+(.+))"
)
SKIP_LANGS = {
    "mermaid", "json", "yaml", "yml", "toml", "xml", "csv",
    "text", "txt", "md", "markdown", "mdx", "sql", "graphql",
    "diff", "ini", "conf", "cfg", "env", "properties",
}

# Directories whose code blocks are design-doc pseudo-code, not runnable examples
PSEUDO_CODE_DIRS = {"docs/spec", "docs/plans", "docs\\spec", "docs\\plans"}

# Common third-party modules that may not be installed in a lightweight check.
_KNOWN_MODULES = {
    "os", "sys", "re", "json", "time", "datetime", "pathlib", "typing",
    "collections", "functools", "itertools", "subprocess", "asyncio",
    "argparse", "logging", "unittest", "io", "math", "hashlib", "uuid",
    "shutil", "tempfile", "textwrap", "contextlib", "abc", "dataclasses",
    "enum", "copy", "glob", "signal", "threading", "multiprocessing",
    "socket", "http", "urllib", "importlib", "inspect", "traceback",
    "warnings", "pprint", "struct", "base64", "hmac", "secrets",
    "csv", "sqlite3", "xml", "html", "email", "mimetypes",
    "requests", "flask", "django", "fastapi", "uvicorn", "starlette",
    "numpy", "pandas", "scipy", "matplotlib", "sklearn", "torch",
    "openai", "anthropic", "httpx", "pydantic", "pytest", "rich",
    "click", "typer", "jinja2", "yaml", "toml", "dotenv",
    "PIL", "cv2", "transformers", "huggingface_hub",
    "docker", "redis", "celery", "boto3", "aiohttp", "websockets",
    "blender", "bpy", "mcp", "watchdog",
}

# These names are intentionally created by following the examples, not installed
# packages in the documentation-check environment.
_DOCUMENTATION_EXAMPLE_MODULES = {
    "gaia_agent_hello",
    "gaia_agent_hello_world",
    "my_agent",
    "my_package",
    "step4_with_mixins",
}


class CodeBlock(NamedTuple):
    file: str
    line: int
    lang: str
    source: str
    title: Optional[str]


class CodeResult(NamedTuple):
    file: str
    line: int
    lang: str
    status: str  # "ok", "error", "warning", "skipped"
    detail: str
    title: Optional[str]


def find_doc_files(repo_root: str) -> List[Path]:
    """Find all documentation files to scan for code blocks."""
    files = []
    docs_dir = Path(repo_root) / "docs"
    if docs_dir.exists():
        for ext in ("*.mdx", "*.md"):
            files.extend(docs_dir.rglob(ext))
    return sorted(files)


def extract_code_blocks(filepath: Path, repo_root: Path) -> List[CodeBlock]:
    """Extract all fenced code blocks from a documentation file."""
    blocks: List[CodeBlock] = []
    try:
        content = filepath.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"warning: could not read {filepath}: {e}", file=sys.stderr)
        return blocks

    lines = content.splitlines()
    rel_path = str(filepath.relative_to(repo_root))
    i = 0
    while i < len(lines):
        match = FENCE_OPEN_RE.match(lines[i])
        if match:
            lang = match.group("lang")
            title = match.group("title")
            fence_start = i + 1  # 1-based
            source_lines: List[str] = []
            i += 1
            while i < len(lines):
                if FENCE_CLOSE_RE.match(lines[i]):
                    break
                source_lines.append(lines[i])
                i += 1
            blocks.append(
                CodeBlock(
                    file=rel_path,
                    line=fence_start,
                    lang=lang.lower(),
                    source="\n".join(source_lines),
                    title=title,
                )
            )
        i += 1
    return blocks


def _is_pseudo_code(source: str) -> bool:
    """Detect blocks that are pseudo-code, signatures, or flow diagrams — not runnable."""
    stripped = source.strip()
    if not stripped:
        return False

    # Arrow notation (→) used in flow diagrams / type mappings
    if "\u2192" in stripped:
        return True

    # Non-Python markers: angle-bracket placeholders, TOML headers
    if re.search(r"<\w+[^>]*>", stripped) and "f'" not in stripped and 'f"' not in stripped:
        return True
    if re.search(r"^\[[\w.\-\"' ]+\]", stripped, re.MULTILINE):
        return True

    # Non-annotation arrow: "str -> string", not "def f() -> str:"
    if re.search(r"^(?!\s*(def |async def )).*\w\s*->\s*\S", stripped, re.MULTILINE):
        if "def " not in stripped:
            return True

    # Bare function signature without `def` — e.g. "generate_image(prompt: str) -> dict"
    if re.match(r"^\w+\(", stripped) and "->" in stripped and "def " not in stripped:
        return True

    lines = [ln for ln in stripped.splitlines() if ln.strip()]

    # Function/method signature stubs: only def/async-def/decorator/@/comment/param lines
    # Must have balanced parens to be a valid signature block
    if lines and all(_is_signature_or_param_line(ln) for ln in lines):
        joined = " ".join(ln.strip() for ln in lines)
        if joined.count("(") == joined.count(")"):
            return True

    # Multi-line function signature ending with ) -> Type: but no body after
    if _is_signature_only_block(stripped):
        return True

    # Class stub with no real body (only comments or # ... placeholders)
    if re.match(r"^class\s+\w+", stripped):
        body_lines = [
            ln for ln in lines[1:]
            if ln.strip() and not ln.strip().startswith("#")
        ]
        if not body_lines:
            return True

    # Indented continuation fragment (starts with indented code, no top-level statement)
    first_non_empty = next((ln for ln in lines if ln.strip()), "")
    if first_non_empty and first_non_empty[0] in (" ", "\t"):
        if all(ln[0] in (" ", "\t") for ln in lines if ln.strip()):
            return True

    # Dict/call with trailing `...` placeholder (e.g. {"key": "val", ...})
    if re.search(r",\s*\.\.\.[\s})\]]", stripped):
        return True

    # Mixed-language block: Python + shell commands or TOML
    if re.search(r"^\s*(pip |uv pip |npm |apt |brew )", stripped, re.MULTILINE):
        return True

    return False


def _is_signature_or_param_line(line: str) -> bool:
    """Check if a line is a function signature, decorator, comment, or parameter."""
    s = line.strip()
    return (
        s.startswith("def ")
        or s.startswith("async def ")
        or s.startswith("@")
        or s.startswith("#")
        or s.startswith(")")       # closing paren of multi-line sig
        or s.endswith(",")         # parameter line
        or s.endswith(",  \\")     # continuation
        or re.match(r"^\w+:", s)   # param: type in signature
        or re.match(r"^\w+\s*=", s)  # param = default
        or not s
    )


def _is_signature_only_block(source: str) -> bool:
    """Detect multi-line function signatures with no body.

    Matches patterns like::

        def foo(
            self,
            query: str,
        ) -> List[Dict]:
    """
    lines = source.strip().splitlines()
    if not lines:
        return False

    joined = " ".join(ln.strip() for ln in lines)
    if not re.match(r"(async )?def \w+\(", joined):
        return False

    last = lines[-1].strip()
    # Ends with ): or ) -> Type: (with colon)
    if re.match(r"^\)(\s*->.*)?:\s*$", last):
        return True
    # Ends with ) -> Type (no colon — common in signature-only docs)
    if re.match(r"^\)(\s*->.*)?\s*$", last):
        return True
    # Single-line "def foo() -> Type" without colon
    if re.match(r"^(async )?def \w+\(.*\)(\s*->.*)?$", joined) and not joined.endswith(":"):
        return True

    return False


def _normalize_python_source(source: str) -> str:
    """Normalize Python source for syntax checking.

    - ``textwrap.dedent`` strips MDX-nesting indentation
    - Standalone ``...`` (common doc placeholder) becomes ``pass``
    - ``# ... (with tool)``-style comments on class bodies get a ``pass``
    - Top-level ``await`` gets wrapped in ``async def``
    - Top-level ``return``/``yield``/``nonlocal`` gets wrapped in ``def``
    """
    # Strip common leading whitespace from MDX component nesting
    source = textwrap.dedent(source)

    normalized: List[str] = []
    for line in source.splitlines():
        if line.strip() == "...":
            indent = line[: len(line) - len(line.lstrip())]
            normalized.append(f"{indent}pass")
        else:
            normalized.append(line)
    text = "\n".join(normalized)

    # Wrap top-level await/async-for/async-with in async def
    if re.search(r"(?:^|\s)await\s|^async (?:for|with) ", text, re.MULTILINE):
        text = "async def _doc_wrapper():\n" + textwrap.indent(text, "    ")

    # Wrap code containing return/yield/nonlocal (method body excerpts) in def
    elif re.search(r"^\s*(return\b|yield\b|nonlocal\b)", text, re.MULTILINE):
        text = "def _doc_wrapper():\n" + textwrap.indent(text, "    ")

    # Replace "# ... (comment)" placeholder lines with `pass` for empty class/def bodies
    text = re.sub(r"^(\s*)#\s*\.\.\.\s*\(.*\)\s*$", r"\1pass", text, flags=re.MULTILINE)

    return text


def check_python_syntax(source: str, filename: str = "<doc>") -> Optional[str]:
    """Return None if *source* compiles, or an error message string."""
    if _is_pseudo_code(source):
        return None

    # Try the block as written before applying any excerpt heuristics. Those
    # heuristics wrap the source in `def _doc_wrapper():` whenever a `return`
    # appears anywhere — including one correctly indented inside a function — so
    # a COMPLETE, valid module gets wrapped and then fails on rules that only
    # hold at module level (`from __future__` must come first). Parsing the real
    # source first means a whole file is judged as a whole file.
    dedented = textwrap.dedent(source)
    if dedented.strip():
        try:
            compile(dedented, filename, "exec")
            return None
        except SyntaxError:
            pass  # fall through to the excerpt-normalizing path below

    normalized = _normalize_python_source(source)
    if not normalized.strip():
        return None
    try:
        compile(normalized, filename, "exec")
        return None
    except SyntaxError as e:
        col = f":{e.lineno}" if e.lineno else ""
        return f"SyntaxError{col}: {e.msg}"


def _module_exists(module: str) -> bool:
    """Resolve a dotted module path without importing or executing it."""
    if module == "os.path":
        return True
    search_path = sys.path
    parts = module.split(".")
    for index, part in enumerate(parts):
        if index == 0 and part in sys.builtin_module_names:
            spec = importlib.machinery.BuiltinImporter.find_spec(part)
        else:
            spec = importlib.machinery.PathFinder.find_spec(part, search_path)
        if spec is None:
            return False
        if index < len(parts) - 1:
            search_path = spec.submodule_search_locations
            if search_path is None:
                return False
    return True


def _imported_modules(source: str) -> List[str]:
    """Return absolute module paths imported by a documentation example."""
    normalized = _normalize_python_source(source)
    try:
        tree = ast.parse(normalized)
    except SyntaxError:
        modules = []
        for line in normalized.splitlines():
            match = IMPORT_LINE_RE.match(line)
            if not match:
                continue
            if match.group(1):
                modules.append(match.group(1))
                continue
            import_list = match.group(2).split("#", 1)[0]
            modules.extend(
                re.split(r"\s+as\s+", name.strip(), maxsplit=1)[0]
                for name in import_list.split(",")
                if name.strip()
            )
        return modules

    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
    return modules


def check_imports(source: str) -> List[str]:
    """Return imports whose modules are unresolved, except known optional names."""
    issues: List[str] = []
    for module in _imported_modules(source):
        top_level = module.split(".")[0]
        if top_level in _DOCUMENTATION_EXAMPLE_MODULES:
            continue
        if _module_exists(module):
            continue
        if top_level in _KNOWN_MODULES and not _module_exists(top_level):
            continue
        issues.append(f"import {module}: module path '{module}' not found")
    return issues


class CheckSummary(NamedTuple):
    results: List[CodeResult]
    ok_count: int
    skipped_count: int


def check_code_blocks(
    repo_root: str,
    check_imports_flag: bool = False,
    strict_imports_flag: bool = False,
    verbose: bool = False,
    lang_filter: Optional[str] = None,
) -> CheckSummary:
    """Check all code blocks in documentation files."""
    root = Path(repo_root)
    results: List[CodeResult] = []
    ok_count = 0
    skipped_count = 0

    for filepath in find_doc_files(repo_root):
        for block in extract_code_blocks(filepath, root):
            if lang_filter and block.lang != lang_filter.lower():
                continue

            # Skip design-doc directories (pseudo-code, not runnable)
            if any(block.file.startswith(d) for d in PSEUDO_CODE_DIRS):
                skipped_count += 1
                if verbose:
                    results.append(CodeResult(
                        block.file, block.line, block.lang,
                        "skipped", "design-doc directory (pseudo-code)",
                        block.title,
                    ))
                continue

            if block.lang in PYTHON_LANGS:
                err = check_python_syntax(block.source, f"{block.file}:{block.line}")
                if err:
                    results.append(CodeResult(
                        block.file, block.line, block.lang,
                        "error", err, block.title,
                    ))
                else:
                    import_issues = []
                    if check_imports_flag or strict_imports_flag:
                        import_issues = check_imports(block.source)
                        if strict_imports_flag and import_issues:
                            for issue in import_issues:
                                results.append(CodeResult(
                                    block.file, block.line, block.lang,
                                    "error", issue, block.title,
                                ))
                        else:
                            ok_count += 1
                        for issue in import_issues:
                            if not strict_imports_flag:
                                results.append(CodeResult(
                                    block.file, block.line, block.lang,
                                    "warning", issue, block.title,
                                ))
                    else:
                        ok_count += 1
                    if verbose and not (strict_imports_flag and import_issues):
                        results.append(CodeResult(
                            block.file, block.line, block.lang,
                            "ok",
                            "syntax and imported modules resolve"
                            if check_imports_flag or strict_imports_flag
                            else "syntax ok",
                            block.title,
                        ))

            elif block.lang in SKIP_LANGS:
                skipped_count += 1
                if verbose:
                    results.append(CodeResult(
                        block.file, block.line, block.lang,
                        "skipped", "no validator for this language", block.title,
                    ))
            else:
                skipped_count += 1
                if verbose:
                    results.append(CodeResult(
                        block.file, block.line, block.lang,
                        "skipped", f"no syntax checker for '{block.lang}'",
                        block.title,
                    ))

    sorted_results = sorted(results, key=lambda r: (r.status != "error", r.file, r.line))
    return CheckSummary(sorted_results, ok_count, skipped_count)


def format_results(summary: CheckSummary) -> str:
    """Format results for terminal output."""
    out: List[str] = []
    errors = [r for r in summary.results if r.status == "error"]
    warn_list = [r for r in summary.results if r.status == "warning"]

    if errors:
        out.append("ERRORS:")
        out.append("=" * 80)
        for r in errors:
            title_suffix = f" ({r.title})" if r.title else ""
            out.append(f"  {r.file}:{r.line}{title_suffix}")
            out.append(f"    Language: {r.lang}")
            out.append(f"    Error: {r.detail}")
            out.append("")

    if warn_list:
        out.append("WARNINGS:")
        out.append("=" * 80)
        for r in warn_list:
            title_suffix = f" ({r.title})" if r.title else ""
            out.append(f"  {r.file}:{r.line}{title_suffix}")
            out.append(f"    {r.detail}")
            out.append("")

    checked = summary.ok_count + len(errors) + len(warn_list)
    out.append("=" * 80)
    out.append(f"Code blocks checked: {checked}")
    out.append(f"  OK:       {summary.ok_count}")
    out.append(f"  Errors:   {len(errors)}")
    out.append(f"  Warnings: {len(warn_list)}")
    out.append(f"  Skipped:  {summary.skipped_count}")

    if errors:
        out.append("")
        out.append("FAILED: Found errors in documentation code examples")
    else:
        out.append("")
        out.append("PASSED: All code examples passed validation")

    return "\n".join(out)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate code examples in documentation"
    )
    parser.add_argument(
        "--check-imports",
        action="store_true",
        help="Also verify that imported modules can be resolved",
    )
    parser.add_argument(
        "--strict-imports",
        action="store_true",
        help="Fail on unresolved imports (implies --check-imports)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show all code blocks (including OK/skipped)",
    )
    parser.add_argument(
        "--lang",
        type=str,
        default=None,
        help="Only check blocks of this language (e.g. python, bash)",
    )
    args = parser.parse_args(argv)

    # Ensure utf-8 output on Windows (cp1252 can't encode arrows in SyntaxError msgs)
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    print(f"Checking documentation code examples in: {repo_root}")
    print()

    summary = check_code_blocks(
        repo_root,
        check_imports_flag=args.check_imports,
        strict_imports_flag=args.strict_imports,
        verbose=args.verbose,
        lang_filter=args.lang,
    )

    print(format_results(summary))

    errors = [r for r in summary.results if r.status == "error"]
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
