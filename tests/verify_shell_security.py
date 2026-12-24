# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import os
import sys
import tempfile
from pathlib import Path

# This script also runs directly, outside pytest's checkout-path setup.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from gaia.agents.base.tools import _TOOL_REGISTRY  # noqa: E402
from gaia.agents.tools.shell_tools import ShellToolsMixin  # noqa: E402
from gaia.security import PathValidator  # noqa: E402


def _shell(folder):
    # Exercise the shared guard without an LLM, daemon or service credentials.
    host = ShellToolsMixin()
    host.path_validator = PathValidator([str(folder)])
    host.register_shell_tools()
    return _TOOL_REGISTRY["run_shell_command"]["function"]


def test_shell_injection():
    print("\n--- Testing Shell Injection ---")
    run_shell = _shell(Path.cwd())

    # Test 1: Chaining runs, but every command on the line is still validated
    print("Test 1: Command Chaining (ls; gaia-unlisted-fixture)")
    result = run_shell("ls; gaia-unlisted-fixture", working_directory=os.getcwd())
    if result["status"] == "error" and result.get("executed") is False:
        print(f"PASS: whole line refused before anything ran - {result['error']}")
    else:
        raise AssertionError("FAIL: a command outside the allowlist ran in a chain!")

    print("\nTest 1b: Allowed chaining (ls && pwd)")
    result = run_shell("ls && pwd", working_directory=os.getcwd())
    if result["status"] == "success" and len(result.get("steps", [])) == 2:
        print(f"PASS: both commands ran - steps={result['steps']}")
    else:
        raise AssertionError(f"FAIL: chaining did not run - {result.get('error')}")

    # Test 1c: An assignment sets one command's environment, and cannot be
    # used to redirect the loader at an allowed command.
    print("\nTest 1c: Loader variable (LD_PRELOAD=/tmp/x.so ls)")
    result = run_shell("LD_PRELOAD=/tmp/x.so ls", working_directory=os.getcwd())
    if result["status"] == "error" and result.get("executed") is False:
        print(f"PASS: refused before anything ran - {result['error']}")
    else:
        raise AssertionError("FAIL: a loader variable reached a command!")

    print("\nTest 1d: Allowed assignment (TZ=UTC date +%z)")
    result = run_shell("TZ=UTC date +%z", working_directory=os.getcwd())
    if result["status"] == "success" and result.get("stdout", "").strip() == "+0000":
        print("PASS: the assignment reached that one command")
    else:
        raise AssertionError(f"FAIL: assignment did not apply - {result.get('error')}")

    # Test 2: Pipe
    print("\nTest 2: Pipe (ls | grep py)")
    result = run_shell("ls | grep py", working_directory=os.getcwd())
    if result["status"] == "success" and ".py" in result.get("stdout", ""):
        print("PASS: the pipeline ran as a pipeline")
    else:
        raise AssertionError(f"Pipeline did not return the checkout listing: {result}")


def test_argument_path_traversal():
    print("\n--- Testing Argument Path Traversal ---")
    with tempfile.TemporaryDirectory() as tmp:
        parent = Path(tmp).resolve()
        working = parent / "allowed"
        working.mkdir()
        marker = "parent-only contents"
        (parent / "outside.txt").write_text(marker, encoding="utf-8")
        (working / "inside.txt").write_text("permitted", encoding="utf-8")
        run_shell = _shell(working)
        inside = run_shell("cat inside.txt", working_directory=str(working))
        assert inside["status"] == "success" and "permitted" in inside["stdout"], inside
        result = run_shell("cat ../outside.txt", working_directory=str(working))
        assert result["status"] == "error", result
        assert result.get("executed") is False, result
        assert marker not in result.get("stdout", ""), result
        print("PASS: the parent file was refused before execution")


if __name__ == "__main__":
    test_shell_injection()
    test_argument_path_traversal()
