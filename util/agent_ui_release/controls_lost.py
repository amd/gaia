# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""List interface text one version shows and another no longer does.

A button, switch or status that disappears almost always takes its label with it,
so a label no component uses any more is a control to go and look for.

    python util/agent_ui_release/controls_lost.py v0.28.1 v0.28.2-rc9
    python util/agent_ui_release/controls_lost.py origin/main refs/heads/my-redesign

Exits 1 when a label is lost, so each one gets an explanation: moved, merged into
another control, or removed on purpose. It can't see a control hidden by a
condition; open the screen for that.
"""

import argparse
import io
import re
import subprocess
import sys
import tarfile
from typing import Dict, Set, Tuple

WEBUI = "src/gaia/apps/webui/src"
LOCALE = "i18n/locales/en.ts"

_ENTRY = re.compile(r"^\s*'([\w.\-]+)':\s*(.+?),?\s*$", re.M)
_KEY = re.compile(r"['\"`]([\w\-]+(?:\.[\w\-]+)+)['\"`]")


def labels(locale: str) -> Dict[str, str]:
    """The text key -> English text pairs of a locale file."""
    return dict(_ENTRY.findall(locale))


def used(keys: Dict[str, str], source: str) -> Set[str]:
    """The keys the components name."""
    return set(keys) & set(_KEY.findall(source))


def lost(
    before: Tuple[Dict[str, str], str], after: Tuple[Dict[str, str], str]
) -> Dict[str, str]:
    """Labels shown before and not after; a label that only changed key is not lost."""
    old_labels, old_source = before
    new_labels, new_source = after
    still = used(new_labels, new_source)
    shown = {new_labels[key] for key in still}
    return {
        key: old_labels[key]
        for key in sorted(used(old_labels, old_source))
        if key not in still and old_labels[key] not in shown
    }


def read_ref(ref: str) -> Tuple[Dict[str, str], str]:
    """The English labels and the component source at a git ref."""
    done = subprocess.run(
        ["git", "archive", ref, WEBUI], capture_output=True, check=False, timeout=120
    )
    if done.returncode:
        raise SystemExit(
            f"git can't read {WEBUI} at {ref}: {done.stderr.decode().strip()}. "
            "Run this inside the repo, and fetch the ref first."
        )
    locale, source = "", []
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
        for member in tar:
            name = member.name
            if not member.isfile() or not name.endswith((".ts", ".tsx")):
                continue
            if name.endswith(LOCALE):
                locale = tar.extractfile(member).read().decode("utf-8")
            elif "__tests__" not in name and "/locales/" not in name:
                source.append(tar.extractfile(member).read().decode("utf-8"))
    if not locale:
        raise SystemExit(f"{WEBUI}/{LOCALE} is missing at {ref}")
    return labels(locale), "\n".join(source)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("before", help="git ref people have now, e.g. v0.28.1")
    parser.add_argument("after", help="git ref to check")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    gone = lost(read_ref(args.before), read_ref(args.after))
    for key, text in gone.items():
        print(f"{key} | {text}")
    print(f"{len(gone)} label(s) of {args.before} are no longer shown in {args.after}")
    return 1 if gone else 0


if __name__ == "__main__":
    sys.exit(main())
