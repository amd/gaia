# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The last few lines a running command has printed, for its step row."""

import codecs
import re
from typing import Any, Dict, List, Optional

from gaia.credential_shapes import redact_tool_output

#: The ``status`` phase that carries them, with the lines under ``lines``.
COMMAND_OUTPUT_PHASE = "command_output"

#: Lines shown, and the length each is cut to.
LIVE_LINES = 5
LIVE_LINE_CHARS = 200

#: Output kept to find them in; past a whole private key, so its BEGIN line is in view.
_WINDOW_CHARS = 16384

#: An escape sequence: CSI (colours, cursor moves), OSC (titles), or ESC and one byte.
_ESCAPE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|.)", re.S
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def last_output_lines(text: str, max_lines: int = LIVE_LINES) -> List[str]:
    """The last *max_lines* lines of *text* that hold something, as a terminal shows them.

    A carriage return starts its line over, and escape sequences and other
    control characters are dropped.
    """
    if max_lines <= 0:
        return []
    lines = []
    for raw in _ESCAPE.sub("", text).replace("\t", "    ").split("\n"):
        line = _CONTROL.sub("", raw.rstrip("\r").rsplit("\r", 1)[-1])
        if line.strip():
            lines.append(line)
    return lines[-max_lines:]


class LiveOutput:
    """Sends a running command's last lines to the console as they change.

    Fed everything each stream has printed so far, once per wait slice; masked
    the way the finished result is before anything is shown.
    """

    def __init__(self, console: Any):
        self._console = console
        self._window = ""
        self._cut = False
        self._seen: Dict[str, int] = {}
        self._decoders: Dict[str, Any] = {}
        self._shown: Optional[List[str]] = None
        self._dirty = False

    def start_process(self) -> None:
        """A new process on the same line: count its output from zero, keep the lines shown."""
        self._seen.clear()
        self._decoders.clear()

    def update(self, stdout: Any, stderr: Any) -> None:
        grew = False
        for key, data in (("stdout", stdout), ("stderr", stderr)):
            if not data:
                continue
            seen = self._seen.get(key, 0)
            if len(data) <= seen:
                continue
            self._seen[key] = len(data)
            piece = data[seen:]
            if isinstance(piece, bytes):
                decoder = self._decoders.setdefault(
                    key, codecs.getincrementaldecoder("utf-8")(errors="replace")
                )
                piece = decoder.decode(piece)
            self._window += piece
            grew = True
        if len(self._window) > _WINDOW_CHARS:
            self._window = self._window[-_WINDOW_CHARS:]
            self._cut = True
        self._dirty = self._dirty or grew
        if self._dirty:
            self._send(quiet=not grew)

    def _send(self, quiet: bool) -> None:
        text = self._window
        if self._cut:
            # A line cut by the trim could hide what masks a secret, so it goes.
            text = text.partition("\n")[2]
        if quiet or text.endswith("\n"):
            self._dirty = False
        else:
            # A line still arriving may hold half a token, which no longer looks
            # like one; it shows once the command has paused on it.
            text = text[: text.rfind("\n") + 1]
        lines = [
            line if len(line) <= LIVE_LINE_CHARS else line[:LIVE_LINE_CHARS] + "..."
            for line in last_output_lines(redact_tool_output(text))
        ]
        if not lines or lines == self._shown:
            return
        self._shown = lines
        self._console.report_tool_output(lines)
