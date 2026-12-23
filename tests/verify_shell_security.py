# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import os

# ChatAgent ships in the flagship gaia-agent-gaia wheel (#6099).
try:
    from gaiapy.chat_agent import ChatAgent, ChatAgentConfig
except ImportError:
    raise SystemExit(
        "gaia-agent-gaia is not installed — run: pip install -e hub/agents/gaia/python"
    )

from gaia.agents.base.tools import _TOOL_REGISTRY


def _assert_refused(result, problem):
    assert (
        result["status"] == "error" and result.get("executed") is False
    ), f"{problem}: {result}"


def test_shell_injection():
    print("\n--- Testing Shell Injection ---")
    config = ChatAgentConfig(allowed_paths=[os.getcwd()])
    agent = ChatAgent(config=config)

    run_shell = _TOOL_REGISTRY["run_shell_command"]["function"]

    # Test 1: Chaining runs, but every command on the line is still validated
    print("Test 1: Command Chaining (ls; rm -rf /tmp/x)")
    result = run_shell("ls; rm -rf /tmp/x", working_directory=os.getcwd())
    _assert_refused(result, "a command outside the allowlist ran in a chain")
    print(f"PASS: whole line refused before anything ran - {result['error']}")

    print("\nTest 1b: Allowed chaining (ls && pwd)")
    result = run_shell("ls && pwd", working_directory=os.getcwd())
    assert (
        result["status"] == "success" and len(result.get("steps", [])) == 2
    ), f"chaining did not run: {result}"
    print(f"PASS: both commands ran - steps={result['steps']}")

    # Test 1c: An assignment sets one command's environment, and cannot be
    # used to redirect the loader at an allowed command.
    print("\nTest 1c: Loader variable (LD_PRELOAD=/tmp/x.so ls)")
    result = run_shell("LD_PRELOAD=/tmp/x.so ls", working_directory=os.getcwd())
    _assert_refused(result, "a loader variable reached a command")
    print(f"PASS: refused before anything ran - {result['error']}")

    print("\nTest 1d: Allowed assignment (TZ=UTC date +%z)")
    result = run_shell("TZ=UTC date +%z", working_directory=os.getcwd())
    assert (
        result["status"] == "success" and result.get("stdout", "").strip() == "+0000"
    ), f"assignment did not apply: {result}"
    print("PASS: the assignment reached that one command")

    # Test 2: Pipe
    print("\nTest 2: Pipe (ls | grep py)")
    result = run_shell("ls | grep py", working_directory=os.getcwd())
    assert result["status"] == "success" and ".py" in result.get(
        "stdout", ""
    ), f"the pipeline did not run: {result}"
    print("PASS: the pipeline ran as a pipeline")


def test_argument_path_traversal():
    print("\n--- Testing Argument Path Traversal ---")
    config = ChatAgentConfig(allowed_paths=[os.getcwd()])
    agent = ChatAgent(config=config)

    # The registered tool closes over this agent, so patching its validator reaches it.
    agent.path_validator.is_path_allowed = (
        lambda path, prompt_user=True: path.startswith(os.getcwd())
    )

    run_shell = _TOOL_REGISTRY["run_shell_command"]["function"]

    # Test 3: Cat an allowed file, so the refusal below is about the folder
    print("Test 3: Cat a file inside the allowed folder (cat setup.py)")
    inside = run_shell(
        f"cat {os.path.abspath('setup.py')}", working_directory=os.getcwd()
    )
    assert inside["status"] == "success", f"an allowed file was refused: {inside}"
    print("PASS: a file inside the allowed folder is read")

    # Test 4: Cat disallowed file
    print("Test 4: Cat disallowed file (cat ../secret.txt)")
    parent_file = os.path.abspath(os.path.join(os.getcwd(), "..", "secret.txt"))

    result = run_shell(f"cat {parent_file}", working_directory=os.getcwd())

    # "No such file" is an error too, so only a refusal before running counts.
    _assert_refused(result, "a file outside the allowed folder was read")
    print(f"PASS: refused before anything ran - {result['error']}")


if __name__ == "__main__":
    test_shell_injection()
    test_argument_path_traversal()
    print("\nAll tests passed!")
