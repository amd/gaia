# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Analyze snapshots supplied by gaiacpp. No agent, path lookup or tool dispatch."""

import base64
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from gaia.agents.tools.file_tools import analyze_tabular_file
from gaia.native_service import run_service, serve_requests


def analyze(method, params):
    if method != "analyze_data_file":
        raise ValueError("Unsupported data service operation")
    path = Path(params["path"])
    snapshot = base64.b64decode(params["snapshot"], validate=True)
    if path.suffix.lower() == ".xlsx":
        with ZipFile(BytesIO(snapshot)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 64 * 1024**2:
                raise ValueError("Workbook exceeds 64 MiB uncompressed")
    options = params["options"]
    if options.get("analysis_type", "summary") not in (
        "summary",
        "spending",
        "trends",
        "full",
    ):
        raise ValueError("Expected summary, spending, trends or full")
    return analyze_tabular_file(path, snapshot=snapshot, **options)


def serve(reader, writer):
    serve_requests(reader, writer, analyze)


if __name__ == "__main__":
    run_service(serve)
