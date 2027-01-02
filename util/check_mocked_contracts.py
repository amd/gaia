# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Flag two narrow patterns that let a broken contract ship green (#3328).

- payload_pins: `assert_called*_with(...)` given a dict literal. The mock
  accepts whatever was sent, so the test pins a payload the real peer may reject
  (#3318).
- cannot_fail: in test functions in tests/integration/ and `*Integration*`
  classes, a broad `except` that drops the error, or assertions under
  `if "field" in response:` with no failing `else`.

`LemonadeClientError` counts as broad: it is the base of the client's errors.

It does not catch other ways a mock can hide a bug, such as indexing into
`call_args`, or a dict nested in a list argument. Sites that predate the check,
or are right as they are, are counted per file in
`util/mocked_contract_allowlist.yml`.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Iterator, List, Tuple

import yaml
from check_test_lane_coverage import discover_test_files, test_roots

REPO_ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = REPO_ROOT / "util" / "mocked_contract_allowlist.yml"

_PINNING_ASSERTS = {
    "assert_called_with",
    "assert_called_once_with",
    "assert_any_call",
    "assert_awaited_with",
    "assert_awaited_once_with",
    "assert_any_await",
}


def _call_name(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return getattr(func, "attr", None) or getattr(func, "id", "")


def _can_fail(body: List[ast.stmt]) -> bool:
    """True if these statements raise, assert or call `fail`."""
    return any(
        isinstance(node, (ast.Raise, ast.Assert))
        or _call_name(node).startswith(("assert", "fail"))
        for stmt in body
        for node in ast.walk(stmt)
    )


def _keeps_error(handler: ast.ExceptHandler) -> bool:
    """True if the exception is collected, as worker threads do for a later assert."""
    return any(
        _call_name(node) in ("append", "put", "add")
        and any(
            isinstance(name, ast.Name) and name.id == handler.name
            for name in ast.walk(node)
        )
        for stmt in handler.body
        for node in ast.walk(stmt)
    )


def _is_broad(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    broad = ("Exception", "BaseException", "LemonadeClientError")
    return any(
        isinstance(node, ast.Name) and node.id in broad
        for node in ast.walk(handler.type)
    )


def _tests_for_field(test: ast.expr) -> bool:
    """True for a condition like `"field" in response`."""
    return any(
        isinstance(node, ast.Compare)
        and isinstance(node.ops[0], ast.In)
        and isinstance(node.left, ast.Constant)
        and isinstance(node.left.value, str)
        and node.left.value.isidentifier()
        for node in ast.walk(test)
    )


def _cannot_fail_lines(scope: ast.AST) -> Iterator[int]:
    for node in ast.walk(scope):
        if isinstance(node, ast.Try):
            for handler in node.handlers:
                if (
                    _is_broad(handler)
                    and not _can_fail(handler.body)
                    and not _keeps_error(handler)
                ):
                    yield handler.lineno
        elif isinstance(node, ast.If) and _tests_for_field(node.test):
            if _can_fail(node.body) and not _can_fail(node.orelse):
                yield node.lineno


def find_sites(source: str, path: str) -> Tuple[List[int], List[int]]:
    """Line numbers of (payload_pins, cannot_fail) in one test file."""
    tree = ast.parse(source, filename=path)
    pins = [
        node.lineno
        for node in ast.walk(tree)
        if _call_name(node) in _PINNING_ASSERTS
        and any(
            isinstance(value, ast.Dict)
            for value in [*node.args, *(kw.value for kw in node.keywords)]
        )
    ]
    if "integration" in Path(path).parts:
        scopes = [tree]
    else:
        scopes = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and "Integration" in node.name
        ]
    # Only test functions: helpers swallow errors to clean up or probe for a server.
    # A set: a test nested in two scopes would otherwise count a line twice.
    cannot_fail = {
        line
        for scope in scopes
        for node in ast.walk(scope)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test")
        for line in _cannot_fail_lines(node)
    }
    return sorted(pins), sorted(cannot_fail)


_ADVICE = {
    "payload_pins": (
        "assert_called*_with() is given a dict literal. A mock accepts any "
        "payload, so this cannot show the real peer would. Cover the contract "
        "with a test against the real peer (CLAUDE.md, 'Mocks prove \"we called "
        'it," not "the call is valid."\'). Then, or if there is no outside '
        "peer, raise this file's number in util/mocked_contract_allowlist.yml."
    ),
    "cannot_fail": (
        "This integration test can pass when the thing under test is broken. "
        "Re-raise or pytest.fail() in the except, and assert the field is there "
        "instead of guarding on it. A test that expects the error and fails "
        "afterwards goes in util/mocked_contract_allowlist.yml."
    ),
}


def run_check() -> int:
    """Compare each file's sites with the allowlist. 0 on success, 1 on error."""
    allowlist = yaml.safe_load(ALLOWLIST_PATH.read_text(encoding="utf-8")) or {}
    test_files = discover_test_files(REPO_ROOT, test_roots(REPO_ROOT))
    found: dict = {rule: {} for rule in _ADVICE}
    for path in test_files:
        source = (REPO_ROOT / path).read_text(encoding="utf-8-sig")
        for rule, lines in zip(_ADVICE, find_sites(source, path)):
            if lines:
                found[rule][path] = lines

    errors = False
    for rule, advice in _ADVICE.items():
        allowed = allowlist.get(rule) or {}
        for path in sorted(found[rule].keys() | allowed.keys()):
            lines = found[rule].get(path, [])
            limit = allowed.get(path, 0)
            if len(lines) == limit:
                continue
            errors = True
            if len(lines) > limit:
                at = ", ".join(str(line) for line in lines)
                print(
                    f"[!] {path}: {len(lines)} {rule} site(s), {limit} allowed "
                    f"(lines {at}). {advice}",
                    file=sys.stderr,
                )
            else:
                print(
                    f"[!] {path}: {len(lines)} {rule} site(s), but "
                    f"{ALLOWLIST_PATH.name} allows {limit}. Lower the number.",
                    file=sys.stderr,
                )

    if errors:
        return 1
    print(f"[OK] no new mocked-contract sites in {len(test_files)} test file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(run_check())
