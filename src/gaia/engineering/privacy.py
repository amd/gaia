# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reject suspected private details in developer-authored briefs and candidate patches.

Detection is defense in depth. Daily observations use a closed vocabulary
(findings.py) and Git receives only a separately reviewed snapshot.
"""

from __future__ import annotations

import re
import unicodedata
from ipaddress import AddressValueError, IPv6Address

from gaia.engineering.store import clean_context

_PRIVATE = re.compile(
    r"(?i)(?:"
    r"(?<![\w.+-])[\w.+-]+[ \t]*(?:@|%40)[ \t]*[\w-]+(?:\.[\w-]+)+"
    r"|(?:https?|file|ssh|ftp)://|www\.|\bmailto:"
    r"|(?:[a-z]:[\\/]|\\\\[\w.-]+\\|~[/\\]|/(?:home|users|private|root|var|tmp|mnt|volumes)/)"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}\b"
    r"|(?<!\w)(?:\+?\d[ \t().-]{0,3}){9,16}(?!\w)"
    r"|\b(?:bearer|basic)\s+[a-z0-9._~+/-]{6,}"
    r"|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|fw_)[a-z0-9_-]{8,}"
    r"|\b(?:password|api[_ -]?key|authorization|cookie|credential|access[_ -]?token|secret)"
    r"""[\s"']*[:=]\s*\S"""
    r"|-----BEGIN [^-]+KEY-----"
    r"|(?<![\w-])[a-z0-9+=]{48,}(?![\w-])"
    r"|^[ \t]*(?:(?:#|//|>|[*])[ \t]*)?"
    r"(?:from|to|cc|bcc|subject|reply-to|message-id|received|sent|date):\s"
    r"|\[redacted(?: private key)?\]"
    r")",
    re.MULTILINE,
)

# A proposed cleanup fix looked for its children by collecting the environment
# of every process. That can bring unrelated credentials into a test or app.
# Screen common direct reads without rejecting ordinary os.environ settings.
_PROCESS_ENVIRONMENT = re.compile(
    r"\.\s*environ\s*\("
    r"""|\b(?:process_iter|readable_processes)\s*\([^()]*["']environ["']"""
    r"""|\.\s*info\s*(?:\[|\.\s*get\s*\()\s*["']environ["']"""
    r"|/proc/[^\s/]+/environ\b"
)


def _contains_ipv6(text: str) -> bool:
    # Require the whole token. The middle of std::array is also valid hex.
    for token in re.findall(r"(?i)(?<![\w:])[0-9a-f:]{3,39}(?![\w:])", text):
        if token.count(":") < 2:
            continue
        try:
            IPv6Address(token)
        except AddressValueError:
            continue
        return True
    return False


def check_public(text: str) -> None:
    """Fail without echoing a possibly sensitive match, filename or line."""
    normalized = unicodedata.normalize("NFKC", text)
    if (
        any(
            ch not in "\t\n"
            and unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp")
            for ch in normalized
        )
        or _PRIVATE.search(normalized)
        or _contains_ipv6(normalized)
        or (normalized.strip() and clean_context(normalized) != normalized)
    ):
        raise ValueError(
            "Possible private data detected. Remove identifying details, paths, links and secrets. Nothing sent."
        )


def check_patch(additions: str) -> None:
    """Screen generated code before it can run, go to a correction or be published."""
    check_public(additions)
    if _PROCESS_ENVIRONMENT.search(additions):
        raise ValueError("A repair cannot inspect other process environments")


def public_task(text: str) -> str:
    """For an explicit CLI --public-task only. Never called with a trace or a chat argument."""
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        raise ValueError("A public source task must contain 1 to 4096 characters.")
    check_public(text)
    return text.strip()
