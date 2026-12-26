# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One private request from gaiacpp to GAIA's Linux workspace guard.

The parent owns the approval decision. Only the guard can launch the command,
and only through bubblewrap. A closed request channel cancels the process
before the guard checks the workspace, even when the parent has exited.
"""

import json
import os
import re
import select
import selectors
import socket
import subprocess
import sys
import time
from pathlib import Path

from gaia.agents.base import workspace_sandbox as fence
from gaia.skills.human_only import agent_child_env

_LIMIT = 65536
_NETWORK = re.compile(
    r"\b(?:curl|wget|ftp|ssh|scp|sftp|rsync|nc|ncat|socat|gh|glab|docker|podman|kubectl|"
    r"pip[0-9.]*|pipx|npx|apt|dnf|brew|snap|publish|login|credentials?|push|fetch|clone|pull)\b"
    r"|://|\b(?:npm|yarn|pnpm|uv|cargo|poetry|go)\s+(?:install|add|ci|update|sync|get|download|publish|i)\b",
    re.I,
)


def _capture(proc, channel, timeout):
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    cut = cancelled = timed_out = False
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as events:
        events.register(channel, selectors.EVENT_READ, "cancel")
        for name in streams:
            events.register(getattr(proc, name), selectors.EVENT_READ, name)
        while len(events.get_map()) > 1 or proc.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            for key, _ in events.select(min(remaining, 0.1)):
                if key.data == "cancel":
                    cancelled = True
                    break
                chunk = os.read(key.fd, 16384)
                if not chunk:
                    events.unregister(key.fd)
                    continue
                buf = streams[key.data]
                space = _LIMIT - len(buf)
                cut |= len(chunk) > space
                buf.extend(chunk[:space])
            if cancelled:
                break
    return {
        **{key: data.decode("utf-8", "replace") for key, data in streams.items()},
        "timed_out": timed_out,
        "cancelled": cancelled,
        "output_truncated": cut,
    }


def _run(req, channel):
    command, cwd, roots = req["command"], req["cwd"], req["roots"]
    if _NETWORK.search(command) or not command.strip():
        return {"ask": True}
    if (
        not roots
        or list(fence.usable_roots(roots)) != roots
        or not fence.fenced_folder(cwd, roots)
    ):
        return {"ask": True}
    # The helper and interpreter must remain outside the writable tree.
    for path in (Path(__file__).resolve(), Path(sys.executable), Path(sys.prefix)):
        if any(Path(root) in path.parents or path == Path(root) for root in roots):
            return {"ask": True}
    guard = fence.WorkspaceGuard(roots)
    argv = fence.command_argv(
        command, cwd, roots, withheld=req["withheld"], guard=guard
    )
    # Keep secrets and loader settings out of the command, including arbitrary
    # API keys exported by the person who started the desktop app.
    env = {
        k: os.environ[k]
        for k in ("HOME", "LANG", "LC_ALL", "TERM", "USER", "PATH")
        if k in os.environ
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    if select.select([channel], [], [], 0)[0]:
        return {
            "status": "error",
            "cancelled": True,
            "error": "Workspace command cancelled before launch",
        }
    try:
        with subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=agent_child_env(env),
            start_new_session=True,
        ) as proc:
            try:
                result = _capture(proc, channel, req["timeout_ms"] / 1000)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
            result.update(exit_code=proc.returncode, cwd=cwd, sandboxed=True)
    finally:
        moved, where = guard.settle()
    result["note"] = (
        "Ran in a workspace sandbox without network access. Shell state changes are local to this command."
    )
    if moved:
        result.update(set_aside=moved, set_aside_at=where)
        result["note"] += " GAIA set aside changes to protected paths."
    if guard.unverified:
        result.update(
            status="error",
            error="Could not verify protected paths after the command.",
            unverified=guard.unverified,
        )
    return result


def main():
    # FD 3 is a private socket, independent of the agent's JSON event stream.
    with socket.socket(fileno=3) as channel:
        try:
            with channel.makefile("rb") as reader:
                req = json.loads(reader.readline(1024 * 1024))
            # Do not resolve a replacement bwrap or probe command from a project.
            fence.BWRAP = "/usr/bin/bwrap"
            # Probe with a trusted PATH, then restore the original for WorkspaceGuard's
            # check of folders that can change which programs are run.
            path = os.environ.get("PATH", os.defpath)
            os.environ["PATH"] = "/usr/bin:/bin"
            reason = fence.unavailable_code()
            os.environ["PATH"] = path
            if req.get("probe"):
                reply = {"commands_ask": reason}
            elif reason:
                reply = {"status": "error", "error": fence.unavailable_reason()}
            else:
                reply = _run(req, channel)
        except Exception as exc:  # A helper failure must never retry outside the fence.
            reply = {"status": "error", "error": f"Workspace sandbox: {exc}"}
        channel.sendall(json.dumps(reply).encode("utf-8"))


if __name__ == "__main__":
    main()
