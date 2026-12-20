# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private stdio adapter for one gaiacpp chat. The agent owns all approvals."""

from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from contextlib import redirect_stdout

from gaia import developer_mode
from gaia.engineering import coder
from gaia.engineering.service import EngineeringService


class EngineeringHost:
    """Keep background fixes and pending consent scoped to the launching chat."""

    def __init__(self):
        self.service = EngineeringService(developer_mode=True)
        self.fixes = {}
        self.pending = None
        self.lock = threading.Lock()

    def prepare(self, name, args):
        # Build the entire approval from known fields. Ignore any model-supplied
        # disclosure, revision, recipient or grant, even on a repeated call.
        self.pending = None
        if name == "share_engineering_context":
            if args["backend"] not in ("claude", "codex"):
                raise ValueError("Choose claude or codex")
            shown = {k: args[k] for k in ("backend", "summary", "context")}
            shown["disclosure"] = (
                "Share this snapshot with the coding app and its configured model provider."
            )
        elif name == "start_gaia_fix":
            if not args["problem"].strip():
                raise ValueError("Describe the problem to fix")
            chosen = args.get("coder") or developer_mode.saved_coder()
            coder.running_checkout()
            _, model = coder.coder_command(chosen, "", None, coder.DEFAULT_TIME_LIMIT_S)
            shown = dict(
                problem=args["problem"],
                coder=chosen,
                model=model,
                scope="Run this coder in a new GAIA worktree with your permissions. It approves its own tool calls.",
            )
        elif name in (
            "append_engineering_context",
            "approve_engineering_code",
            "revoke_engineering_context",
            "open_engineering_app",
        ):
            job = self.service.status(args["job_id"])
            shown = dict(
                job_id=job["id"],
                recipient=job["backend"],
                revision=job["revision"],
                summary=job["summary"],
            )
            if name == "append_engineering_context":
                shown.update(
                    context=args["context"],
                    disclosure="Share this additional snapshot with the coding app and its model provider.",
                )
            elif name == "approve_engineering_code":
                shown.update(
                    diagnosis=job["diagnosis"],
                    scope="Allow coding in a GAIA worktree. Public disclosure requires separate review.",
                )
        else:
            raise ValueError("Unknown engineering action")
        self.pending = (name, shown.copy())
        return shown

    def execute(self, name, args):
        if name == "engineering_status":
            job = args.get("job_id")
            if job:
                return self.service.status(job)
            return {
                "status": "ready",
                "message": "Engineering service ready. Source checkout is checked when starting a fix.",
            }
        if name == "gaia_fix_status":
            key = args.get("fix_id")
            with self.lock:
                if not key:
                    return {
                        "status": "ok",
                        "fixes": [
                            dict(fix_id=k, status=v["status"], problem=v["problem"])
                            for k, v in self.fixes.items()
                        ],
                    }
                if key not in self.fixes:
                    raise ValueError("No such fix in this chat")
                return dict(self.fixes[key], fix_id=key)
        pending, self.pending = self.pending, None
        if pending != (name, args):
            raise PermissionError(
                "Engineering action changed or has no pending approval"
            )
        if name == "share_engineering_context":
            return self.service.share(args["backend"], args["summary"], args["context"])
        if name == "start_gaia_fix":
            return self.start_fix(args)
        job = args["job_id"]
        if name == "approve_engineering_code":
            return self.service.approve_code(job, expected_revision=args["revision"])
        if name == "append_engineering_context":
            return self.service.append(job, args["context"])
        if name == "revoke_engineering_context":
            return self.service.revoke(job)
        if name == "open_engineering_app":
            return self.service.open(job)
        raise ValueError("Unknown engineering action")

    def start_fix(self, args):
        key = uuid.uuid4().hex[:12]
        with self.lock:
            self.fixes[key] = dict(
                status="running", problem=args["problem"], coder=args["coder"]
            )

        def work():
            try:
                fix = coder.start_fix(
                    args["problem"], coder=args["coder"], model=args["model"]
                )
                result = dict(
                    fix.as_dict(),
                    status="finished" if fix.exit_code == 0 else "failed",
                    summary="\n".join(coder.describe(fix)),
                )
            except Exception as exc:  # Report worker failures through gaia_fix_status.
                result = dict(status="failed", error=str(exc))
            with self.lock:
                self.fixes[key].update(result)

        threading.Thread(target=work, daemon=True, name=f"gaia-fix-{key}").start()
        return dict(status="running", fix_id=key)


def serve(reader, writer):
    host = None
    for line in reader:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            reply["id"] = request["id"]
            params = request["params"]
            if (
                not developer_mode.is_requested()
                or not developer_mode.is_developer_model(params["model"])
            ):
                raise PermissionError("Developer mode requires DeepSeek on Fireworks")
            if host is None:
                host = EngineeringHost()
            operation = {"prepare": host.prepare, "execute": host.execute}[
                request["method"]
            ]
            reply["result"] = operation(params["name"], params["args"])
        except Exception as exc:  # Surface every service error to the native tool.
            reply["error"] = {"code": -32000, "message": str(exc)}
        print(json.dumps(reply), file=writer, flush=True)


if __name__ == "__main__":
    from gaia.env import child_env

    # A fix or coding app must never inherit private daemon credentials.
    safe = child_env()
    for key in set(os.environ) - safe.keys():
        del os.environ[key]
    stdout = sys.stdout
    with redirect_stdout(sys.stderr):
        serve(sys.stdin.buffer, stdout)
