# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Compare GAIA's built-in DuckDuckGo search with the Keenable search connector.

Both engines run through GAIA's own code: ``WebClient.search_duckduckgo`` and
the connector path ``search_web`` falls back to (``_mcp_connector_search`` on
the ``mcp-keenable`` catalog spec). Neither needs a key.

Three steps, each reading the previous step's file in ``--out``:

    python eval/search_compare/compare.py run      # live searches + page fetch
    python eval/search_compare/compare.py judge    # blind relevance judging
    python eval/search_compare/compare.py report   # tables (markdown)

``judge`` shows the judge both result lists as "List A" / "List B" in a seeded
random order, with no engine names, and pipes each batch to ``--judge-cmd``
(default ``claude -p``) on stdin. Any command that reads a prompt on stdin and
prints an answer works.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shlex
import statistics
import subprocess
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "src"))

RESULTS = 10  # results kept per engine; relevance is judged on the top 5
JUDGED = 5
BATCH = 10
BOTH = "all, both answered"


def _load_queries() -> List[Dict[str, str]]:
    return json.loads((HERE / "queries.json").read_text(encoding="utf-8"))["queries"]


class _Manager:
    """The slice of MCPClientManager that ``_mcp_connector_search`` reads."""

    def __init__(self, spec_id: str, client):
        self._id, self._client = spec_id, client

    def get_client(self, name):
        return self._client if name == self._id else None

    def failure(self, _name):
        return None


class _Agent:
    def __init__(self, manager):
        self._mcp_manager = manager

    @staticmethod
    def _active_mcp_servers(manager):
        return [manager._id]  # pylint: disable=protected-access


def _timed(fn):
    start = time.perf_counter()
    try:
        return fn(), None, time.perf_counter() - start
    except Exception as e:  # pylint: disable=broad-exception-caught
        return None, f"{type(e).__name__}: {e}", time.perf_counter() - start


def cmd_run(args) -> None:
    import gaia.connectors.catalog.mcp_servers  # noqa: F401  # pylint: disable=unused-import
    from gaia.agents.tools.browser_tools import _mcp_connector_search
    from gaia.connectors.registry import REGISTRY
    from gaia.mcp.client.mcp_client import MCPClient, mcp_tool_error
    from gaia.web.client import WebClient

    spec = REGISTRY.get("mcp-keenable")
    client = MCPClient.from_config(
        spec.id, {"command": spec.mcp_command, "args": list(spec.mcp_args)}, timeout=60
    )
    if not client.connect():
        raise SystemExit(f"Keenable MCP server did not start: {client.last_error}")
    agent = _Agent(_Manager(spec.id, client))
    web = WebClient()

    rows = []
    try:
        for q in _load_queries():
            ddg, ddg_err, ddg_s = _timed(
                lambda: web.search_duckduckgo(q["query"], num_results=RESULTS)
            )
            kee, kee_err, kee_s = _timed(
                lambda: _mcp_connector_search(agent, spec, q["query"], RESULTS)
            )
            fetch = None
            if kee:
                res, err, secs = _timed(
                    lambda: client.call_tool(
                        "fetch_page_content", {"url": kee[0]["url"], "max_chars": 2000}
                    )
                )
                err = err or (mcp_tool_error(res) if res else None)
                text = "".join(
                    c.get("text", "") for c in (res or {}).get("content") or []
                )
                fetch = {"ok": not err and bool(text.strip()), "error": err, "s": secs}
            rows.append(
                {
                    **q,
                    "ddg": {"results": ddg, "error": ddg_err, "s": ddg_s},
                    "keenable": {"results": kee, "error": kee_err, "s": kee_s},
                    "keenable_fetch": fetch,
                }
            )
            print(
                f"{q['id']:10} ddg={len(ddg or [])}/{ddg_s:.1f}s{' ERR' if ddg_err else ''} "
                f"keenable={len(kee or [])}/{kee_s:.1f}s{' ERR' if kee_err else ''}",
                flush=True,
            )
    finally:
        client.disconnect()
        web.close()
    out = {"run_date": date.today().isoformat(), "rows": rows}
    (args.out / "runs.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )


_PROMPT = """You are judging web search results. Today is {today}.
For each query below you get two result lists, List A and List B (top {n} each,
in rank order). Judge each list on its own merits.

For each list give:
- "relevant": the 1-based ranks of results that answer the query or are a page a
  person asking it would want to open.
- "junk": ranks that are spam, SEO filler, unrelated, or a dead/empty listing.
For queries marked RECENT, also give "fresh": true when at least one of the top 3
is about the current ({today}) instance of the event, false otherwise.

Answer with JSON only, no prose:
{{"<query id>": {{"A": {{"relevant": [..], "junk": [..], "fresh": bool}}, "B": {{...}}}}, ...}}
("fresh" only for RECENT queries.)

{items}"""


def _render(results: Optional[List[Dict[str, str]]]) -> str:
    if not results:
        return "  (no results)"
    return "\n".join(
        f"  {i}. {r.get('title', '')[:150]}\n     {r['url'][:200]}\n     "
        f"{(r.get('snippet') or '')[:300]}"
        for i, r in enumerate(results[:JUDGED], 1)
    )


def _parse_json(text: str) -> Dict[str, Any]:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError(f"judge answer has no JSON: {text[:300]}")
    return json.loads(match.group(0))


def cmd_judge(args) -> None:
    run = json.loads((args.out / "runs.json").read_text(encoding="utf-8"))
    rng = random.Random(args.seed)
    order = {}
    for row in run["rows"]:
        a_is_ddg = rng.random() < 0.5
        order[row["id"]] = "ddg" if a_is_ddg else "keenable"
    verdicts: Dict[str, Any] = {}
    rows = run["rows"]
    for start in range(0, len(rows), BATCH):
        items = []
        for row in rows[start : start + BATCH]:
            a = "ddg" if order[row["id"]] == "ddg" else "keenable"
            b = "keenable" if a == "ddg" else "ddg"
            tag = " (RECENT)" if row["category"] == "recent" else ""
            items.append(
                f"### {row['id']}{tag}: {row['query']}\nList A:\n"
                f"{_render(row[a]['results'])}\nList B:\n{_render(row[b]['results'])}\n"
            )
        prompt = _PROMPT.format(today=run["run_date"], n=JUDGED, items="\n".join(items))
        answer = subprocess.run(
            shlex.split(args.judge_cmd),
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout
        verdicts.update(_parse_json(answer))
        print(f"judged {min(start + BATCH, len(rows))}/{len(rows)}", flush=True)
    unblinded = {}
    for qid, v in verdicts.items():
        a = order[qid]
        b = "keenable" if a == "ddg" else "ddg"
        unblinded[qid] = {a: v.get("A", {}), b: v.get("B", {})}
    (args.out / "judgments.json").write_text(
        json.dumps(
            {"seed": args.seed, "order": order, "verdicts": unblinded}, indent=1
        ),
        encoding="utf-8",
    )


def _norm(url: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}".lower()


def _pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "-"


def _latency(values: List[float]) -> str:
    if not values:
        return "-"
    values = sorted(values)
    p95 = values[min(len(values) - 1, round(0.95 * (len(values) - 1)))]
    return f"{statistics.median(values):.1f}s / {p95:.1f}s"


def cmd_report(args) -> None:
    run = json.loads((args.out / "runs.json").read_text(encoding="utf-8"))
    judged = json.loads((args.out / "judgments.json").read_text(encoding="utf-8"))
    verdicts = judged["verdicts"]
    categories = sorted({r["category"] for r in run["rows"]}) + ["all", BOTH]
    stats: Dict[str, Dict[str, Dict[str, Any]]] = {}
    per_query = []
    for row in run["rows"]:
        v = verdicts.get(row["id"], {})
        ddg_urls = {_norm(r["url"]) for r in row["ddg"]["results"] or []}
        kee_urls = {_norm(r["url"]) for r in row["keenable"]["results"] or []}
        line = {"id": row["id"], "category": row["category"], "query": row["query"]}
        both = all(
            row[e]["results"] and not row[e]["error"] for e in ("ddg", "keenable")
        )
        buckets = (row["category"], "all") + ((BOTH,) if both else ())
        for eng, other in (("ddg", kee_urls), ("keenable", ddg_urls)):
            res = row[eng]["results"] or []
            rel = [i for i in v.get(eng, {}).get("relevant", []) if i <= len(res)]
            junk = [i for i in v.get(eng, {}).get("junk", []) if i <= len(res)]
            unique = sum(1 for i in rel if _norm(res[i - 1]["url"]) not in other)
            line[eng] = {
                "ok": bool(res) and not row[eng]["error"],
                "error": row[eng]["error"],
                "top3": sum(1 for i in rel if i <= 3),
                "top5": len(rel),
                "junk": len(junk),
                "unique": unique,
                "fresh": v.get(eng, {}).get("fresh"),
                "s": row[eng]["s"],
            }
            for cat in buckets:
                s = stats.setdefault(cat, {}).setdefault(
                    eng,
                    {
                        "n": 0,
                        "ok": 0,
                        "hit3": 0,
                        "p3": 0,
                        "useful": 0,
                        "junk": 0,
                        "shown": 0,
                        "unique": 0,
                        "fresh": 0,
                        "fresh_n": 0,
                        "lat": [],
                    },
                )
                s["n"] += 1
                s["ok"] += line[eng]["ok"]
                s["hit3"] += line[eng]["top3"] > 0
                s["p3"] += line[eng]["top3"]
                s["useful"] += line[eng]["top5"] > 0
                s["junk"] += line[eng]["junk"]
                s["shown"] += min(len(res), JUDGED)
                s["unique"] += unique
                if row["category"] == "recent":
                    s["fresh_n"] += 1
                    s["fresh"] += bool(line[eng]["fresh"])
                if line[eng]["ok"]:
                    s["lat"].append(row[eng]["s"])
        per_query.append(line)

    print(
        f"Run {run['run_date']}, {len(run['rows'])} queries, judge seed {judged['seed']}.\n"
    )
    print(
        "| Category | Engine | Answered | Relevant in top 3 | Precision@3 | Useful in top 5 | Junk (of shown) | Relevant & not in other's top 10 | Fresh (recent) | Latency median / p95 |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|")
    for cat in categories:
        for eng, label in (("ddg", "DuckDuckGo"), ("keenable", "Keenable")):
            s = stats[cat][eng]
            fresh = _pct(s["fresh"], s["fresh_n"]) if s["fresh_n"] else "-"
            print(
                f"| {cat} | {label} | {_pct(s['ok'], s['n'])} | {_pct(s['hit3'], s['n'])} | "
                f"{s['p3'] / (3 * s['n']):.2f} | {_pct(s['useful'], s['n'])} | "
                f"{_pct(s['junk'], s['shown'])} | {s['unique']} | {fresh} | {_latency(s['lat'])} |"
            )
    fetches = [r["keenable_fetch"] for r in run["rows"] if r["keenable_fetch"]]
    print(
        f"\nKeenable fetch_page_content on its own top result: "
        f"{sum(f['ok'] for f in fetches)}/{len(fetches)} returned page text."
    )
    print("\n<details><summary>Per query</summary>\n")
    print(
        "| id | query | DDG top3 / top5 / junk | Keenable top3 / top5 / junk | errors |"
    )
    print("|---|---|---|---|---|")
    for line in per_query:
        d, k = line["ddg"], line["keenable"]
        errs = "; ".join(
            f"{n}: {e[:80]}"
            for n, e in (("DDG", d["error"]), ("Keenable", k["error"]))
            if e
        )
        print(
            f"| {line['id']} | {line['query']} | {d['top3']} / {d['top5']} / {d['junk']} | "
            f"{k['top3']} / {k['top5']} / {k['junk']} | {errs} |"
        )
    print("\n</details>")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("run", "judge", "report"))
    parser.add_argument(
        "--out", type=Path, default=REPO / "eval" / "results" / "search_compare"
    )
    parser.add_argument("--judge-cmd", default="claude -p")
    parser.add_argument("--seed", type=int, default=8125)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    {"run": cmd_run, "judge": cmd_judge, "report": cmd_report}[args.step](args)


if __name__ == "__main__":
    main()
