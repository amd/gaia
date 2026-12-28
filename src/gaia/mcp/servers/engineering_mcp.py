# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Local stdio context bridge; no consent, publication or arbitrary shell tools."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from gaia import developer_mode as mode
from gaia.engineering.findings import Finding
from gaia.engineering.handoff import ENGINEERING_TOKEN_ENV_VAR
from gaia.engineering.service import EngineeringService


def create_engineering_mcp(
    root: Path | None, backend: str, token: str, *, developer_mode: bool = False
):
    if not developer_mode:
        raise PermissionError(
            "Engineering is only available in developer mode. Pass --developer-mode."
        )
    mode.require()
    service = EngineeringService(root, developer_mode=True)
    service.authenticate(backend, token)
    # Imported after the refusal checks above, so a refused launch says why
    # even where the optional `mcp` package is not installed.
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    server = MCPServer(name="gaia-engineering")
    allowed = frozenset(item.task() for item in Finding.catalog())

    def authorize():
        mode.require()
        service.authenticate(backend, token)

    def snapshot(job_id, after_seq=0):
        # Older pairing files may still point to free-form jobs. Never send
        # those, or saved machine paths and app reports, through this bridge.
        context = service.store.context(job_id, backend, after_seq)
        try:
            Finding.from_code(context["summary"])
        except ValueError as exc:
            raise PermissionError("Create a new synthetic handoff in GAIA") from exc
        if (
            type(context["revision"]) is not int
            or type(context["code_approved"]) is not bool
        ):
            raise PermissionError("Create a new synthetic handoff in GAIA")
        # Send only a generated sequence and the exact approved template.
        # Local timestamps, hashes and any future evidence fields stay local.
        evidence = []
        for seq, item in enumerate(context["evidence"], after_seq + 1):
            text = item.get("text")
            if (
                item.get("seq") != seq
                or not isinstance(text, str)
                or text not in allowed
            ):
                raise PermissionError("Create a new synthetic handoff in GAIA")
            evidence.append({"id": str(seq), "seq": seq, "text": text})
        context["evidence"] = evidence
        return {
            key: context[key]
            for key in (
                "id",
                "revision",
                "summary",
                "evidence",
                "next_seq",
                "code_approved",
            )
        }

    def run(call):
        """Check the pairing, then run *call*, keeping a refusal's reason visible.

        The SDK hides any other exception's text behind a generic "Error
        executing tool", so a bad credential, a revoked or expired grant, or a
        stale job revision, would reach the coding app as nothing. The pairing
        check is inside the wrapper for the same reason: a pairing file that
        changed under a live session must surface its own error, not vanish.
        ToolError's message is shown as written; code_index_mcp wraps the same way.
        """
        try:
            authorize()
            return call()
        except (OSError, ValueError, RuntimeError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool()
    def connection_status() -> dict:
        """Verify pairing with GAIA without reading any private job."""
        return run(
            lambda: {
                "connected": True,
                "backend": backend,
                "protocol": 1,
                "task_access": "explicit grants only",
            }
        )

    @server.tool()
    def get_context(job_id: str, after_seq: int = 0) -> dict:
        """Read explicitly approved GAIA context. Updates are pulled, not pushed."""
        return run(lambda: snapshot(job_id, after_seq))

    @server.tool()
    def get_evidence(job_id: str, evidence_id: str) -> dict:
        """Read one approved evidence item; arbitrary filesystem paths are refused."""

        def find() -> dict:
            context = snapshot(job_id)
            for item in context["evidence"]:
                if item["id"] == evidence_id:
                    return item
            raise ValueError("Evidence item not found in this approved job")

        return run(find)

    @server.tool()
    def report_diagnosis(job_id: str, report: str) -> dict:
        """Record reproduction, model/configuration checks and recommended remedy."""
        return run(lambda: service.report_diagnosis(job_id, backend, report))

    @server.tool()
    def prepare_worktree(
        job_id: str, operation_id: str, expected_revision: int
    ) -> dict:
        """Prepare a cached GAIA worktree after diagnosis and host code-scope approval."""
        return run(
            lambda: service.prepare_worktree(
                job_id, backend, operation_id, expected_revision
            )
        )

    @server.tool()
    def register_preview(
        job_id: str, target: str, commit: str, instructions: str
    ) -> dict:
        """Report an isolated native-app preview and how the developer can try it.

        Build and launch in a separate process with isolated state first. This
        records your claim; it neither launches nor validates a preview process.
        """
        return run(
            lambda: service.register_preview(
                job_id, backend, target, commit, instructions
            )
        )

    @server.tool()
    def report_result(job_id: str, report: str) -> dict:
        """Record tests, developer feedback or PR references as unverified reports."""
        return run(lambda: service.report_result(job_id, backend, report))

    return server


def main(argv: list[str] | None = None) -> None:
    from gaia.logger import configure

    configure()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--developer-mode",
        action="store_true",
        help="Explicitly enable developer-only MCP capabilities",
    )
    parser.add_argument("--root", type=Path)
    parser.add_argument("--backend", choices=["claude", "codex"], required=True)
    args = parser.parse_args(argv)
    from gaia.mcp.servers.tui_mcp import route_logging_to_stderr

    route_logging_to_stderr()
    try:
        server = create_engineering_mcp(
            args.root,
            args.backend,
            os.environ.get(ENGINEERING_TOKEN_ENV_VAR, ""),
            developer_mode=args.developer_mode,
        )
    except PermissionError as exc:
        # A refusal, not a crash: the reason on stderr is what an MCP client
        # shows the user, and a traceback around it reads as a bug.
        sys.exit(f"gaia mcp engineering: {exc}")
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
