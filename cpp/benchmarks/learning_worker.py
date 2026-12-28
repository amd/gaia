# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Isolated, permissioned real sidecar for coding and script experiments.

The outer Linux driver owns workspaces, grading and measurements. Only this
worker, its three helper modules, the built agent and the selected project
enter the agent sandbox. No grading code or fixture answers enter it.
"""

import json
import resource
import sys
import threading
import time
from http.server import HTTPServer
from pathlib import Path

# The worker starts with python -I, never import from the project under test.
sys.path.insert(0, "/bench")
from learning_bridge import (  # noqa: E402
    LocalModel,
    RequestSizes,
    active_window,
    profile_sizes,
    step_totals,
)
from learning_eval import ScriptReceipts, indexed_passages, query, sidecar  # noqa: E402
from learning_transforms import MODEL, cost  # noqa: E402

ALLOWED = [
    "file_read",
    "file_search",
    "list_files",
    "file_edit",
    "file_write",
    "bash_execute",
    "run_script",
    "git_status",
    "git_diff",
    "git_log",
    "git_show",
    "build_transform",
    "inspect_learned_skills",
]


def permissions(surface):
    if surface == "project":
        return list(ALLOWED)
    if surface == "public_research":
        return ["web_search", "web_fetch", "file_write"]
    reads = ["file_read", "list_files", "file_search"]
    if surface == "read":
        return reads
    if surface == "documents":
        # The sidecar invokes index_document when attaching paths. Removing
        # it leaves the query tool available but the chat index empty.
        return reads + ["index_document", "list_indexed_documents", "query_documents"]
    if surface == "write":
        return reads + ["file_edit", "file_write"]
    if surface == "compute":
        return reads + ["file_edit", "file_write", "bash_execute", "run_script"]
    raise ValueError("Unknown benchmark tool set")


def main():
    if not Path("/bench/request").is_file() or not Path("/project").is_dir():
        raise RuntimeError("Only run inside the benchmark sandbox")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
    resource.setrlimit(resource.RLIMIT_FSIZE, (256 << 20, 256 << 20))
    job = json.loads(Path("/bench/request").read_text(encoding="utf8"))
    approvals = []
    surface = job.get("surface", "project")
    enabled = permissions(surface)
    docs = (
        [str(f) for f in Path("/project").glob("*.pdf")]
        if surface == "documents"
        else []
    )

    def allow(card):
        # The user's home, projects and connectors are never mounted.
        # Only the opt-in public research question can access the web.
        name = card.get("action")
        ok = name in enabled and not card.get("needs_person")
        if surface == "public_research" and name == "file_write":
            ok = ok and card.get("args", {}).get("path") in {
                "/project/research_answers.md",
                "research_answers.md",
                "./research_answers.md",
            }
        approvals.append([name, bool(ok)])
        return bool(ok)

    with HTTPServer(("127.0.0.1", 0), LocalModel) as proxy:
        server = f"http://127.0.0.1:{proxy.server_port}/v1"
        sizes = RequestSizes()
        proxy.observe = sizes
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        begin = time.perf_counter()
        try:
            with sidecar(
                Path("/bench/gaiacpp"),
                server,
                MODEL,
                Path("/state"),
                None if job["learn"] else False,
                tools=enabled,
            ) as agent:
                start = time.perf_counter()
                scripts = ScriptReceipts()
                receipts = []

                def observe(event):
                    scripts(event)
                    if (
                        event.get("tool") == "index_documents"
                        and event["type"] == "tool_result"
                    ):
                        receipts.append(event.get("data"))

                event = query(
                    agent,
                    Path("/project"),
                    job["prompt"],
                    session=job.get("session"),
                    documents=docs,
                    max_steps=job["steps"],
                    on_confirmation=allow,
                    on_tool_event=observe,
                    collect_metered_failures=True,
                )
                row = cost(event, time.perf_counter() - start)
                if window := active_window():
                    row["context_size"] = window
                if surface == "documents":
                    row["indexed_passages"] = indexed_passages(docs, receipts)
                row.update(
                    startup=start - begin,
                    decisions=approvals,
                    scripts=scripts.results,
                    answer=event.get("answer", ""),
                    learning=event.get("learning", {}),
                    failure=event.get("failure"),
                )
                # Store tool names and step numbers without arguments or file contents.
                row["trace"] = [
                    dict(
                        name=t["name"],
                        step=i,
                        seconds=t.get("seconds"),
                        error=bool(t["error"]) if "error" in t else None,
                    )
                    for i, step in enumerate(event["performance"]["conversation"])
                    for t in step["content"]["tools"]
                ]
            row["request_sizes"] = sizes.report()
            row["profile_bytes"] = profile_sizes(Path("/state"))
            row["limits"] = step_totals(Path("/state/stderr.log"))
            Path("/bench/receipt").write_text(json.dumps(row), encoding="utf8")
        finally:
            proxy.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
