# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The computer-use tools, defined once.

:func:`build_tools` returns plain functions bound to a :class:`Computer`. The
flagship's tool class and the MCP server both register exactly these, so the
two can never describe a tool differently. Names, parameters and docstrings
here ARE the tool schema: the first sentence of each docstring is what a model
sees in its tool list, the rest is served on request.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Literal

from typing_extensions import TypedDict

from gaia.computer.engine import Computer
from gaia.computer.errors import ComputerError
from gaia.computer.names import TOOL_NAMES
from gaia.logger import get_logger

logger = get_logger(__name__)


class _StepVerb(TypedDict):
    do: Literal["find", "get", "set", "act", "wait", "save", "restore"]


class BatchStep(_StepVerb, total=False):
    """One ``pc_batch`` step: ``do`` plus that verb's own arguments.

    Typed so a grammar-constrained tool call can only produce valid steps.
    """

    address: str
    property: str
    value: str
    action: str
    kind: str
    query: str
    limit: int
    offset: int
    scope: str
    handle: str
    equals: str
    timeout_seconds: float


def _run(call: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """Turn a failure into an answer the model can act on."""
    try:
        # Round-trip so a provider's set, Path or datetime cannot reach the caller raw.
        return json.loads(json.dumps(call(), default=str))
    except ComputerError as e:
        return {"status": "error", "error": str(e)}
    except (
        Exception
    ) as e:  # noqa: BLE001 — tool boundary: report, with the traceback logged
        logger.exception("computer-use tool failed")
        return {
            "status": "error",
            "error": f"Unexpected failure: {type(e).__name__}: {e}",
        }


def build_tools(computer: Computer) -> List[Callable[..., Dict[str, Any]]]:
    """The tool functions for *computer*, in :data:`TOOL_NAMES` order."""

    def pc_find(
        kind: str, query: str = "", limit: int = 10, offset: int = 0
    ) -> Dict[str, Any]:
        """Find things on this PC: settings, windows, apps, devices, displays, media, controls.

        Start here. Each result gives an address, its current properties, which
        properties can be set and which actions it supports. Never guess an
        address. If a setting cannot be set through the system, its note says
        how to change it instead (usually through an app's controls).

        Args:
            kind: What to look for: setting, window, app, device, display,
                media, session, or control (the buttons and fields inside an
                open app window). An unknown kind returns the kinds available.
            query: One or two words work best, e.g. "dark mode" or "chrome"
            limit: Most results to return (default 10, at most 25)
            offset: Skip this many results, to read the next page
        """
        return _run(lambda: computer.find(kind, query, limit, offset))

    def pc_get(
        address: str, property: str = ""
    ) -> Dict[str, Any]:  # pylint: disable=redefined-builtin
        """Read one property of something on this PC, or all of them.

        Args:
            address: Address from pc_find, e.g. 'setting:dark_mode'
            property: Property to read; leave empty for every property
        """
        return _run(lambda: computer.get(address, property))

    def pc_set(
        address: str, property: str, value: str
    ) -> Dict[str, Any]:  # pylint: disable=redefined-builtin
        """Change a property of something on this PC; confirmed by reading it back.

        Works on anything pc_find lists as settable: a setting's value, a
        window's state or monitor, a display's brightness, the default audio
        device. The previous value is recorded, so pc_restore can undo it. If
        the answer is not confirmed, the change did not take effect.

        Args:
            address: Address from pc_find
            property: Property to change, from that result's settable list
            value: New value, e.g. 'on', '40', 'minimized'
        """
        return _run(lambda: computer.set(address, property, value))

    def pc_act(address: str, action: str, value: str = "") -> Dict[str, Any]:
        """Perform an action on something on this PC: launch, quit, pause, press, toggle.

        Use an action from that result's actions list in pc_find.

        Args:
            address: Address from pc_find
            action: Action name, e.g. 'launch', 'pause', 'press', 'toggle'
            value: Extra input some actions take, e.g. the text for 'type'
        """
        return _run(
            lambda: computer.act(address, action, {"value": value} if value else {})
        )

    def pc_wait(
        address: str,
        property: str,
        equals: str,
        timeout_seconds: float = 30,  # pylint: disable=redefined-builtin
    ) -> Dict[str, Any]:
        """Wait until a property on this PC reaches a value, or time runs out.

        Args:
            address: Address from pc_find
            property: Property to watch
            equals: Value to wait for
            timeout_seconds: Longest to wait, up to 300
        """
        return _run(lambda: computer.wait(address, property, equals, timeout_seconds))

    def pc_save(scope: str = "layout") -> Dict[str, Any]:
        """Remember how the desktop is now, so pc_restore can put it back.

        Call this before rearranging windows or changing several settings for
        a task the user may want reverted.

        Args:
            scope: 'layout' for every window's position, size and order;
                'settings' for settings changed from now on; 'all' for both
        """
        return _run(lambda: computer.save(scope))

    def pc_restore(handle: str = "last") -> Dict[str, Any]:
        """Put the PC back: undo the last change, or return to a pc_save point.

        Args:
            handle: Handle from pc_save, or 'last' to undo the most recent change
        """
        return _run(lambda: computer.restore(handle))

    def pc_look(address: str, question: str = "") -> Dict[str, Any]:
        """Look at an app window and answer a question about what it shows.

        Use when a window's controls do not tell you enough. Slower than
        reading controls with pc_find.

        Args:
            address: A window address from pc_find
            question: What you want to know about the window
        """
        return _run(lambda: computer.look(address, question))

    def pc_batch(steps: List[BatchStep]) -> Dict[str, Any]:
        """Run several pc_ steps in one call, in order, stopping at the first that fails.

        Find first to learn the addresses, then put the changes in one batch.
        Each step is {"do": "find|get|set|act|wait|save|restore", ...} plus that
        verb's own arguments (address, property, value, action, kind, query,
        limit, offset, scope, handle, equals, timeout_seconds). The only
        reference to an earlier step is a restore's handle naming a save made
        in the same batch, e.g. {"do": "restore", "handle": "$1.handle"}. The
        whole batch gets 120 seconds. A wait needs address, property and
        equals; timeout_seconds alone is not a wait. If the condition is
        not met, later steps do not run. Example: [{"do": "save", "scope":
        "all"}, {"do": "set", "address": "window:2", "property": "state",
        "value": "minimized"}, {"do": "set", "address": "setting:dark_mode",
        "property": "value", "value": "on"}]. Step 1's handle undoes it all
        with pc_restore.

        Args:
            steps: The steps, in order; each an object with "do" and its arguments
        """
        return _run(lambda: computer.batch(steps))

    tools = [
        pc_find,
        pc_get,
        pc_set,
        pc_act,
        pc_wait,
        pc_save,
        pc_restore,
        pc_look,
        pc_batch,
    ]
    assert tuple(t.__name__ for t in tools) == TOOL_NAMES
    return tools
