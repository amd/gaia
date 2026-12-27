# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Content-Security-Policy for the Agent UI page the backend serves.

The page runs its own bundled scripts and talks only to the server it came
from. Anything else a page tries to run or connect to is refused, so markup or
a script that reaches the page some other way cannot load code from, or send
data to, another site.

Images load only from this server, ``data:`` and ``blob:``. A remote image in
a chat answer is shown as a link, so a reply cannot send data to another site
just by being displayed. The desktop build reads the same ``csp.json`` to set
its ``<meta>`` tag (``src/gaia/apps/webui/src/csp/desktopCsp.ts``).
"""

import base64
import hashlib
import json
import re
from pathlib import Path

_DIRECTIVES = json.loads(
    Path(__file__).with_name("csp.json").read_text(encoding="utf-8")
)

# Inline scripts only: a ``<script>`` with a ``src`` is covered by 'self'.
_INLINE_SCRIPT = re.compile(
    r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>", re.DOTALL | re.IGNORECASE
)


def _script_hashes(html: str) -> list:
    return [
        "'sha256-"
        + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
        + "'"
        for body in _INLINE_SCRIPT.findall(html)
    ]


def content_security_policy(html: str) -> str:
    """The policy for *html*, allowing only the inline scripts it contains."""
    directives = {
        **_DIRECTIVES,
        "script-src": [*_DIRECTIVES["script-src"], *_script_hashes(html)],
    }
    return "; ".join(" ".join([name, *sources]) for name, sources in directives.items())
