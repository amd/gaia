#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Decide whether a release candidate may publish short of a terminal installer.

publish.yml refuses to publish an RC unless all four terminal packages built
(tui-installers-complete). When one leg is lost to the runner rather than the
code, a maintainer can let the RC through, by request only:

* ``[allow missing installers]`` in the RC's ANNOTATED tag message::

      git tag -a v0.28.0-rc5 <sha> -m "Release candidate v0.28.0-rc5 [allow missing installers]"

* or the ``allow_missing_installers`` input of a dispatch on the RC tag.

A final (``vX.Y.Z``) never takes it: the request is ignored with a notice. A
lightweight tag has no message of its own (``%(contents)`` would be the commit
message), so it cannot carry the marker.

Writes ``allow_missing_installers=true|false`` to ``$GITHUB_OUTPUT`` and, when
it allows or ignores a request, a ``::notice::`` plus a job-summary line.

Usage (in publish.yml's validate job, after a full-history checkout)::

    python util/release_installer_override.py
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass

from eval_tag_gate import read_tag
from release_tag import RC_TAG_RE

MARKER = "[allow missing installers]"
MARKER_RE = re.compile(re.escape(MARKER), re.IGNORECASE)


@dataclass(frozen=True)
class Decision:
    allow: bool
    notice: str = ""


def decide(
    tag: str,
    tag_object_type: str = "",
    tag_message: str = "",
    dispatch_input: bool = False,
) -> Decision:
    """Pure decision: may this run publish without a terminal installer?"""
    marked = bool(MARKER_RE.search(tag_message)) and tag_object_type == "tag"
    if not (marked or dispatch_input):
        return Decision(False)
    how = (
        f"its tag message contains {MARKER}"
        if marked
        else "the dispatch set allow_missing_installers"
    )
    if not RC_TAG_RE.match(tag):
        return Decision(
            False,
            f"{tag} asked to publish without a terminal installer ({how}), but only "
            "a release candidate (vX.Y.Z-rcN) may. A final needs every installer.",
        )
    return Decision(
        True,
        f"{tag} may publish without a terminal installer that did not build ({how}). "
        "Its release notes name each one that is missing.",
    )


def _append(path_var: str, text: str) -> None:
    path = os.environ.get(path_var)
    if not path:
        raise RuntimeError(f"{path_var} is not set; run this inside a GitHub job.")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def main() -> int:
    tag = os.environ.get("GITHUB_REF_NAME", "")
    if os.environ.get("GITHUB_REF_TYPE") != "tag":
        raise SystemExit(
            f"::error::{tag or 'this ref'} is not a tag; publish.yml runs on a "
            "release tag only."
        )
    object_type, message = read_tag(tag, shallow=False)
    dispatch_input = (
        os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("ALLOW_MISSING_INSTALLERS_INPUT", "").lower() == "true"
    )
    decision = decide(tag, object_type, message, dispatch_input)
    value = "true" if decision.allow else "false"
    _append("GITHUB_OUTPUT", f"allow_missing_installers={value}\n")
    if decision.notice:
        print(f"::notice title=Missing installers::{decision.notice}")
        _append("GITHUB_STEP_SUMMARY", f"**Missing installers:** {decision.notice}\n")
    print(f"allow_missing_installers={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
