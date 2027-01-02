# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Scenario health report: which scenarios always pass, always fail or flip?

``gaia eval health`` reads finished scorecards. "Strongest" is the
``--strong`` run when one is given, otherwise the ``RUN_DIR`` runs themselves.

* **saturated** - passes on every attempt, on every model given.
* **always-fail** - fails on every attempt on the strongest model.
* **inverted** - the weak model's mean score is above the strongest model's.
* **flaky** - one model both passed and failed it.

Only judged attempts count: a timeout, an infrastructure error or a skip is not
a failure. Attempts come from repeated runs, from ``--iterations``, or both.
"""

import json
from pathlib import Path

from gaia.eval.runner import (
    _STABILITY_JUDGED,
    ScorecardMismatchError,
    baseline_identity,
    summarize_attempts,
)
from gaia.eval.scorecard import build_scorecard

# In the order the report lists them.
FLAGS = ("always-fail", "inverted", "flaky", "changed", "saturated")

# Above this judged pass rate a category has no room left to show a better agent.
LOW_HEADROOM_PASS_RATE = 0.95

# One attempt can't tell a stable scenario from a flaky one.
MIN_JUDGED = 2


def load_scorecards(run_dirs) -> dict:
    """``{key: (path, scorecard)}`` for every scenario scorecard under *run_dirs*.

    Reads run directories and downloaded CI artifacts (``scorecard.json``) and
    committed baselines (``scorecard_<category>.json``). A run given twice, or
    copied to another folder, is one key and counts once.
    """
    cards = {}
    for run_dir in map(Path, run_dirs):
        found = {}
        for path in sorted(
            list(run_dir.rglob("scorecard.json"))
            or list(run_dir.glob("scorecard_*.json"))
        ):
            try:
                card = json.loads(path.read_text(encoding="utf-8-sig"))
            except ValueError as e:
                raise ValueError(f"{path} is not valid JSON: {e}") from e
            if not isinstance(card, dict):
                raise ValueError(f"{path} is not a scorecard: expected a JSON object")
            # A `gaia eval tasks` scorecard has tasks, not scenarios.
            if card.get("scenarios"):
                # Parallel CI lanes can share a run_id, but not the timestamp too.
                written = card.get("timestamp")
                key = (card.get("run_id"), written) if written else path.resolve()
                found[key] = (path, card)
        if not found:
            raise ValueError(
                f"No scenario scorecard under {run_dir}. Pass the run directory "
                "`gaia eval agent` printed as `Output:`."
            )
        cards.update(found)
    return cards


def _agent_models(models: dict) -> dict:
    """``{name: agent model}``, refusing runs whose results can't be pooled."""
    names = {}
    setups = set()
    for name, cards in models.items():
        identities = [baseline_identity(path, card) for path, card in cards.values()]
        # A run that measured nothing records no model and adds nothing to pool.
        agents = sorted(
            {
                identity["agent_model"] or "unknown"
                for identity, (_path, card) in zip(identities, cards.values())
                if any(_measure(_attempts(r))["judged"] for r in card["scenarios"])
            }
        )
        if len(agents) > 1:
            raise ScorecardMismatchError(
                f"The {name} scorecards come from different agent models "
                f"({', '.join(agents)}). Pass one model's runs as RUN_DIR and the "
                "others with --strong or --weak."
            )
        names[name] = agents[0] if agents else "unknown"
        setups |= {f"{i['eval_model']} on {i['harness']}" for i in identities}
    if len(setups) > 1:
        raise ScorecardMismatchError(
            "The scorecards were measured with different eval models or harnesses "
            f"({', '.join(sorted(setups))}), so their scores are not comparable. "
            "Pass runs that share both."
        )
    return names


def _attempts(result: dict) -> list:
    """One entry per attempt; ``--iterations`` folded N into one result."""
    block = result.get("stability")
    statuses = block["statuses"] if block else [result.get("status")]
    score = block["score_avg"] if block else result.get("overall_score")
    commit = result.get("commit")
    return [
        {"status": status, "overall_score": score, "commit": commit}
        for status in statuses
    ]


def _flips_on_one_commit(attempts: list) -> bool:
    """Whether the same code both passed and failed, or that can't be told."""
    outcomes = {}
    for attempt in attempts:
        if attempt["status"] in _STABILITY_JUDGED:
            passed = attempt["status"] == "PASS"
            outcomes.setdefault(attempt["commit"], set()).add(passed)
    return None in outcomes or any(len(seen) > 1 for seen in outcomes.values())


def _measure(attempts: list) -> dict:
    summary = build_scorecard("health", attempts, {})["summary"]
    judged = summary["passed"] + summary["failed"] + summary["blocked"]
    block = summarize_attempts(attempts)["stability"] if len(attempts) > 1 else None
    score = None
    if judged:
        score = block["score_avg"] if block else attempts[0]["overall_score"]
    stability = block["stability"] if judged >= MIN_JUDGED else None
    if stability == "flaky" and not _flips_on_one_commit(attempts):
        stability = "changed"
    return {
        "attempts": len(attempts),
        "judged": judged,
        "passed": summary["passed"],
        "pass_rate": round(summary["judged_pass_rate"], 4) if judged else None,
        "avg_score": round(score, 2) if score is not None else None,
        "stability": stability,
    }


def _flags(by_model: dict, strongest: str) -> list:
    best = by_model[strongest]
    flags = []
    if all(m["stability"] == "stable-pass" for m in by_model.values()):
        flags.append("saturated")
    if best["stability"] == "stable-fail":
        flags.append("always-fail")
    if "weak" in by_model:
        scores = (by_model["weak"]["avg_score"], best["avg_score"])
        if None not in scores and scores[0] > scores[1]:
            flags.append("inverted")
    for flag in ("flaky", "changed"):
        if any(m["stability"] == flag for m in by_model.values()):
            flags.append(flag)
    return flags


def build_health(run_dirs, strong=None, weak=None) -> dict:
    """The report as a dict (what ``health.json`` holds).

    Raises:
        ScorecardMismatchError: the runs can't be pooled or compared.
        ValueError: a directory has no readable scenario scorecard.
    """
    models = {"runs": load_scorecards(run_dirs)}
    if strong:
        models["strong"] = load_scorecards([strong])
    if weak:
        models["weak"] = load_scorecards([weak])
    agent_models = _agent_models(models)
    strongest = "strong" if strong else "runs"

    attempts = {}  # (category, scenario_id) -> {model: [attempt, ...]}
    for name, cards in models.items():
        for _path, card in cards.values():
            for result in card["scenarios"]:
                key = (result.get("category", "unknown"), result["scenario_id"])
                by_model = attempts.setdefault(key, {m: [] for m in models})
                by_model[name] += _attempts(result)

    scenarios = []
    pooled = {}
    for (category, sid), found in sorted(attempts.items()):
        by_model = {name: _measure(found[name]) for name in models}
        scenarios.append(
            {
                "scenario_id": sid,
                "category": category,
                "flags": _flags(by_model, strongest),
                "models": by_model,
            }
        )
        pooled.setdefault(category, []).extend(found[strongest])

    categories = {}
    for category, found in pooled.items():
        measured = _measure(found)
        rate = measured["pass_rate"]
        categories[category] = {
            "judged": measured["judged"],
            "passed": measured["passed"],
            "judged_pass_rate": rate,
            "low_headroom": rate is not None and rate > LOW_HEADROOM_PASS_RATE,
        }
    return {
        "strongest": strongest,
        "models": {
            name: {"agent_model": agent_models[name], "scorecards": len(cards)}
            for name, cards in models.items()
        },
        "categories": categories,
        "scenarios": scenarios,
    }


def render(health: dict) -> str:
    """Render the report as markdown for the job summary."""
    models = health["models"]
    strongest = health["strongest"]
    counts = {f: sum(f in s["flags"] for s in health["scenarios"]) for f in FLAGS}
    out = [
        "## Scenario health",
        "",
        f"{len(health['scenarios'])} scenarios: "
        + ", ".join(f"{count} {flag}" for flag, count in counts.items()),
        "",
    ]
    for name, model in models.items():
        out.append(
            f"- {name}: {model['agent_model']}, {model['scorecards']} scorecard(s)"
        )
    out += [
        "",
        f"### Headroom on the strongest model ({strongest})",
        "",
        "| category | judged attempts | judged pass rate | note |",
        "| --- | ---: | ---: | --- |",
    ]
    unmeasured = []
    for category, row in health["categories"].items():
        rate = row["judged_pass_rate"]
        if rate is None:
            unmeasured.append(category)
            continue
        note = f"WARNING: above {LOW_HEADROOM_PASS_RATE:.0%}"
        out.append(
            f"| {category} | {row['judged']} | {rate:.0%} | "
            f"{note if row['low_headroom'] else ''} |"
        )
    if unmeasured:
        out += ["", f"Not measured on this model: {', '.join(unmeasured)}."]

    # A saturated scenario needs no fix, so it must not bury the ones that do.
    listed = sorted(
        (s for s in health["scenarios"] if set(s["flags"]) - {"saturated"}),
        key=lambda s: min(map(FLAGS.index, s["flags"])),
    )
    out += [
        "",
        f"### Always-fail, inverted, flaky and changed scenarios ({len(listed)})",
    ]
    if listed:
        out += [
            "",
            "Each model column is passed/judged attempts and the mean score.",
            "",
            "| scenario | category | flags | " + " | ".join(models) + " |",
            "| --- | --- | --- | " + " | ".join("---" for _ in models) + " |",
        ]
    for row in listed:
        cells = []
        for m in row["models"].values():
            score = "" if m["avg_score"] is None else f" ({m['avg_score']:.1f})"
            cells.append(f"{m['passed']}/{m['judged']}{score}" if m["judged"] else "-")
        out.append(
            f"| `{row['scenario_id']}` | {row['category']} | "
            f"{', '.join(row['flags'])} | " + " | ".join(cells) + " |"
        )
    if any("inverted" in row["flags"] for row in listed):
        out += [
            "",
            "`inverted` only compares the mean scores, so with few attempts or a "
            "small gap it can be noise.",
        ]
    if counts["changed"]:
        out += [
            "",
            "`changed` passed on one GAIA commit and failed on another. That can be a "
            "fix, a break or a flaky scenario. Run it again on one commit to tell.",
        ]
    few = sum(
        s["models"][strongest]["judged"] < MIN_JUDGED for s in health["scenarios"]
    )
    if few:
        out += [
            "",
            f"{few} of {len(health['scenarios'])} scenarios have fewer than "
            f"{MIN_JUDGED} judged attempts on the strongest model, too few to call "
            "them saturated or always-fail. Add runs, or run with `--iterations`.",
        ]
    held_back = sum(
        s["models"][strongest]["judged"] >= MIN_JUDGED
        and all(m["passed"] == m["judged"] for m in s["models"].values())
        and any(m["judged"] < MIN_JUDGED for m in s["models"].values())
        for s in health["scenarios"]
    )
    if held_back:
        out += [
            "",
            f"{held_back} scenario(s) never failed but have fewer than {MIN_JUDGED} "
            "judged attempts on another model, too few to call them saturated.",
        ]

    saturated = {}
    for row in health["scenarios"]:
        if "saturated" in row["flags"]:
            saturated.setdefault(row["category"], []).append(f"`{row['scenario_id']}`")
    if saturated:
        out += ["", "<details>"]
        out += [f"<summary>Saturated scenarios ({counts['saturated']})</summary>", ""]
        out += [
            f"- {cat} ({len(ids)}): {', '.join(ids)}" for cat, ids in saturated.items()
        ]
        out += ["", "</details>"]
    return "\n".join(out) + "\n"
