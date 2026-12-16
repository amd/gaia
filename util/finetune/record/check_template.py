# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Check traj_to_sft.py rows render with the student's own template: prompt is a prefix of full.

Get the template from the GGUF Lemonade serves with gguf_template.py. Exits 1 on any mismatch.
usage: check_template.py TEMPLATE.jinja ROWS.jsonl
"""

import json
import sys


def make_template(text):
    import jinja2
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    def raise_exception(msg):
        raise jinja2.TemplateError(msg)

    def tojson(x, ensure_ascii=False, indent=None, separators=None, sort_keys=False):
        return json.dumps(
            x,
            ensure_ascii=ensure_ascii,
            indent=indent,
            separators=separators,
            sort_keys=sort_keys,
        )

    env = ImmutableSandboxedEnvironment(
        trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.loopcontrols"]
    )
    env.globals["raise_exception"] = raise_exception
    env.filters["tojson"] = tojson
    return env.from_string(text)


def render_pair(tpl, row):
    """(prompt, full): the history with a generation prompt, and the history plus reply."""
    kw = dict(
        tools=row["tools"] or None,
        enable_thinking=bool(row["enable_thinking"]),
        bos_token="",
        eos_token="<|im_end|>",
    )
    prompt = tpl.render(messages=row["messages"][:-1], add_generation_prompt=True, **kw)
    full = tpl.render(messages=row["messages"], add_generation_prompt=False, **kw)
    return prompt, full


def first_difference(a, b):
    return next(
        (i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b))
    )


def check_rows(tpl, rows):
    """Print a line per mismatch (and the first few good rows); return (rows, mismatches, longest)."""
    n = bad = longest = 0
    for r in rows:
        n += 1
        prompt, full = render_pair(tpl, r)
        longest = max(longest, len(full))
        tag = f"{r['scenario']} t{r['turn']} think={r['enable_thinking']}"
        if not full.startswith(prompt):
            bad += 1
            i = first_difference(prompt, full)
            lo = max(0, i - 60)
            print(
                f"MISMATCH {tag} at {i}: prompt ...{prompt[lo:i + 60]!r} "
                f"| full ...{full[lo:i + 60]!r}"
            )
        elif n <= 3:
            print(f"ok {tag} completion: {full[len(prompt):][:160]!r}")
    return n, bad, longest


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as f:
        tpl = make_template(f.read())
    with open(sys.argv[2], encoding="utf-8") as f:
        n, bad, longest = check_rows(tpl, (json.loads(line) for line in f))
    print(
        f"{n} rows, {bad} mismatches, longest {longest} chars "
        f"(~{longest // 3.5:.0f} tokens)"
    )
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
