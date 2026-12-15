#!/usr/bin/env python
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Bundle the Agent UI user guide into the app, so it reads offline.

    python util/build_app_guide.py           # rewrite the bundle
    python util/build_app_guide.py --check   # exit 1 when it is out of date

The guide pages under ``docs/guides/agent-ui/`` are the only source; the pages
and their order come from the "Desktop app" group in ``docs/docs.json``. Each
page becomes a tree of blocks (markdown, headings, accordions, cards, steps,
tabs, notes, images) that the app's guide view renders. Images stay in
``docs/images/agent-ui/``; the app imports them at build time.
``tests/unit/test_app_guide_bundle.py`` fails when the bundle is stale.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs"
BUNDLE = (
    REPO / "src" / "gaia" / "apps" / "webui" / "src" / "guide" / "guide.generated.json"
)
GROUP = "Desktop app"
ROOT_PAGE = "guides/agent-ui"

Block = Dict[str, Any]

#: Container tags and the block type each becomes.
CONTAINERS = {
    "AccordionGroup": "group",
    "Accordion": "accordion",
    "CardGroup": "cards",
    "Card": "card",
    "Steps": "steps",
    "Step": "step",
    "Tabs": "tabs",
    "Tab": "tab",
    "Note": "note",
    "Tip": "note",
    "Info": "note",
    "Warning": "note",
    "Frame": "frame",
    "small": "small",
}

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_OPEN = re.compile(r"^\s*<([A-Za-z]+)((?:\s+[^>]*?)?)\s*>\s*$")
_CLOSE = re.compile(r"^\s*</([A-Za-z]+)>\s*$")
_HEADING = re.compile(r"^(#{2,4})\s+(.+?)\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_IMG = re.compile(r"^\s*<img\b([^>]*?)/?>\s*$")
_VIDEO = re.compile(r"^\s*<video\b([^>]*)>\s*</video>\s*$")
_ATTR = re.compile(r'([A-Za-z]+)=(?:"([^"]*)"|\{([^}]*)\})')


def _attrs(text: str) -> Dict[str, str]:
    return {
        m.group(1): m.group(2) if m.group(2) is not None else m.group(3)
        for m in _ATTR.finditer(text or "")
    }


def slug(heading: str) -> str:
    """The anchor Mintlify gives a heading."""
    text = re.sub(r"`([^`]*)`", r"\1", heading)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*_]", "", text).strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text)


def _frontmatter(raw: str, path: str) -> Tuple[Dict[str, str], str]:
    match = _FRONTMATTER.match(raw)
    if not match:
        raise ValueError(f"{path} has no frontmatter")
    meta = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip().strip('"')
    if not meta.get("title"):
        raise ValueError(f"{path} has no title in its frontmatter")
    return meta, raw[match.end() :]


#: Where the app bundles the guide's media from (GuideView.tsx imports exactly these).
MEDIA_DIR = "/images/agent-ui/"
MEDIA_TYPES = (".png", ".webm")


def _image(src: str, path: str) -> str:
    if not src.startswith(MEDIA_DIR) or not src.endswith(MEDIA_TYPES):
        raise ValueError(
            f"{path}: the app bundles only {MEDIA_DIR}*{{.png,.webm}}, so it cannot show {src!r}; "
            "move it there or widen the glob in GuideView.tsx and MEDIA_DIR here together"
        )
    if not (DOCS / src.lstrip("/")).is_file():
        raise ValueError(f"{path}: image {src} does not exist")
    return src


def parse(body: str, path: str) -> List[Block]:
    """One page body as a block tree."""
    root: Block = {"type": "root", "children": []}
    stack: List[Tuple[str, Block]] = [("", root)]
    text: List[str] = []
    in_fence: Optional[str] = None

    def flush() -> None:
        md = textwrap.dedent("\n".join(text)).strip("\n")
        text.clear()
        if md.strip():
            stack[-1][1]["children"].append({"type": "md", "md": md})

    for number, line in enumerate(body.splitlines(), 1):
        where = f"{path}:{number}"
        if in_fence:
            text.append(line)
            if line.strip().startswith(in_fence):
                in_fence = None
            continue
        fence = _FENCE.match(line)
        if fence:
            in_fence = fence.group(1)
            text.append(line)
            continue
        heading = _HEADING.match(line)
        if heading and len(stack) == 1:
            flush()
            title = heading.group(2)
            root["children"].append(
                {
                    "type": "heading",
                    "level": len(heading.group(1)),
                    "text": title,
                    "id": slug(title),
                }
            )
            continue
        img = _IMG.match(line)
        if img:
            flush()
            attrs = _attrs(img.group(1))
            block = {
                "type": "image",
                "src": _image(attrs["src"], where),
                "alt": attrs.get("alt", ""),
            }
            if attrs.get("width"):
                block["width"] = int(attrs["width"])
            stack[-1][1]["children"].append(block)
            continue
        video = _VIDEO.match(line)
        if video:
            flush()
            attrs = _attrs(video.group(1))
            stack[-1][1]["children"].append(
                {
                    "type": "video",
                    "src": _image(attrs["src"], where),
                    "poster": _image(attrs["poster"], where),
                }
            )
            continue
        opened = _OPEN.match(line)
        if opened and opened.group(1) in CONTAINERS:
            flush()
            name = opened.group(1)
            block = {"type": CONTAINERS[name], "children": []}
            attrs = _attrs(opened.group(2))
            for key in ("title", "href", "icon", "caption", "cols"):
                if key in attrs:
                    block[key] = int(attrs[key]) if key == "cols" else attrs[key]
            if block["type"] == "note":
                block["kind"] = name.lower()
            stack[-1][1]["children"].append(block)
            stack.append((name, block))
            continue
        closed = _CLOSE.match(line)
        if closed and closed.group(1) in CONTAINERS:
            flush()
            if stack[-1][0] != closed.group(1):
                raise ValueError(
                    f"{where}: </{closed.group(1)}> closes <{stack[-1][0] or 'nothing'}>"
                )
            stack.pop()
            continue
        if re.match(r"^\s*</?[A-Z]", line):
            raise ValueError(
                f"{where}: the in-app guide cannot show {line.strip()!r}; add the tag to util/build_app_guide.py"
            )
        text.append(line)
    flush()
    if len(stack) != 1:
        raise ValueError(f"{path}: <{stack[-1][0]}> is never closed")
    return root["children"]


def pages() -> List[str]:
    nav = json.loads((DOCS / "docs.json").read_text(encoding="utf-8"))

    def find(node: Any) -> Optional[List[str]]:
        if isinstance(node, dict):
            if node.get("group") == GROUP and ROOT_PAGE in node.get("pages", []):
                return [p for p in node["pages"] if isinstance(p, str)]
            node = list(node.values())
        if isinstance(node, list):
            for child in node:
                found = find(child)
                if found:
                    return found
        return None

    found = find(nav)
    if not found:
        raise ValueError(f'docs/docs.json has no "{GROUP}" group holding {ROOT_PAGE}')
    return found


def build() -> str:
    out = []
    for page in pages():
        path = f"docs/{page}.mdx"
        meta, body = _frontmatter((REPO / path).read_text(encoding="utf-8"), path)
        out.append(
            {
                "id": "" if page == ROOT_PAGE else page[len(ROOT_PAGE) + 1 :],
                "title": meta.get("sidebarTitle") or meta["title"],
                "heading": meta["title"],
                "description": meta.get("description", ""),
                "blocks": parse(body, path),
            }
        )
    return (
        json.dumps(
            {"source": "docs/guides/agent-ui", "pages": out},
            indent=1,
            ensure_ascii=False,
        )
        + "\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="exit 1 when the bundle is out of date"
    )
    args = parser.parse_args()
    fresh = build()
    current = BUNDLE.read_text(encoding="utf-8") if BUNDLE.exists() else ""
    if args.check:
        if fresh != current:
            print(
                f"{BUNDLE.relative_to(REPO)} is out of date: run python util/build_app_guide.py",
                file=sys.stderr,
            )
            return 1
        return 0
    BUNDLE.parent.mkdir(parents=True, exist_ok=True)
    BUNDLE.write_text(fresh, encoding="utf-8", newline="\n")
    print(
        f"Wrote {len(json.loads(fresh)['pages'])} pages to {BUNDLE.relative_to(REPO)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
