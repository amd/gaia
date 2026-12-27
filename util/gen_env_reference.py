#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check the environment registry and generate its public reference.

Run `python util/gen_env_reference.py` after editing util/env_registry.py.
Use `--check` in CI or `--list` to include private handoffs and test controls.
No values are read from the process environment.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from pathlib import Path

if __package__:
    from util import gen_cpp_doc_tables as cpp
    from util.env_registry import INTERNAL, PUBLIC
else:  # Run directly as python util/gen_env_reference.py.
    import gen_cpp_doc_tables as cpp
    from env_registry import INTERNAL, PUBLIC

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "docs/reference/environment.mdx"
FIX = "python util/gen_env_reference.py"

# Catch named constants, tables and inline lookups alike. The C++ generator
# already resolves its settings table to uses of the corresponding enum IDs.
# Also track the provider keys in .env.example and the GitHub token alias.
NAME = re.compile(
    r"(?:GAIA|GAIACPP|GAIAPY|LEMONADE|FIREWORKS)_[A-Z0-9_]+"
    r"|ANTHROPIC_API_KEY|PERPLEXITY_API_KEY|GITHUB_TOKEN|GH_TOKEN"
)
LITERAL = re.compile(r"""["']([A-Z][A-Z0-9_]+)["']""")
PROPERTY = re.compile(r"\benv\.([A-Z][A-Z0-9_]+)\b")
# The TUI hands settings to children as NAME=value strings. The desktop
# host also passes unquoted property names in child-process env objects.
GO_ASSIGNMENT = re.compile(r'["`]([A-Z][A-Z0-9_]+)=')
JS_KEY = re.compile(r"[,{]\s*([A-Z][A-Z0-9_]+)\s*:")
SKIP = {
    "tests",
    "test",
    "__tests__",
    "testdata",
    "e2e",
    "visual",
    "examples",
    "benchmarks",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
}
SOURCES = {
    "src/gaia": {".py", ".cjs"},
    "hub/agents/gaia/python": {".py"},
    "hub/agents/gaia/npm/src": {".ts"},
    "tui": {".go"},
}

# Ignore these literals only where they have a different meaning. A lookup
# in another file (even one with the same basename) must still be inventoried.
NON_SETTINGS = {
    "src/gaia/ui/sidecar/profiles.py": {"GAIA_PROFILE"},  # __all__ export
    "src/gaia/llm/npu_linux.py": {"GAIA_EOF"},  # shell here-document delimiter
    "src/gaia/gaiacpp_client/agent.py": {"GAIA_SKILL_"},  # startswith prefix
}

# These names are composed at runtime. test_env_registry exercises each reader.
DERIVED = {
    "GAIA_GAIA_SIDECAR_TIMEOUT",
    "GAIA_MICROSOFT_CLIENT_ID",
    "GAIA_MICROSOFT_CLIENT_SECRET",
    "GAIA_MICROSOFT_WORK_CLIENT_ID",
    "GAIA_MICROSOFT_WORK_CLIENT_SECRET",
}


def python_names(text: str) -> set[str]:
    """Find exact strings, ignoring comments, identifiers and longer messages."""
    return {
        node.value
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and NAME.fullmatch(node.value)
    }


def source_names(root: Path = ROOT) -> set[str]:
    """Inventory literal names in Python, the native agent, TUI and desktop host."""
    names = {
        name
        for name, sites in cpp.scan_env_vars(root).items()
        if set(sites) - {"examples"} and NAME.fullmatch(name)
    }
    # The native shell reserves this name to keep it out of saved shell state.
    names.discard("GAIA_SHELL_STATE")
    for directory, extensions in SOURCES.items():
        for folder, dirs, files in os.walk(root / directory):
            dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".")]
            for filename in files:
                path = Path(folder) / filename
                if (
                    path.suffix not in extensions
                    or filename.startswith("test_")
                    or filename.endswith(
                        ("_test.go", ".test.cjs", ".test.ts", ".spec.ts")
                    )
                ):
                    continue
                text = path.read_text(encoding="utf-8-sig")
                if not NAME.search(text):
                    continue
                if path.suffix == ".py":
                    relative = path.relative_to(root).as_posix()
                    names.update(python_names(text) - NON_SETTINGS.get(relative, set()))
                else:
                    assignment = GO_ASSIGNMENT if path.suffix == ".go" else JS_KEY
                    for pattern in (LITERAL, PROPERTY, assignment):
                        names.update(
                            n for n in pattern.findall(text) if NAME.fullmatch(n)
                        )
    return names


def check_registry(found: set[str]) -> None:
    """Fail on new, stale, ambiguous or undescribed names."""
    seen = set()
    for group in [*PUBLIC.values(), INTERNAL]:
        for name, description in group.items():
            if name in seen:
                raise ValueError(f"{name} belongs to more than one group")
            if not description.strip() or "\n" in description:
                raise ValueError(f"{name} needs a one-line description")
            seen.add(name)
    missing = (found | DERIVED) - seen
    stale = seen - found - DERIVED
    errors = []
    if missing:
        errors.append(
            "Missing from util/env_registry.py: " + ", ".join(sorted(missing))
        )
    if stale:
        errors.append("No longer found in source: " + ", ".join(sorted(stale)))
    if errors:
        raise ValueError("\n".join(errors))


def render() -> str:
    """One row per public setting. Private names stay out of the user reference."""
    lines = [
        "---",
        "title: Environment variables",
        "description: Choose the GAIA settings to export for your agent, terminal or desktop session.",
        "---",
        "",
        "{/* Generated by python util/gen_env_reference.py from util/env_registry.py. */}",
        "",
        "Set these variables in the environment that starts GAIA. Restart an already running",
        "app or daemon to pick up changes. Keep API keys and access tokens private.",
        "",
        "The [Python client](/reference/harnesses) runs `gaiacpp`. Settings marked",
        "for Python agents apply only to the separate Python agent framework.",
        "The first table lists settings both read. For example, set",
        "`GAIA_AGENT_MAX_STEPS=50` to limit each turn to 50 steps. An explicit",
        "`--max-steps` takes precedence.",
        "",
        "See the [CLI configuration guide](/reference/cli#configuration) for saved settings,",
        "the [gaiacpp reference](/cpp/gaiacpp-reference) for native defaults and",
        "[security settings](/sdk/security#settings-that-loosen-a-guard) before widening access.",
    ]
    for title, settings in PUBLIC.items():
        lines.extend(
            ["", f"## {title}", "", "| Variable | What it does |", "| --- | --- |"]
        )
        for name, description in sorted(settings.items()):
            cell = description.replace("|", "\\|")
            lines.append(f"| `{name}` | {cell} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="fail on stale documentation"
    )
    mode.add_argument("--list", action="store_true", help="include internal entries")
    args = parser.parse_args()
    if args.list:
        for settings in PUBLIC.values():
            for name, description in sorted(settings.items()):
                print(f"{name}\tpublic\t{description}")
        for name, description in sorted(INTERNAL.items()):
            print(f"{name}\tinternal\t{description}")
        return 0
    try:
        check_registry(source_names())
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    content = render()
    if args.check:
        if not REFERENCE.is_file() or REFERENCE.read_text(encoding="utf-8") != content:
            print(f"Stale {REFERENCE.name}. Run `{FIX}`.", file=sys.stderr)
            return 1
    else:
        REFERENCE.write_text(content, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
