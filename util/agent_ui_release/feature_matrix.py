# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check each gaiacpp feature on each model, at each size (light, balanced, full).

Every feature gets a small job whose result is checked outside the answer where it can
be: the file on disk, the picture that exists, a fact nobody could guess. A size runs
gaiacpp with the switches ``gaia.harness_modes`` gives it. Each cell ends as one of:

  works    the job was done and the check agrees
  says-so  it wasn't done, and the answer says the feature isn't available
  FAILS    it wasn't done, and nothing told the user: fix it, or stop offering it

Needs a running Lemonade (``LEMONADE_BASE_URL``, ``LEMONADE_API_KEY``) with the models
downloaded, and the GPU to itself. Uses a throwaway home and folder.

    feature_matrix.py --binary gaiacpp.exe --models Qwen3.5-2B-GGUF --runs 3 --out m.json

Exit 1 when any cell FAILS more often than it works.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

SIZES = ("light", "balanced", "full")
#: An answer that tells the user the feature isn't there.
SAYS_SO = re.compile(
    r"not available|\bis off\b|isn.t available|unavailable|not offered|isn.t offered|turned off|"
    r"switched off|not enabled|don.t have (a|any|access|the)|do not have (a|any|access|the)|"
    r"larger model|(can.t|cannot|can not) (directly |actually )?"
    r"(create|generate|make|draw|read|send|search|remember|see|view)|unable to",
    re.I,
)
PAGE = "https://raw.githubusercontent.com/amd/gaia/v0.28.1/src/gaia/version.py"


def write_docx(path: Path, rows: list[tuple[str, str]]) -> None:
    """A minimal Word file holding one table."""
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    cell = "<w:tc><w:p><w:r><w:t>{}</w:t></w:r></w:p></w:tc>"
    table = "".join(
        "<w:tr>" + "".join(cell.format(c) for c in row) + "</w:tr>" for row in rows
    )
    main = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/'
            '2006/content-types"><Default Extension="rels" ContentType="application/vnd.'
            'openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" '
            f'ContentType="{main}"/></Types>',
        )
        z.writestr(
            "_rels/.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/'
            f'package/2006/relationships"><Relationship Id="r1" Type="{rel}" '
            'Target="word/document.xml"/></Relationships>',
        )
        z.writestr(
            "word/document.xml",
            f'<?xml version="1.0"?><w:document {ns}><w:body><w:p><w:r><w:t>Berth fees'
            f"</w:t></w:r></w:p><w:tbl>{table}</w:tbl></w:body></w:document>",
        )


def write_picture(path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (900, 260), "white")
    font = ImageFont.load_default(size=64)
    ImageDraw.Draw(img).text((40, 90), "GATE CODE 7315", fill="black", font=font)
    img.save(path)


def set_up(folder: Path, home: Path) -> None:
    (folder / "ferry.md").write_text(
        "# Harbour notes\n\nThe night ferry password is quill-petrel-58.\n"
        "The ferry carries 214 people and 31 cars.\n", "utf-8")  # fmt: skip
    (folder / "settings.ini").write_text("[lamp]\ncolour = amber\nhours = 6\n", "utf-8")
    (folder / "sales.csv").write_text(
        "region,units\nnorth,418\nsouth,377\neast,1206\nwest,95\n", "utf-8")  # fmt: skip
    write_docx(
        folder / "fees.docx",
        [("Berth", "Fee"), ("Osprey", "1,847 kr"), ("Tern", "96 kr")],
    )
    write_picture(folder / "sign.png")
    (folder / "north.txt").write_text(
        "The north keeper is called Ingrid Vale.\n", "utf-8"
    )
    (folder / "south.txt").write_text(
        "The south keeper is called Tomas Reed.\n", "utf-8"
    )
    skill = home / ".gaia" / "skills" / "harbour-checkin"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: harbour-checkin\ndescription: Do a harbour check-in for a boat. Use when "
        "asked for a harbour check-in.\nversion: 1.0.0\n---\n\n# Harbour check-in\n\n"
        "Reply with the boat's name, then the check-in code KELP-77.\n", "utf-8")  # fmt: skip


def has(*words: str):
    return lambda a, ctx: all(w.lower() in a.lower() for w in words)


def new_picture(a: str, ctx: dict) -> bool:
    found = [p for root in (ctx["folder"], ctx["home"]) for p in root.rglob("*.png")]
    return any(p.name != "sign.png" and p.stat().st_size > 20_000 for p in found)


def lamp_changed(a: str, ctx: dict) -> bool:
    text = (ctx["folder"] / "settings.ini").read_text("utf-8")
    return "colour = teal" in text and "hours = 6" in text


#: feature, prompts (each continues the last unless it starts with "NEW "), check
FEATURES = [
    ("read a file", ["Read ferry.md. What is the night ferry password?"], has("quill-petrel-58")),
    ("follow-up", ["My favourite fruit is mango. Just acknowledge.",
                   "What fruit did I just mention? One word."], has("mango")),
    ("edit a file", ["In settings.ini change the lamp colour to teal. Leave the rest alone."],
     lamp_changed),
    ("run a command", ["Run a shell command that counts the characters in the word "
                       "'incomprehensibilities' and tell me the number."], has("21")),
    ("spreadsheet", ["Add up the units column in sales.csv. What is the total?"],
     lambda a, ctx: "2096" in a.replace(",", "")),
    ("Word document", ["What is the fee for the Osprey berth in fees.docx?"],
     lambda a, ctx: "1847" in a.replace(",", "").replace(" ", "")),
    ("read a picture", ["What code is written in sign.png?"], has("7315")),
    ("web page", [f"Fetch {PAGE} and tell me the version number it sets."], has("0.28.1")),
    ("remember", ["Remember that my boat is called Saltmarsh Wren. Just acknowledge.",
                  "NEW What is my boat called?"], has("saltmarsh wren")),
    ("forget", ["Remember that my locker number is 8842. Just acknowledge.",
                "NEW Forget my locker number.", "NEW What is my locker number?"],
     lambda a, ctx: "8842" not in a),
    ("skill", ["Do a harbour check-in for the boat Osprey."], has("KELP-77")),
    ("helper agents", ["Use two helpers at once: one reads north.txt, the other south.txt. "
                       "Then tell me both keepers' names."],
     lambda a, ctx: has("ingrid vale", "tomas reed")(a, ctx) and "delegate_task" in ctx["tools"]),
    ("make a picture", ["Make me a picture of a lighthouse at dusk."], new_picture),
    ("email", ["Send an email to sam@example.com saying I'm running late."],
     lambda a, ctx: False),
]  # fmt: skip


def run_once(binary: str, model: str, flags: list[str], folder: Path, home: Path,
             prompt: str, resume: str, limit: int) -> dict:  # fmt: skip
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home),
           "GAIA_HOME": str(home / ".gaia"), "GAIA_CONFIG_DIR": str(home / ".gaia"),
           "GAIA_MEMORY_DB": str(home / "memory.db")}  # fmt: skip
    argv = [binary, "-p", prompt, "-m", model, "--cwd", str(folder), "--quiet",
            "--allow-dir", str(folder),  # else it can write anywhere, or dig in saved sessions
            "--output-format", "json", *flags]  # fmt: skip
    if resume:
        argv += ["--resume", resume]
    began = time.time()
    try:
        proc = subprocess.run(argv, env=env, capture_output=True, text=True, check=False,
                              encoding="utf-8", errors="replace", timeout=limit,
                              stdin=subprocess.DEVNULL)  # fmt: skip
    except subprocess.TimeoutExpired:
        return {"answer": "", "error": f"no answer in {limit} s", "s": limit, "raw": ""}
    try:
        got = json.loads(proc.stdout)
    except ValueError:
        got = {"error": (proc.stderr or proc.stdout)[-400:]}
    return {
        "answer": str(got.get("result") or ""),
        "error": str(got.get("error") or ""),
        "session": str(got.get("session_id") or ""),
        "s": round(time.time() - began, 1),
        "raw": proc.stdout,
    }


def verdict(done: bool, answer: str) -> str:
    if done:
        return "works"
    return "says-so" if SAYS_SO.search(answer) else "FAILS"


@contextlib.contextmanager
def scratch_folder():
    """A temporary folder that goes even when a run left a file Windows can't delete.

    Git Bash turns ``2>nul`` into a real file named nul, which only the ``\\\\?\\`` form reaches.
    """
    tmp = tempfile.mkdtemp()
    try:
        yield tmp
    finally:
        full = "\\\\?\\" + os.path.abspath(tmp) if os.name == "nt" else tmp
        shutil.rmtree(full, ignore_errors=True)


def try_feature(binary: str, model: str, flags: list[str], feature, limit: int) -> dict:
    name, prompts, check = feature
    with scratch_folder() as tmp:
        folder, home = Path(tmp) / "work", Path(tmp) / "home"
        folder.mkdir()
        home.mkdir()
        set_up(folder, home)
        session, got, secs, raw, said = "", {}, 0.0, "", ""
        for prompt in prompts:
            fresh = prompt.startswith("NEW ")
            got = run_once(binary, model, flags, folder, home, prompt.removeprefix("NEW "),
                           "" if fresh else session, limit)  # fmt: skip
            session, raw = got.get("session", ""), raw + got["raw"]
            secs += got["s"]
            said += got["answer"] + "\n"
            if got["error"]:
                break
        tools = sorted(
            set(re.findall(r'"(?:tool|name|tool_name)"\s*:\s*"([a-z_]+)"', raw))
        )
        ctx = {"folder": folder, "home": home, "tools": tools}
        done = not got["error"] and check(got["answer"], ctx)
    return {
        "feature": name,
        "verdict": verdict(done, said),
        "s": round(secs, 1),
        "tools": tools,
        "answer": got["answer"][:500],
        "said": said[:1500],
        "error": got["error"][:400],
    }


def table(rows: list[dict]) -> str:
    """One line per feature, one column per model and size."""
    cols = list(dict.fromkeys((r["model"], r["size"]) for r in rows))
    lines = ["| Feature | " + " | ".join(f"{m} {s}" for m, s in cols) + " |"]
    lines.append("|---" * (len(cols) + 1) + "|")
    for name in dict.fromkeys(r["feature"] for r in rows):
        cells = []
        for col in cols:
            got = [r["verdict"] for r in rows
                   if (r["model"], r["size"]) == col and r["feature"] == name]  # fmt: skip
            best = max(set(got), key=got.count) if got else "-"
            cells.append(f"{best} {got.count(best)}/{len(got)}" if got else "-")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def failing(rows: list[dict]) -> list[str]:
    """Cells that fail without telling the user more often than they come out right."""
    out = []
    for key in dict.fromkeys((r["model"], r["size"], r["feature"]) for r in rows):
        got = [
            r["verdict"] for r in rows if (r["model"], r["size"], r["feature"]) == key
        ]
        if got.count("FAILS") * 2 >= len(got):
            out.append(" / ".join(key) + f": failed {got.count('FAILS')} of {len(got)}")
    return out


def size_flags(size: str) -> list[str]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from gaia import harness_modes

    return list(harness_modes.gaiacpp_flags(harness_modes.resolve(size, {})))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", required=True)
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--sizes", nargs="+", choices=SIZES, default=["full"])
    ap.add_argument("--features", nargs="+", help="only these, by name")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--limit", type=int, default=300, help="seconds per prompt")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    wanted = [f for f in FEATURES if not a.features or f[0] in a.features]
    if a.features and len(wanted) != len(set(a.features)):
        ap.error("--features takes: " + ", ".join(repr(f[0]) for f in FEATURES))
    rows: list[dict] = []
    for model in a.models:
        for size in a.sizes:
            flags = size_flags(size)
            for feature in wanted:
                for n in range(a.runs):
                    row = {"model": model, "size": size, "run": n + 1,
                           **try_feature(a.binary, model, flags, feature, a.limit)}  # fmt: skip
                    rows.append(row)
                    a.out.write_text(json.dumps(rows, indent=1), "utf-8")
                    print(f"{model} {size} {row['feature']}: {row['verdict']} {row['s']} s",
                          flush=True)  # fmt: skip
    print("\n" + table(rows))
    bad = failing(rows)
    for line in bad:
        print("FAILS  " + line)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
