# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""PlanToolsMixin — the stages of a long task, shown to the user and ticked off.

The model lists two to five plain-words stages at the start of a job that takes
several calls, and sends the list again as each one finishes. The Agent UI turns
each call into the turn's checklist (``SSEOutputHandler`` intercepts it), so the
call itself never shows as a step.
"""

from typing import Any, Dict, List

#: The tool's name, matched by the UI backend and gaiacpp.
PLAN_TOOL = "update_plan"

STAGE_STATUSES = ("pending", "in_progress", "completed")
MAX_STAGES = 8
MAX_STAGE_CHARS = 120

#: The system-prompt rule. Measured on GAIA's full prompt: a plain bullet was never
#: followed; this one was, once it showed what a stage list looks like.
PLAN_RULE = (
    "**STAGES (required):** When answering will take three or more tool calls (looking "
    "something up and weighing it, comparing sources, looking around a project, a change "
    "across files), your FIRST tool call is `update_plan` with 2 to 5 short stages in plain "
    "words (what you are finding out or doing, not which tool you call), the first one "
    'in_progress, like items: [{"content": "Find the current price", "status": '
    '"in_progress"}, {"content": "Weigh the evidence", "status": "pending"}]. Tick a '
    "finished stage by resending the whole list (it completed, next in_progress) with the "
    'next stage\'s first tool call, never alone. This is not "planning text": it is how '
    "the user follows your work. Skip it only when one or two calls answer the request.\n\n"
)

_MULTI_STEP_EXAMPLE = """**To create a multi-step plan:**
{
  "thought": "reasoning",
  "goal": "objective",
  "plan": [
    {"tool": "tool1", "tool_args": {"arg": "val"}},
    {"tool": "tool2", "tool_args": {"arg": "val"}}
  ],
  "tool": "tool1",
  "tool_args": {"arg": "val"}
}"""

_STAGES = (
    '{"items": [{"content": "Find the current price", "status": "in_progress"}, '
    '{"content": "Weigh the evidence", "status": "pending"}]}'
)

#: Measured on a cloud model writing tools as text: the rule alone was followed 1 time in
#: 5, and 8 in 10 once the format's own multi-step example began with the stage list.
_STAGES_FIRST_EXAMPLE = f"""**To start a job of three or more tool calls** (update_plan first, then the steps):
{{
  "thought": "reasoning",
  "goal": "objective",
  "plan": [
    {{"tool": "update_plan", "tool_args": {_STAGES}}},
    {{"tool": "tool1", "tool_args": {{"arg": "val"}}}}
  ],
  "tool": "update_plan",
  "tool_args": {_STAGES}
}}"""


def with_stages_first(response_format: str) -> str:
    """*response_format* with its multi-step example opening on ``update_plan``."""
    return response_format.replace(_MULTI_STEP_EXAMPLE, _STAGES_FIRST_EXAMPLE)


def check_stages(items: Any) -> List[Dict[str, str]]:
    """The stage list as sent, or ValueError naming what is wrong with it."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_STAGES:
        got = len(items) if isinstance(items, list) else type(items).__name__
        raise ValueError(f"items needs 1 to {MAX_STAGES} stages, got {got}")
    stages = []
    for i, item in enumerate(items, 1):
        content = item.get("content") if isinstance(item, dict) else None
        status = item.get("status") if isinstance(item, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError(
                f'stage {i} must be {{"content": "<short line>", "status": "pending"}} '
                f"(status pending, in_progress or completed); got {item!r}"
            )
        if len(content.strip()) > MAX_STAGE_CHARS:
            raise ValueError(
                f"stage {i} is {len(content.strip())} characters; keep each stage "
                f"under {MAX_STAGE_CHARS}"
            )
        if status not in STAGE_STATUSES:
            raise ValueError(
                f"stage {i} has status {status!r}; use one of {', '.join(STAGE_STATUSES)}"
            )
        stages.append({"content": content.strip(), "status": status})
    running = sum(s["status"] == "in_progress" for s in stages)
    if running > 1:
        raise ValueError(f"{running} stages are in_progress; mark at most one")
    return stages


class PlanToolsMixin:
    """
    Mixin providing the stage list.

    Tools provided:
    - update_plan: Show the task's stages and which are done
    """

    def register_plan_tools(self) -> None:
        """Register update_plan into _TOOL_REGISTRY."""
        from gaia.agents.base.tools import tool

        @tool(display_label="Updating the plan")
        def update_plan(items: List[Dict[str, str]]) -> Dict[str, Any]:
            """Show the user the stages of a task that will take several tool calls, and tick them off.

            Send it with the next stage's first tool call, never alone; the final answer closes the last stage.

            Args:
                items: The whole list each time: 2 to 5 short stages in plain words, not tool names, each {"content": "...", "status": "pending" | "in_progress" | "completed"}.
            """
            try:
                check_stages(items)
            except ValueError as e:
                return {
                    "status": "error",
                    "error": f"{e}. Nothing was shown; send the list again.",
                }
            return {"status": "success", "message": "The user sees the plan."}
