# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Content-Security-Policy for the Agent UI page the backend serves.

The page runs its own bundled scripts and talks only to the server it came
from. Anything else a page tries to run or connect to is refused, so markup or
a script that reaches the page some other way cannot load code from, or send
data to, another site.

Images load only from this server, ``data:`` and ``blob:``. A remote image in
a chat answer is shown as a link, so a reply cannot send data to another site
just by being displayed. The desktop app's bundled page carries the same policy
in a ``<meta>`` tag (``src/gaia/apps/webui/src/csp/desktopCsp.ts``).
"""

import base64
import hashlib
import re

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
    scripts = " ".join(["'self'", *_script_hashes(html)])
    return "; ".join(
        [
            "default-src 'self'",
            f"script-src {scripts}",
            # React sets inline style attributes, so styles cannot be hashed.
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data: blob:",
            "font-src 'self' data:",
            "connect-src 'self'",
            "media-src 'self' data: blob:",
            "worker-src 'self'",
            "manifest-src 'self'",
            "object-src 'none'",
            # A previewed web page is an inline frame, which needs no source.
            "frame-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )
