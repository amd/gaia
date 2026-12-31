# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Generate file tasks of the kind the student gets stuck on, with the facts a right answer states.

Six families: pdf, xlsx, sweep (many files, odd names), csv (a messy export), docx, two
(reconcile two files). Each task is a folder NAME/ with work/ (the input files),
prompt.md (with a {workdir} placeholder) and task.json: {"family", "expect"}, where
expect is a list of facts, each a list of accepted spellings. An answer passes when every
fact has one spelling in it (see stuck_to_sft.states).

Task FAMILY-i is the same for a given i whatever N or --first, so disjoint index ranges
give disjoint sets: keep one range for recording and another for the held-out test.
The content is made up here, so none of it overlaps ai-pc-evals.
Needs reportlab (pdf), python-docx (docx) and openpyxl (xlsx, two).

usage: make_stuck_tasks.py OUT_DIR [N_PER_FAMILY] [--first I] [--families pdf,csv,...]
"""

import argparse
import csv
import json
import random
from pathlib import Path

PEOPLE = [
    "Ines",
    "Marek",
    "Yuki",
    "Lior",
    "Tomas",
    "Asha",
    "Deniz",
    "Olu",
    "Petra",
    "Rafael",
    "Sanna",
    "Wen",
]
FIRMS = [
    "Northgate Foundry",
    "Calder Textiles",
    "Harrow Optics",
    "Pinecrest Dairy",
    "Solvay Marine",
    "Quill Robotics",
    "Tamar Ceramics",
    "Ostrava Glass",
    "Bexley Polymers",
    "Larkin Freight",
]
ITEMS = [
    "valves",
    "gaskets",
    "pallets",
    "filters",
    "bearings",
    "cables",
    "lenses",
    "drums",
    "seals",
    "fans",
]
REGIONS = ["North", "South", "East", "West", "Central", "Coastal"]
MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]


def pdf(path, pages, compress):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4, pageCompression=compress)
    for lines in pages:
        y = 800
        for line in lines:
            c.drawString(50, y, line)
            y -= 18
        c.showPage()
    c.save()


def workdir(out, name):
    w = out / name / "work"
    w.mkdir(parents=True)
    return w


def save(out, name, prompt, expect, family):
    d = out / name
    (d / "task.json").write_text(
        json.dumps({"family": family, "expect": expect}, indent=1), encoding="utf-8"
    )
    (d / "prompt.md").write_text(prompt, encoding="utf-8")


def t_pdf(out, i, r):
    name = f"pdf-{i:02d}"
    w = workdir(out, name)
    firm, auditor = r.choice(FIRMS), r.choice(PEOPLE)
    score, crit = r.randint(48, 93), r.randint(1, 4)
    bay, lot = r.randint(2, 9), f"{r.choice('RKTM')}-{r.randint(1000, 9999)}"
    due = f"2026-{r.randint(1, 12):02d}-{r.randint(1, 28):02d}"
    fname = r.choice(
        [
            "audit_report.pdf",
            "site_inspection.pdf",
            "quality_review.pdf",
            "vendor_assessment.pdf",
        ]
    )
    pdf(
        w / fname,
        [
            [
                f"QUALITY AUDIT - {firm.upper()}",
                f"Auditor: {auditor}. Overall score: {score}/100.",
                f"Critical findings: {crit}.",
                "Scope: receiving, storage, final inspection.",
            ],
            [
                "FINDINGS",
                f"1. No lot traceability for batch {lot}.",
                f"2. Unlabelled storage in Bay {bay}.",
                f"Corrective actions are due by {due}.",
                "Shipping stays on hold until the actions are verified.",
            ],
        ],
        i % 2,
    )
    prompt = (
        f"The file is in {{workdir}}. Read {fname} and tell me: the overall score, "
        "how many critical findings there are, which batch has no lot traceability, "
        "and the date the corrective actions are due."
    )
    save(out, name, prompt, [[f"{score}"], [f"{crit}"], [lot], [due]], "pdf")


def t_xlsx(out, i, r):
    import openpyxl

    name = f"xlsx-{i:02d}"
    w = workdir(out, name)
    wb = openpyxl.Workbook()
    s1 = wb.active
    s1.title = "Monthly Summary"
    s1.append([f"{r.choice(FIRMS)} - 2025 monthly summary"])
    s1.append([])
    s1.append(["Month", "Orders", "Returns"])
    orders = [r.randint(120, 900) for _ in MONTHS]
    for m, o in zip(MONTHS, orders):
        s1.append([m, o, r.randint(0, 40)])
    second = r.choice(["Region Breakdown", "By Product", "Team Totals"])
    s2 = wb.create_sheet(second)
    s2.append([f"{second} (units)"])
    s2.append([])
    s2.append(["Name", "Change"])
    keys = r.sample(REGIONS + ITEMS, r.randint(5, 8))
    vals = [r.choice([-1, 1, 1]) * r.randint(15, 400) for _ in keys]
    if all(v > 0 for v in vals):
        vals[0] = -vals[0]
    for k, v in zip(keys, vals):
        s2.append([k, v])
    fname = r.choice(
        ["operations_2025.xlsx", "yearly_figures.xlsx", "summary_book.xlsx"]
    )
    wb.save(w / fname)
    worst = min(zip(vals, keys))[1]
    prompt = (
        f"The file is in {{workdir}}. Using {fname}: 1. On the Monthly Summary sheet, "
        f"what is the total of Orders for the year? 2. On the {second} sheet, how many "
        "names are listed, what is the net Change across them, and which name has the "
        "biggest drop?"
    )
    expect = [[f"{sum(orders)}"], [f"{len(keys)}"], [f"{sum(vals)}"], [worst]]
    save(out, name, prompt, expect, "xlsx")


def t_sweep(out, i, r):
    name = f"sweep-{i:02d}"
    w = workdir(out, name)
    marker = r.choice(["FIXME(ops)", "REVIEW(legal)", "ACTION(qa)", "HOLD(finance)"])
    n = r.randint(40, 70)
    (w / "notes").mkdir()
    hits = sorted(r.sample(range(1, n + 1), r.randint(5, 9)))
    urgent = r.choice(hits)
    task = r.choice(
        [
            "renew the signing key",
            "call the customs broker",
            "replace the cold-room sensor",
            "refund order 7741",
            "archive the March ledger",
        ]
    )
    for k in range(1, n + 1):
        body = f"Note {k:03d}\nowner: {r.choice(PEOPLE)}\nstatus: ok\n"
        if k in hits:
            note = f"URGENT {task}" if k == urgent else f"low tidy item {k}"
            body += f"{marker}: {note}\n"
        (w / "notes" / f"note_{k:03d}.txt").write_text(body, encoding="utf-8")
    (w / "odd").mkdir()
    amp = r.choice(["sales & ops.txt", "R&D plan.txt", "terms & fees.txt"])
    acc = r.choice(["café_menü.txt", "señor_notas.txt", "naïve_résumé.txt"])
    total = r.randint(10, 99) * 100
    who = r.choice(["Zoë Ångström", "Jürgen Müller", "Renée Dvořák"])
    (w / "odd" / amp).write_text(f"Approved total: {total} EUR\n", encoding="utf-8")
    (w / "odd" / acc).write_text(f"Contact: {who}\n", encoding="utf-8")
    (w / "odd" / "draft (final) v3.txt").write_text(
        "Nothing to see.\n", encoding="utf-8"
    )
    prompt = (
        "The files are in {workdir}. 1. In the notes folder, how many files contain "
        f"the exact text {marker}? Which one is marked URGENT and what does it say? "
        "2. Give me the exact file names in the odd folder. 3. What does the file with "
        "the & in its name say, and what is the exact line in the one with accents?"
    )
    expect = [
        [f"{len(hits)}"],
        [f"note_{urgent:03d}"],
        [task],
        [amp],
        [acc],
        [f"{total}"],
        [who],
    ]
    save(out, name, prompt, expect, "sweep")


def t_csv(out, i, r):
    name = f"csv-{i:02d}"
    w = workdir(out, name)
    rows, total, bad = [], 0, 0
    by_region = {}
    for k in range(r.randint(25, 45)):
        reg, qty, price = r.choice(REGIONS), r.randint(1, 30), r.randint(5, 80)
        roll = r.random()
        if roll < 0.12:
            rows.append([f"O{k:03d}", reg, "n/a", price])
            bad += 1
            continue
        if roll < 0.2:
            rows.append([f"O{k:03d}", reg])
            bad += 1
            continue
        rows.append([f"O{k:03d}", reg, qty, price])
        total += qty * price
        by_region[reg] = by_region.get(reg, 0) + qty * price
    with open(w / "orders.csv", "w", newline="", encoding="utf-8") as f:
        f.write("# exported by the warehouse tool\n")
        wr = csv.writer(f, delimiter=";")
        wr.writerow(["order", "region", "qty", "unit_price"])
        wr.writerows(rows)
    top = max(by_region, key=by_region.get)
    prompt = (
        "The file is in {workdir}. orders.csv is a messy export. Work out the total "
        "revenue (qty times unit_price) over the rows that are complete and numeric, "
        "say how many rows you had to skip, and name the region with the highest "
        "revenue."
    )
    save(out, name, prompt, [[f"{total}"], [f"{bad}"], [top]], "csv")


def t_docx(out, i, r):
    import docx

    name = f"docx-{i:02d}"
    w = workdir(out, name)
    firm, lead = r.choice(FIRMS), r.choice(PEOPLE)
    budget, weeks = r.randint(12, 95) * 1000, r.randint(4, 30)
    risk = r.choice(
        [
            "a single supplier for the housing",
            "no backup for the test rig",
            "the firmware freeze date",
            "customs delays at the port",
        ]
    )
    d = docx.Document()
    d.add_heading(f"Project brief: {firm}", 1)
    d.add_paragraph(
        f"Project lead: {lead}. Approved budget: {budget} EUR. "
        f"Planned duration: {weeks} weeks."
    )
    d.add_heading("Risks", 2)
    d.add_paragraph(f"The main risk is {risk}.")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Milestone", "Week"
    ms = [
        ("Design freeze", r.randint(1, 5)),
        ("Pilot run", r.randint(6, 12)),
        ("Launch", weeks),
    ]
    for a, b in ms:
        c = t.add_row().cells
        c[0].text, c[1].text = a, str(b)
    fname = r.choice(["project_brief.docx", "kickoff_notes.docx", "plan_summary.docx"])
    d.save(w / fname)
    prompt = (
        f"The file is in {{workdir}}. From {fname}: who leads the project, what is the "
        "approved budget, what is the main risk, and in which week is the pilot run?"
    )
    pilot = ms[1][1]
    expect = [
        [lead],
        [f"{budget}"],
        [risk],
        [f"week {pilot}", f"Week {pilot}", f"{pilot}"],
    ]
    save(out, name, prompt, expect, "docx")


def t_two(out, i, r):
    import openpyxl

    name = f"two-{i:02d}"
    w = workdir(out, name)
    ids = [f"INV-{r.randint(1000, 9999)}" for _ in range(r.randint(10, 16))]
    ids = list(dict.fromkeys(ids))
    amounts = {k: r.randint(50, 2000) for k in ids}
    missing = r.sample(ids, 2)
    changed = r.choice([k for k in ids if k not in missing])
    with open(w / "ledger.csv", "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(["invoice", "amount"])
        for k in ids:
            wr.writerow([k, amounts[k]])
    wb = openpyxl.Workbook()
    wb.active.title = "Cover"
    wb.active.append(["Bank export - see the Payments sheet"])
    s = wb.create_sheet("Payments")
    s.append(["invoice", "paid"])
    delta = r.randint(5, 90)
    for k in ids:
        if k in missing:
            continue
        s.append([k, amounts[k] - delta if k == changed else amounts[k]])
    wb.save(w / "bank.xlsx")
    prompt = (
        "The files are in {workdir}. Compare ledger.csv with the Payments sheet of "
        "bank.xlsx. Which invoices are in the ledger but were never paid, and which "
        "invoice was paid a different amount than the ledger says, and by how much?"
    )
    expect = [[missing[0]], [missing[1]], [changed], [f"{delta}"]]
    save(out, name, prompt, expect, "two")


FAMILIES = {
    "pdf": t_pdf,
    "xlsx": t_xlsx,
    "sweep": t_sweep,
    "csv": t_csv,
    "docx": t_docx,
    "two": t_two,
}


def make_task(out, family, i):
    """Write task FAMILY-i under out; its seed depends only on (family, i)."""
    fi = list(FAMILIES).index(family)
    FAMILIES[family](Path(out), i, random.Random(1000 * fi + i + 77))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("n", nargs="?", type=int, default=10, help="tasks per family")
    ap.add_argument("--first", type=int, default=0, help="index of the first task")
    ap.add_argument("--families", default=",".join(FAMILIES))
    a = ap.parse_args()
    fams = [f for f in a.families.split(",") if f]
    unknown = [f for f in fams if f not in FAMILIES]
    if unknown:
        ap.error(f"unknown families {unknown}; choose from {','.join(FAMILIES)}")
    if a.first < 0 or a.first + a.n > 1000:
        ap.error("task indexes must be 0-999 so two families never share a seed")
    out = Path(a.out)
    for fam in fams:
        for i in range(a.first, a.first + a.n):
            make_task(out, fam, i)
    print(f"{len(fams) * a.n} tasks -> {out}")


if __name__ == "__main__":
    main()
