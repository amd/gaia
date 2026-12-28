# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Prepare public commit titles for learning_references.py, without a model.

Only subjects are retained. The external set uses the GitHub CLI to read
six pages of history per project at a fixed revision. Check the complete
file before writing anything and never replace an existing input.
"""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

GAIA = "e3675c9bdcaaa465773a9e5836de6a131e4cc084"
# Preserve alphabetical order by repository name for a reproducible file.
UPSTREAM = {
    "nodejs/node": "9f4a64fbfc6ceeace5b06f794530b8af88bafca1",
    "pandas-dev/pandas": "e398c4f39b69f77267604d3497d8a5d25175c459",
    "pnpm/pnpm": "08991043ca02981f4050808795716e2282fe3bf9",
    "pytest-dev/pytest": "7e39deb2c29710126057a64899e0770f433b6822",
    "astral-sh/uv": "26bb5c78b06c26b55bf29f766eeb5ab703ad0f1d",
    "microsoft/vscode": "97b635a8255ca02a193f0b871d14739430fa1589",
}
CHECKSUMS = {
    "gaia": "99e21dad125f1ccf8dd6b1b77043db0100f1b1a6db3e303415e22bc32d3f0f08",
    "upstream": "2e680ad2acc7dd69796edca214f3a79673e124256ef1b76c6647f0d9abd51cd8",
}
OMIT = re.compile(
    r"\b(?:cve|security|exploit|auth|injection|malware|secret|password|hmac|"
    r"crypto|attack|passwords|vulnerability)\b",
    re.I,
)


def titles(dataset):
    if dataset == "gaia":
        return subprocess.check_output(
            [
                "git",
                "-c",
                "log.showSignature=false",
                "log",
                "--no-merges",
                "--format=%s",
                "--encoding=utf8",
                "-n",
                "12000",
                GAIA,
            ],
            cwd=Path(__file__).resolve().parents[2],
            timeout=120,
        ).replace(b"\r\n", b"\n")
    if dataset != "upstream":
        raise ValueError("Unknown dataset")
    lines = []
    for repo, revision in UPSTREAM.items():
        for page in range(1, 7):
            values = subprocess.check_output(
                [
                    "gh",
                    "api",
                    f"repos/{repo}/commits?sha={revision}&per_page=100&page={page}",
                    "--jq",
                    r'[.[]|select(.parents|length==1)|.commit.message|split("\n")[0]]',
                ],
                timeout=90,
            )
            lines.extend(s for s in json.loads(values) if not OMIT.search(s))
    return ("\n".join(lines) + "\n").encode()


def prepare(dataset, output):
    if output.exists():
        raise FileExistsError(output)
    data = titles(dataset)
    actual = hashlib.sha256(data).hexdigest()
    if actual != CHECKSUMS[dataset]:
        raise ValueError(
            f"Public subject list changed ({actual}). Keep the pinned input."
        )
    with output.open("xb") as stream:
        stream.write(data)
    print(dataset, len(data.splitlines()), actual)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=tuple(CHECKSUMS))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.dataset, args.output)
