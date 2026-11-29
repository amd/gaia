# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Developer-only handoff tools; consent stays in the host, never in model arguments."""

from __future__ import annotations

import threading
import uuid
from typing import Any

from gaia import developer_mode
from gaia.logger import get_logger

logger = get_logger(__name__)
ENGINEERING_SKILL = "gaia-harness-engineering"
ENGINEERING_TOOL_NAMES = (
    "share_engineering_context",
    "engineering_status",
    "append_engineering_context",
    "revoke_engineering_context",
    "approve_engineering_code",
    "open_engineering_app",
    "start_gaia_fix",
    "gaia_fix_status",
)


class EngineeringToolsMixin:
    """Thin model-facing wrapper over the same service used by CLI and MCP."""

    def _require_developer_mode(self) -> None:
        if not getattr(self.config, "developer_mode", False):
            raise PermissionError("Harness engineering requires --developer-mode.")
        # The chat may have changed models since the tools were registered.
        model = None if getattr(self.config, "use_claude", False) else self.model_id
        if not developer_mode.is_developer_model(model):
            raise PermissionError(
                f"Developer mode runs only on {developer_mode.REQUIRED_MODEL_LABEL}, "
                f"and this chat is now on {model or 'another model'}. Switch back "
                f"to {developer_mode.RECOMMENDED_MODEL} to use the engineering tools."
            )

    def _engineering_service(self):
        self._require_developer_mode()
        if getattr(self, "_engineering", None) is None:
            from gaia.engineering.service import EngineeringService

            self._engineering = EngineeringService(
                developer_mode=self.config.developer_mode
            )
        return self._engineering

    def _gaia_fixes(self) -> dict:
        """Fixes this chat started, by id; they live as long as the agent does."""
        if getattr(self, "_fixes", None) is None:
            self._fixes = {}
        return self._fixes

    def _start_engineering_setup(self) -> None:
        """Cache initialization must not delay everyday conversations."""
        self._engineering_setup = {
            "status": "starting",
            "message": "Preparing developer source cache and coding app connection instructions.",
        }

        def prepare():
            try:
                self._engineering_setup = self._engineering_service().setup()
            except Exception as exc:  # preserve failure for the user/status tool
                logger.exception("Developer-mode initialization failed")
                self._engineering_setup = {"status": "error", "error": str(exc)}

        threading.Thread(
            target=prepare, daemon=True, name="gaia-engineering-setup"
        ).start()

    def _engineering_consent(self, name: str, args: dict) -> bool:
        """Require a fresh human decision, even in an otherwise unattended session.

        These tool names intentionally have no grant_scope rule, so the existing
        terminal/SSE permission UI offers no persistent 'always' choice.
        """
        console = getattr(self, "console", None)
        if console is None:
            return False
        if console.auto_approve_confirmations_enabled():
            return False
        if console.call_is_granted(name, args):
            return False
        approved = bool(console.confirm_tool_execution(name, args))
        return approved and not console.auto_approve_confirmations_enabled()

    def register_engineering_tools(self) -> dict:
        from gaia.agents.base.tools import tool

        if not self.config.developer_mode:
            raise PermissionError("Harness engineering requires --developer-mode.")
        agent = self
        registry = {}

        def refused() -> dict[str, Any]:
            return {
                "status": "denied",
                "error": "This action requires a fresh explicit user approval. Turn off bypass permissions and approve this specific request.",
            }

        @tool(atomic=True, registry=registry)
        def share_engineering_context(backend: str, summary: str, context: str) -> dict:
            """Ask permission to share exactly this problem summary and context with claude or codex.

            The coding app may send it to its configured cloud provider. Do not
            include credentials. No conversation history is collected automatically.
            Returns the job ID and connection instructions, not a running coding task.
            """
            service = agent._engineering_service()
            if backend not in ("claude", "codex"):
                return {"status": "error", "error": "backend must be claude or codex"}
            args = {
                "backend": backend,
                "summary": summary,
                "context": context,
                "disclosure": "Share this snapshot with the selected coding app and its configured model provider. Its own filesystem permissions remain independent of this bridge.",
            }
            if not agent._engineering_consent("share_engineering_context", args):
                return refused()
            return service.share(backend=backend, summary=summary, context=context)

        @tool(atomic=True, registry=registry)
        def engineering_status(job_id: str = "") -> dict:
            """Inspect source-cache setup or a handoff job, connection instructions and reported progress.

            Omit job_id for startup state. A connected app does not imply a task started.
            """
            if not agent.config.developer_mode:
                raise PermissionError("Harness engineering requires --developer-mode.")
            if not job_id:
                return dict(
                    getattr(agent, "_engineering_setup", {"status": "not_started"})
                )
            return agent._engineering_service().status(job_id)

        @tool(atomic=True, registry=registry)
        def append_engineering_context(job_id: str, context: str) -> dict:
            """Ask explicit permission to share one additional feedback snapshot with this job's coding app."""
            service = agent._engineering_service()
            status = service.status(job_id)
            args = {
                "job_id": job_id,
                "recipient": status.get("backend", "selected coding app"),
                "context": context,
                "disclosure": "Additional snapshot shared with the coding app and its configured model provider.",
            }
            if not agent._engineering_consent("append_engineering_context", args):
                return refused()
            return service.append(job_id, context)

        @tool(atomic=True, registry=registry)
        def revoke_engineering_context(job_id: str) -> dict:
            """Stop future MCP reads for this job; already delivered context cannot be retracted."""
            return agent._engineering_service().revoke(job_id)

        @tool(atomic=True, registry=registry)
        def approve_engineering_code(job_id: str) -> dict:
            """Ask the developer to approve worktree code changes after diagnosis. Does not approve public disclosure."""
            service = agent._engineering_service()
            args = {
                "job_id": job_id,
                "job": service.status(job_id),
                "scope": "Allow coding work in an isolated GAIA worktree after diagnosis; public content still needs review.",
            }
            if not agent._engineering_consent("approve_engineering_code", args):
                return refused()
            return service.approve_code(
                job_id, expected_revision=args["job"]["revision"]
            )

        @tool(atomic=True, registry=registry)
        def start_gaia_fix(problem: str, coder: str = "") -> dict:
            """Start a coding agent on a GAIA bug or improvement, in a git worktree of GAIA's own source.

            problem: what is wrong and what should happen instead, in full; the
            coder sees only this text. coder: leave empty to use the coder
            the developer chose on the Developer screen; name "gaia" (GAIA on
            DeepSeek) or "claude-code" (the Claude Code CLI) only when the
            developer asks for that one. Asks the developer first. Returns
            a fix_id at once; the work runs in the background and can take many
            minutes. Call gaia_fix_status for the result. Nothing is applied to
            the running GAIA.
            """
            agent._require_developer_mode()
            from gaia.engineering import coder as coding

            if not coder:
                try:
                    coder = developer_mode.saved_coder()
                except ValueError as exc:
                    return {"status": "error", "error": str(exc)}
            if coder not in coding.CODERS:
                return {
                    "status": "error",
                    "error": f"coder must be one of: {', '.join(coding.CODERS)}",
                }
            if not problem.strip():
                return {"status": "error", "error": "problem is empty"}
            try:
                coding.running_checkout()
            except coding.CoderError:
                # Asked before the approval prompt: a fix that cannot start
                # must not ask the developer to approve it first.
                return {
                    "status": "error",
                    "error": (
                        "This GAIA has no source code to fix: it is an installed "
                        "build, not a clone. To have GAIA fix itself, run it from a "
                        "clone of https://github.com/amd/gaia (setup: "
                        "https://amd-gaia.ai/docs/reference/dev), or run `gaia "
                        "engineering fix --repo <clone>` from a terminal."
                    ),
                }
            args = {
                "problem": problem,
                "coder": coder,
                "scope": "Run this coding agent on the problem in a new git worktree of GAIA's source. It works with your permissions and approves its own tool calls. Nothing is applied to the running GAIA.",
            }
            if not agent._engineering_consent("start_gaia_fix", args):
                return refused()
            fix_id = uuid.uuid4().hex[:12]
            fixes = agent._gaia_fixes()
            fixes[fix_id] = {"status": "running", "problem": problem, "coder": coder}

            def work():
                try:
                    result = coding.start_fix(problem, coder=coder)
                except Exception as exc:  # kept for gaia_fix_status to report
                    logger.exception("GAIA fix %s failed to run", fix_id)
                    fixes[fix_id].update(status="failed", error=str(exc))
                    return
                done = "finished" if result.exit_code == 0 else "failed"
                fixes[fix_id].update(
                    status=done,
                    **result.as_dict(),
                    summary="\n".join(coding.describe(result)),
                )

            threading.Thread(
                target=work, daemon=True, name=f"gaia-fix-{fix_id}"
            ).start()
            return {
                "status": "running",
                "fix_id": fix_id,
                "message": "The fix is running in the background. Check it with gaia_fix_status; do not tell the developer it is done until that says finished.",
            }

        @tool(atomic=True, registry=registry)
        def gaia_fix_status(fix_id: str = "") -> dict:
            """Report a fix started with start_gaia_fix: running, finished or failed, with the worktree, branch and files changed.

            Omit fix_id to list every fix this chat started.
            """
            agent._require_developer_mode()
            fixes = agent._gaia_fixes()
            if not fix_id:
                return {
                    "status": "ok",
                    "fixes": [
                        {
                            "fix_id": key,
                            "status": value["status"],
                            "problem": value["problem"],
                        }
                        for key, value in fixes.items()
                    ],
                }
            if fix_id not in fixes:
                return {
                    "status": "error",
                    "error": f"No fix {fix_id} in this chat. Call gaia_fix_status without a fix_id to list them.",
                }
            return {"fix_id": fix_id, **fixes[fix_id]}

        @tool(atomic=True, registry=registry)
        def open_engineering_app(job_id: str) -> dict:
            """Open the selected native coding app or return supported handoff instructions. Does not submit a prompt automatically."""
            return agent._engineering_service().open(job_id)

        return registry
