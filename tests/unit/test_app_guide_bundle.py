# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI's bundled user guide must match the guide pages under docs/."""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _builder():
    spec = importlib.util.spec_from_file_location(
        "build_app_guide", REPO / "util" / "build_app_guide.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bundle_is_current():
    builder = _builder()
    current = builder.BUNDLE.read_text(encoding="utf-8")
    assert builder.build() == current, (
        "src/gaia/apps/webui/src/guide/guide.generated.json is out of date: "
        "run python util/build_app_guide.py"
    )


def test_bundle_follows_the_docs_navigation():
    builder = _builder()
    bundle = json.loads(builder.BUNDLE.read_text(encoding="utf-8"))
    ids = [p["id"] for p in bundle["pages"]]
    expected = [
        "" if p == builder.ROOT_PAGE else p[len(builder.ROOT_PAGE) + 1 :]
        for p in builder.pages()
    ]
    assert ids == expected
    assert ids[:3] == ["", "getting-started", "features"]


def test_every_image_the_bundle_names_exists():
    bundle = json.loads(_builder().BUNDLE.read_text(encoding="utf-8"))

    def media(blocks):
        for block in blocks:
            for key in ("src", "poster"):
                if key in block:
                    yield block[key]
            yield from media(block.get("children", []))

    found = [m for page in bundle["pages"] for m in media(page["blocks"])]
    assert found
    for src in found:
        assert (REPO / "docs" / src.lstrip("/")).is_file(), src


@pytest.mark.parametrize(
    "body, message",
    [
        ('<Accordion title="A">\n\ntext\n', "never closed"),
        ('<Accordion title="A">\n\ntext\n\n</Card>\n', "closes <Accordion>"),
        ("<Mermaid>\n", "cannot show"),
    ],
)
def test_unknown_or_broken_markup_fails_loudly(body, message):
    with pytest.raises(ValueError, match=message):
        _builder().parse(body, "docs/guides/agent-ui/x.mdx")


def test_slug_matches_the_docs_anchors():
    slug = _builder().slug
    assert slug("Cards for recipes, workouts, plans and calculators") == (
        "cards-for-recipes-workouts-plans-and-calculators"
    )
    assert slug("This guide, inside the app") == "this-guide-inside-the-app"
    assert slug("When GAIA's model server runs") == "when-gaias-model-server-runs"
