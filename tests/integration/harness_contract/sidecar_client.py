# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Call the actual sidecar from the isolated install, through GAIA's daemon."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from gaia.ui.sidecar.daemon_client import acquire_handle


def main(questions):
    agent = acquire_handle("gaia")
    if not questions:
        return agent.proxy().init()

    def query(text):
        body = {
            "query": text,
            "run_id": str(uuid4()),
            "session_id": str(uuid4()),
            "context": [],
        }
        events = agent.proxy().query_stream(body, read_timeout=60)
        return [e["answer"] for e in events if e["type"] == "final"]

    # Loading a local model takes an exclusive lease. Test two turns sharing
    # the already loaded model, whose capacity the client learns from /health.
    assert query("Hello.")
    with ThreadPoolExecutor(max_workers=len(questions)) as threads:
        return list(threads.map(query, questions))


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:])))
