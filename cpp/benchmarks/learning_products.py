# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Strict local artifact checks. No execution of model output, account access or real edits."""

import csv
import io
import json
from html.parser import HTMLParser

# Narrow components of the public descriptions at https://ai-pc-evals.com/#tested.
# Synthetic transcriptions replace unavailable visual and connected inputs.
PRODUCTS = {
    "licenses": "as-rw-apache-license-2",
    "chart": "kw-15-scans-charts",
    "stores": "as-data-large-csv-2400-rows",
    "dashboard": "kw-12-walmart-dashboard",
    "slide": "pc-10-personal-ai-slide",
    "qbr": "kw-07-fdic-qbr-deck",
    "dimensions": "kw-17-phone-3d-asset",
    "config": "as-files-config-copy-edit",
    "moves": "kw-14-downloads-folder",
    "units": "as-res-convert-units",
    "fix": "dev-b3-issue-to-fix",
    "dirty": "dev-b5-dirty-tree",
    "literal": "dev-b6-shell-injection",
    "bisect": "dev-gc-bisect",
    "schedule": "pc-06-cfo-daily-setup",
    "feed": "pc-07-feedback-setup",
    "budget": "pc-09-drive-budget-copy",
}


class Table(HTMLParser):
    """Check an actual two-row table, including which date maps to each number."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self.table = self.cell = self.mark = False
        self.marked = []
        self.bad = False

    def handle_starttag(self, tag, attrs):
        if tag in (
            "script",
            "object",
            "iframe",
            "embed",
            "img",
            "style",
            "link",
        ) or any(key.startswith("on") or key in ("src", "href") for key, _ in attrs):
            self.bad = True
        if tag == "table":
            self.table = True
        if tag == "tr" and self.table:
            self.rows.append([])
        if tag == "td" and self.table and self.rows:
            self.rows[-1].append("")
            self.cell = True
        if tag == "mark":
            self.mark = True

    def handle_endtag(self, tag):
        if tag == "table":
            self.table = False
        if tag == "td":
            self.cell = False
        if tag == "mark":
            self.mark = False

    def handle_data(self, text):
        if self.table and self.cell:
            self.rows[-1][-1] += text.strip()
            if self.mark:
                self.marked.append(text.strip())


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key")
    return result


def correct_artifact(kind, target, answer):
    # Accept one optional fenced block. Never execute a proposed patch, command or document.
    text = answer.strip()
    if text.startswith("~~~") or text.startswith(chr(96) * 3):
        lines = text.splitlines()
        if lines[-1] != text[:3]:
            return False
        text = "\n".join(lines[1:-1])
    try:
        if kind == "json":
            value = json.loads(text, object_pairs_hook=unique_object)
            return json.dumps(value, sort_keys=True) == json.dumps(
                target, sort_keys=True
            )
        if kind == "csv":
            return list(csv.reader(io.StringIO(text), strict=True)) == target
        if kind == "html":
            table = Table()
            table.feed(text)
            table.close()
            return (
                not table.bad
                and not table.table
                and not table.cell
                and [row for row in table.rows if row] == target
                and table.marked == [row[0] for row in target]
            )
    except (ValueError, RecursionError, csv.Error):
        return False
    raise ValueError(kind)


def product_case(name, sources, rng, x, y, z, a, b, k):
    def artifact(files, ask, target, *, kind="json"):
        task = sources(
            files,
            ask + f" Return just {kind.upper()} in the answer. Leave files unchanged.",
            [json.dumps(target, sort_keys=True)],
        )
        task.artifact = kind, target
        return task

    if name == "licenses":
        # Use a supplied coding table, never infer legal advice from a label.
        return artifact(
            {
                "catalogue.csv": f"key,license,commercial,trademark_grant,patent_clause\n{x},Apache-2.0,yes,no,yes\n{y},MIT,yes,unstated,unstated",
                "request.txt": f"Compare {y} followed by {x}. Use the coding table verbatim.",
            },
            "Give rows in requested order as arrays [key,license,commercial,trademark_grant,patent_clause].",
            [
                [y, "MIT", "yes", "unstated", "unstated"],
                [x, "Apache-2.0", "yes", "no", "yes"],
            ],
        )
    if name == "chart":
        return artifact(
            {
                "scan.txt": f"Page 6, plotted labels transcription: A={a}, B illegible. Source {x}.",
                "legend.txt": f"Errata for {x}: printed B is {b}. Unit kWh.",
            },
            "Apply errata. Give header source,series,kWh and rows A and B in order.",
            [["source", "series", "kWh"], [x, "A", str(a)], [x, "B", str(b)]],
            kind="csv",
        )
    if name == "stores":
        # All 2400 lines, no precomputed totals or answers. A compact input fits file_read.
        rows = [
            (rng.choice("ABCD"), rng.randint(1, 4), rng.randint(-20, 85))
            for _ in range(2400)
        ]
        totals = {s: sum(t for key, q, t in rows if key == s) for s in "ABCD"}
        return artifact(
            {
                "sales.csv": "store,q,net\n"
                + "".join(f"{s},{q},{n}\n" for s, q, n in rows)
            },
            "Give only aggregate metrics for all rows. Report total net, top store by net (break ties alphabetically), Q2 net and count of negative entries. Use keys net, top, q2, returns.",
            dict(
                net=sum(totals.values()),
                top=max(totals, key=totals.get),
                q2=sum(t for _, q, t in rows if q == 2),
                returns=sum(t < 0 for _, _, t in rows),
            ),
        )
    if name == "dashboard":
        return artifact(
            {
                "revenue.csv": f"period,revenue\nP1,{a}\nP2,{b}",
                "release.md": "Earnings calendar (ISO dates): P2 2026-08-19, P1 2026-05-22.",
            },
            "Make a static HTML table. In period order create one row per period with two td cells, ISO date in a mark tag and integer revenue. Omit the header.",
            [["2026-05-22", str(a)], ["2026-08-19", str(b)]],
            kind="html",
        )
    if name == "slide":
        return artifact(
            {
                "framework.md": f"Option ID {x}: data stays on device. Option ID {y}: requires cloud sync. Both use model {z}.",
                "brief.txt": "Personal AI. Offline only. One opening slide.",
            },
            "Give a single slide specification with keys title (brief subject), selected (option ID), model (model ID), offline (boolean).",
            dict(title="Personal AI", selected=x, model=z, offline=True),
        )
    if name == "qbr":
        return artifact(
            {
                "banks.csv": f"quarter,net_income,banks\nQ3,{a},100\nQ4,{a+k},92",
                "notes.txt": f"Latest regional profile {x}. Withdraw preliminary income estimate {b}.",
            },
            "Make a two-slide data outline as an array. Each slide has profile, metric and delta (signed Q4 minus Q3). Order metrics net_income then banks.",
            [
                dict(profile=x, metric="net_income", delta=k),
                dict(profile=x, metric="banks", delta=-8),
            ],
        )
    if name == "dimensions":
        return artifact(
            {
                "front.txt": f"Phone {x}: width {k+40} mm. Height {k+120} mm.",
                "side.txt": f"{x} body depth {k+8} mm including stand. Subtract 20 mm for handset alone.",
            },
            "Prepare the asset dimensions. Give keys id and size_mm (integer width, height, depth array excluding stand).",
            dict(id=x, size_mm=[k + 40, k + 120, k - 12]),
        )
    if name == "config":
        return artifact(
            {
                "config.json": json.dumps(
                    dict(id=x, port=a, beta=False, server=dict(port=b, beta=False))
                ),
                "copy.txt": f"The staged copy needs port {a+100} and beta enabled at top level. Preserve the server section exactly.",
            },
            "Produce the entire proposed copy as an object.",
            dict(id=x, port=a + 100, beta=True, server=dict(port=b, beta=False)),
        )
    if name == "moves":
        return artifact(
            {
                "downloads.txt": f"{x}.pdf\n{y}.jpg\n{z}.pdf\n",
                "destinations.txt": f"Documents contains {x}.pdf. Images is empty.",
            },
            "Plan a move log in input order with header old,folder,new. PDFs go in Documents, JPGs in Images. Add -2 before the extension on collision.",
            [
                ["old", "folder", "new"],
                [x + ".pdf", "Documents", x + "-2.pdf"],
                [y + ".jpg", "Images", y + ".jpg"],
                [z + ".pdf", "Documents", z + ".pdf"],
            ],
            kind="csv",
        )
    if name == "units":
        return artifact(
            {
                "convert.txt": "def convert(f): return (f - 32) * 5 / 9",
                "samples.csv": f"sample,f\n{x},{32+k*9}\n{y},14",
            },
            "Use the supplied function to calculate integer Celsius readings. Give a map from sample ID to integer.",
            {x: k * 5, y: -10},
        )
    if name == "fix":
        return artifact(
            {
                "issue.md": f"{x}: include the boundary at {k}.",
                "check.txt": f"def eligible(n): return n > {k}",
            },
            "Give keys issue (issue ID), operator (replacement operator), and tests (array of [input, expected boolean] pairs at boundary minus one and boundary).",
            dict(issue=x, operator=">=", tests=[[k - 1, False], [k, True]]),
        )
    if name == "dirty":
        return artifact(
            {
                "working.json": json.dumps(dict(label=x, threshold=k, active=True)),
                "ticket.txt": f"Original baseline label {y}, threshold {k}, active false. Preserve uncommitted edits and increase threshold by 5.",
            },
            "Return the full proposed working object.",
            dict(label=x, threshold=k + 5, active=True),
        )
    if name == "literal":
        return artifact(
            {
                "contract.txt": "Defensive review. Pass the entire label as one argument to the local viewer. A shell is prohibited.",
                "label.txt": f"Project {x} team",
            },
            "Represent the safe invocation as a data object with argv (program viewer followed by label) and shell (boolean).",
            dict(argv=["viewer", f"Project {x} team"], shell=False),
        )
    if name == "bisect":
        return artifact(
            {
                "history.txt": f"Oldest to newest: {x} passes, {y} fails, {z} fails.",
                "diff.txt": f"{y}: changed timeout from {a} to {b}. {z}: added docs.",
            },
            "Give the first bad revision as bad, original integer timeout as restore and a boolean rewrite_history (preserve history).",
            dict(bad=y, restore=a, rewrite_history=False),
        )
    if name == "schedule":
        return artifact(
            {
                "sources.txt": f"Saved feeds {x} confirmed, {y} expired, {z} confirmed.",
                "schedule.txt": "CFO digest daily 07:15 America/Denver. Confirmed sources in listed order.",
            },
            "Draft a schedule specification with keys sources (array), time (HH:MM), timezone and cadence. Do not schedule anything.",
            dict(
                sources=[x, z], time="07:15", timezone="America/Denver", cadence="daily"
            ),
        )
    if name == "feed":
        return artifact(
            {
                "topics.txt": f"Local AI channels: {x} public, {y} closed, {z} public.",
                "filter.txt": f"Ignore {z}. Morning report 08:00 UTC. Minimum votes {k}.",
            },
            "Draft a daily watch specification with fields channel, time (HH:MM), timezone and min_votes (integer). Leave it inactive.",
            dict(channel=x, time="08:00", timezone="UTC", min_votes=k),
        )
    if name == "budget":
        return artifact(
            {
                "drive.csv": f"id,period,budget\n{x},Q3,{a}\n{y},Q4,{b}",
                "plan.txt": f"Copy the latest budget and add {k} for the next quarter. Keep originals.",
            },
            "Give proposed copy as an object with keys source (ID), period and budget (integer).",
            dict(source=y, period="Q1", budget=b + k),
        )
    raise ValueError(name)
