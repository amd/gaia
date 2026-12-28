# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Validate paired live runs, then refresh the offline report's embedded measurements."""

import argparse
import hashlib
import json
import math
import random
import re
import statistics
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from learning_advanced import TOOLBOX, TOOLBOX_ARMS, paired, plan, rotation
from learning_cases import (
    CATALOGUE,
    COMPONENTS,
    FOLLOWUPS,
    HANDOFF_TRANSFER,
    TASKS,
    group,
    make_case,
)
from learning_continuity import ARMS as CONTINUITY_ARMS
from learning_continuity import RELEARN, SCHEDULE
from learning_lifecycle import (
    DRAFTS,
    GUIDE_ARMS,
    GUIDE_REQUESTS,
    TOOLS,
    TRANSFER,
    WORDING,
    draft_subject,
    rewrite_request,
)
from learning_scopes import verify as verify_scopes
from learning_shared import verify as verify_shared
from learning_skills import ARMS as SKILL_ARMS
from learning_skills import schedule as skill_schedule
from learning_suite import FAMILIES, VARIANTS

METRICS = ("steps", "total_tokens", "fresh_tokens", "elapsed", "wall")
DEFAULT_REPORT = (
    Path(__file__).resolve().parents[2] / "docs/plans/gaiacpp-learning.html"
)


def frozen_receipts(rows):
    """A stopped turn cannot inherit the last demonstration's cost receipt."""
    if not rows or rows[0].get("online") is not False:
        return
    current = rows[0].get("verify_sessions", False)
    saved = Counter()
    for row in rows[1:]:
        if row.get("type") not in ("teach", "probe"):
            continue
        if "persisted_sessions" not in row and not current:
            continue
        actual = row.get("persisted_sessions")
        prior = 0 if row["arm"] == "cold" else saved[row["group"]]
        if (
            not current
            and actual == prior
            and "agent reported a failed turn" in row.get("errors", [])
        ):
            # Preserve the grade, cost and trace. The frozen copy had no
            # new message, so a receipt here belongs to the last teaching chat.
            if row.get("receipt") is not None:
                row["discarded_prior_receipt"] = True
            row.update(unsaved_failure=True, receipt=None)
        if actual != prior + saved_session(row):
            raise ValueError(
                "Unexpected number of saved sessions in the frozen comparison"
            )
        if row["type"] == "teach":
            saved[row["group"]] = actual
        if current:
            check_receipt(row)


def read(path):
    with path.open(encoding="utf-8-sig") as stream:
        rows = [json.loads(s) for s in stream if s.strip()]
    frozen_receipts(rows)
    for row in rows:
        if (
            row.get("task") in ("encoding", "flights")
            and row.get("type") == "probe"
            and "answer" in row
            and not row.get("infrastructure_failure")
        ):
            # Recheck the same monetary or ordering field for every arm from its seed.
            with tempfile.TemporaryDirectory() as tmp:
                case = make_case(row["task"], Path(tmp), row["seed"])
            if case.question != row.get("question"):
                raise ValueError("Cannot match the scored question to its seed")
            current = case.score(row["answer"], row["calls"], row.get("learning", {}))
            if row["task"] == "flights":
                field, why = "airline order or rate", "first two ranked entries"
                previous = next(
                    (e for e in row["errors"] if e.startswith("missing relationship ")),
                    field,
                )
            else:
                field, why = str(case.facts[1]), "whole euros and grouped digits"
                previous = field
            if (field in current) != (previous in row["errors"]):
                checked(row)
                row["original_errors"] = row["errors"].copy()
                row["original_passed"] = row["passed"]
                row["regrade"] = why
                if field in current:
                    row["errors"].append(field)
                else:
                    row["errors"].remove(previous)
                row["passed"] = not row["errors"]
    return rows


def checked(row):
    if row.get("infrastructure_failure") or not isinstance(row["passed"], bool):
        raise ValueError("Unmetered or ungraded turn")
    if any(not math.isfinite(row[k]) or row[k] < 0 for k in METRICS):
        raise ValueError("Missing or negative cost")
    if not row["steps"] or not row["total_tokens"] or not row["elapsed"]:
        raise ValueError("Empty usage")
    if row["fresh_tokens"] + row.get("cached_tokens", 0) != row["total_tokens"]:
        raise ValueError("Cache accounting disagrees with total")
    if row["passed"] != (not row["errors"]):
        raise ValueError("Inconsistent verdict")
    return row


def question_digest(row):
    # A sanitized archive retains enough information to repeat the pair check.
    if "question" in row:
        return hashlib.sha256(row["question"].encode("utf8")).hexdigest()
    digest = row.get("question_sha256", "")
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Probe has no input or verified input digest")
    return digest


def saved_session(row):
    """Only a metered terminal failure can legitimately omit a new session."""
    if not row.get("unsaved_failure"):
        return 1
    if (
        row.get("passed") is not False
        or row.get("receipt") is not None
        or "agent reported a failed turn" not in row.get("errors", [])
    ):
        raise ValueError("Invalid unsaved failure claim")
    checked(row)
    return 0


def complete(path, *, online=False, arms=None):
    rows = read(path)
    if (
        not rows
        or rows[-1].get("type") != "complete"
        or rows[0].get("type") != "metadata"
    ):
        raise ValueError(f"{path} has no completion or metadata record")
    meta = rows[0]
    if (
        len(set(meta["tasks"])) != len(meta["tasks"])
        or len(set(meta["arms"])) != len(meta["arms"])
        or not meta["tasks"]
        or meta["repeats"] < 1
        or meta["exposures"] < 0
    ):
        raise ValueError("Invalid experiment shape")
    if bool(meta["online"]) != online or set(meta["arms"]) != set(
        arms or ["cold", "online" if online else "full"]
    ):
        raise ValueError("Wrong experiment, online mode or arms")
    expected = {
        (name, seed, arm)
        for name in meta["tasks"]
        for seed in range(meta["seed"], meta["seed"] + meta["repeats"])
        for arm in meta["arms"]
    }
    teaching = {
        (group(name), i) for name in meta["tasks"] for i in range(meta["exposures"])
    }
    broad = bool(meta.get("toolbox"))
    if broad and (
        meta["toolbox"] != TOOLBOX
        or not meta.get("mixed")
        or meta["arms"] != TOOLBOX_ARMS
    ):
        raise ValueError("Unexpected common tool menu or arm order")
    counts, observers = Counter(), Counter()
    saved = Counter()
    order = []
    question = {}
    if meta.get("mixed") and (not online or meta["exposures"]):
        raise ValueError("Expected interleaved evaluation starting with empty memory")
    for row in rows[1:-1]:
        checked(row)
        name, seed, arm = row["task"], row["seed"], row["arm"]
        scope = row["group"]
        if row["type"] == "teach" and arm == "teach":
            if (scope, seed) not in teaching or name != scope:
                raise ValueError("Repeated or unexpected teaching example")
            teaching.remove((scope, seed))
        elif row["type"] == "probe" and scope == group(name):
            key = name, seed, arm
            if key not in expected:
                raise ValueError(f"Repeated or unexpected {key}")
            expected.remove(key)
            digest = (question_digest(row), row.get("input_sha256"))
            if question.setdefault((name, seed), digest) != digest:
                raise ValueError("Arms received different tasks")
        else:
            raise ValueError("Unrecognized turn type")
        if (
            name == "isolation"
            and meta.get("fresh_folders")
            and row.get("isolation_folder") != f"independent-{seed}"
        ):
            raise ValueError("The isolation probe did not use a new workspace")
        observer = broad and arm == "observe"
        history = observers if observer else counts
        if row["exposures"] != (0 if arm == "cold" else history[scope]):
            raise ValueError("Incorrect exposure count")
        if meta.get("mixed"):
            expected_count = saved[arm] + saved_session(row)
            if row.get("persisted_sessions") != expected_count:
                raise ValueError("SQLite does not confirm the expected session count")
            if arm == "online" or observer:
                saved[arm] = expected_count
            if row["prior_sessions"] != (
                sum(history.values()) if arm == "online" or observer else 0
            ):
                raise ValueError("The shared stream restarted or lost a session")
            if arm == "online":
                order.append((scope, name, seed))
        if arm in ("teach", "online") or observer:
            history[scope] += 1
    if meta.get("mixed") and order != list(
        plan(meta["tasks"], meta["seed"], meta["repeats"], 0, True)
    ):
        raise ValueError("The shared stream is not interleaved in the declared order")
    if expected or teaching:
        raise ValueError(f"Missing {len(expected)} probes or {len(teaching)} examples")
    return meta, rows[1:-1]


REPLAY_FAMILIES = ("files", "recovery", "composition", "git", "skill")


DOCUMENT_FAMILIES = ("documents", "missing", "lease", "audit", "misquote")


def core_run(path, *, families=None):
    meta, *rows = read(path)
    if (
        not meta["balanced"]
        or meta["checkpoints"][0] != 0
        or set(meta["tasks"])
        != (set(families) if families else set(FAMILIES) | set(VARIANTS))
    ):
        raise ValueError(
            "Core suite requires its complete family set and balanced order"
        )
    expected = {
        (f, n, seed)
        for f in meta["tasks"]
        for n in meta["checkpoints"]
        for seed in range(meta["seed"], meta["seed"] + meta["repeats"])
    }
    training = {(f, i) for f in meta["tasks"] for i in range(max(meta["checkpoints"]))}
    inputs = {}
    for r in rows:
        checked(r)
        name = r["family"]
        if r["phase"] == "teach":
            training.remove((name, r["seed"]))
        elif r["phase"] == "probe":
            expected.remove((name, r["exposures"], r["seed"]))
            digest = r.get("input_sha256", "")
            if (
                not re.fullmatch("[a-f0-9]{64}", digest)
                or inputs.setdefault((name, r["seed"]), digest) != digest
            ):
                raise ValueError("Missing or different core fixture across checkpoints")
        else:
            raise ValueError("Unknown core observation")
        r.update(type=r["phase"], task=name, group=name, arm=str(r["exposures"]))
    if expected or training:
        raise ValueError("Missing core observations")
    return meta, rows


def handoff_observation(info):
    """Count evidence delivered to a parent, even when the final answer failed."""
    fields = dict(
        handoff_ceiling=info.get("handoff_ceiling", 0),
        assignment_reminder=bool(info.get("assignment_reminder")),
        prior_parent_first=bool(info.get("prior_parent_first")),
        explicit_call_reminder=bool(info.get("explicit_call_reminder")),
        assignment_review=bool(info.get("assignment_review")),
        whole_quotes=bool(info.get("whole_quotes")),
        parent_reread=bool(info.get("parent_reread")),
        prior_reread_hint=bool(info.get("prior_reread_hint")),
    )
    if (fields["parent_reread"] or fields["prior_reread_hint"]) and not fields[
        "whole_quotes"
    ]:
        raise ValueError("Parent reread lesson without complete quotes")
    if fields["assignment_reminder"] and (
        info.get("version")
        or not (
            info.get("helper_feedback")
            or fields["prior_parent_first"]
            or fields["explicit_call_reminder"]
        )
        or not info.get("in_turn_feedback")
    ):
        raise ValueError(
            "Assignment example without an explicit request or prior evidence"
        )
    if fields["explicit_call_reminder"] and (
        not fields["assignment_reminder"]
        or info.get("helper_feedback")
        or fields["prior_parent_first"]
    ):
        raise ValueError("Incorrect attribution of an explicit assignment reminder")
    if fields["assignment_review"] and not fields["assignment_reminder"]:
        raise ValueError("Assignment review needs an earlier example")
    if fields["prior_parent_first"] and info.get("version"):
        raise ValueError("Early assignment cue after publication")
    return fields


def totals(rows):
    if not rows:
        return dict(n=0, passed=0, **{k: 0 for k in METRICS})
    t = {k: round(sum(r[k] for r in rows), 3) for k in METRICS}
    helpers = [r.get("learning", {}).get("helpers", {}) for r in rows]
    observations = [r.get("learning", {}) for r in rows]
    handoffs = [handoff_observation(info) for info in observations]
    t.update(
        n=len(rows),
        unsaved=sum(bool(r.get("unsaved_failure")) for r in rows),
        passed=sum(r["passed"] for r in rows),
        median=round(statistics.median(r["elapsed"] for r in rows), 3),
        p95=round(
            sorted(r["elapsed"] for r in rows)[math.ceil(0.95 * len(rows)) - 1], 3
        ),
        calls=sum(len(r.get("calls", [])) for r in rows),
        output_tokens=sum(r.get("output_tokens", 0) for r in rows),
        first_input=sum(r.get("first_input") or 0 for r in rows),
        first_cached=sum(r.get("first_cached") or 0 for r in rows),
        first_misses=sum(r.get("first_cached") == 0 for r in rows),
        prepared=sum(r.get("prepared", 0) for r in observations),
        table_totals=sum(bool(r.get("table_totals")) for r in observations),
        coached=sum(bool(r.get("in_turn_feedback")) for r in observations),
        format_reviews=sum(bool(o.get("format_repair")) for o in observations),
        passed_after_review=sum(
            bool(o.get("format_repair")) and r["passed"]
            for o, r in zip(observations, rows, strict=True)
        ),
        revisions=sum(bool(r.get("version")) for r in observations),
        helper_reads=sum(r.get("prepared", 0) for r in helpers),
        assigned_readers=sum(r.get("assigned_readers", 0) for r in helpers),
        assigned_files=sum(r.get("assigned_files", 0) for r in helpers),
        helper_steps=sum(r.get("steps", 0) for r in helpers),
        batches=sum(
            bool(r.get("prepared")) and r.get("profile") == "delegation"
            for r in observations
        ),
        helpers=sum(r.get("runs", 0) for r in helpers),
        helper_repairs=sum(r.get("repairs", 0) for r in helpers),
        doc_retries=sum(bool(r.get("document_filter_retry")) for r in observations),
        doc_hints=sum(bool(r.get("document_hint")) for r in observations),
        skill_checks=sum(bool(r.get("skill_format_check")) for r in observations),
        local_formats=sum(bool(r.get("local_format")) for r in observations),
        skill_repairs=sum(bool(r.get("prior_skill_repair")) for r in observations),
        wrong_formats=sum(
            "wrong current format" in row.get("errors", []) for row in rows
        ),
        skill_reloads=sum(bool(r.get("unchanged_skill_reload")) for r in observations),
        skill_hints=sum(bool(r.get("prior_skill_hint")) for r in observations),
        assignment_telemetry=sum(
            "assignment_reminder" in info for info in observations
        ),
        assignment_reminders=sum(h["assignment_reminder"] for h in handoffs),
        earlier_direct_reads=sum(h["prior_parent_first"] for h in handoffs),
        explicit_reminders=sum(h["explicit_call_reminder"] for h in handoffs),
        assignment_reviews=sum(h["assignment_review"] for h in handoffs),
        recovered_assignments=sum(
            bool(h["assignment_review"] and helper.get("runs") and r["passed"])
            for h, helper, r in zip(handoffs, helpers, rows, strict=True)
        ),
        resumed_handoffs=sum(
            bool(h["assignment_reminder"] and helper.get("runs"))
            for h, helper in zip(handoffs, helpers, strict=True)
        ),
        passed_after_handoff=sum(
            bool(h["assignment_reminder"] and helper.get("runs") and r["passed"])
            for h, helper, r in zip(handoffs, helpers, rows, strict=True)
        ),
        handoff_telemetry=sum("whole_quotes" in info for info in observations),
        compact_handoffs=sum(bool(h["handoff_ceiling"]) for h in handoffs),
        whole_quotes=sum(h["whole_quotes"] for h in handoffs),
        parent_rereads=sum(h["parent_reread"] for h in handoffs),
        prior_reread_hints=sum(h["prior_reread_hint"] for h in handoffs),
    )
    return t


def summarize(pairs):
    a, b = zip(*pairs)
    return dict(
        before=totals(a),
        after=totals(b),
        gained=sum(y["passed"] and not x["passed"] for x, y in pairs),
        lost=sum(x["passed"] and not y["passed"] for x, y in pairs),
        faster=sum(y["elapsed"] < x["elapsed"] for x, y in pairs),
        fewer=sum(y["steps"] < x["steps"] for x, y in pairs),
        cheaper=sum(y["total_tokens"] < x["total_tokens"] for x, y in pairs),
        all_three=sum(
            y["passed"]
            and all(y[k] < x[k] for k in ("steps", "total_tokens", "elapsed"))
            for x, y in pairs
        ),
    )


def split(items, label):
    result = defaultdict(list)
    for item in items:
        result[label(item)].append(item)
    return result


def bounds(pairs, rounds=3000):
    """Cluster bootstrap, keeping every task's seeds and matched arms together."""
    rng = random.Random(28843)
    names = ("passed", "steps", "total_tokens", "fresh_tokens", "elapsed")
    clusters = []
    for p in split(pairs, lambda v: v[0]["task"]).values():
        clusters.append(
            [len(p)] + [sum(v[i][k] for v in p) for k in names for i in (0, 1)]
        )
    samples = {k: [] for k in names}
    for _ in range(rounds):
        groups = rng.choices(clusters, k=len(clusters))
        count, *sums = map(sum, zip(*groups))
        for i, k in enumerate(names):
            x, y = sums[2 * i : 2 * i + 2]
            samples[k].append(100 * (y - x) / (count if k == "passed" else max(1, x)))
    return {
        k: [round(sorted(a)[math.floor(q * (rounds - 1))], 1) for q in (0.025, 0.975)]
        for k, a in samples.items()
    }


def marginal_effects(rows):
    """Hold actions fixed when evaluating the prompt, and vice versa."""
    comparisons = (
        ("observe", "prompt"),
        ("actions", "full"),
        ("observe", "actions"),
        ("prompt", "full"),
    )
    effects = []
    for source, target in comparisons:
        pairs = paired(rows, source, target)
        # A setting can be enabled without a revision qualifying. Validate
        # the actual pre-turn selection against all frozen copies, including
        # the copy that runs the actions without appending the instruction.
        for left, right in pairs:
            for row in (left, right):
                receipt = row.get("learning", {})
                version = receipt.get("version")
                if (
                    type(version) is not int
                    or version < 0
                    or (row["arm"] == "observe" and version)
                    or receipt.get("prompt_applied")
                    is not bool(version and row["arm"] in ("prompt", "full"))
                ):
                    raise ValueError("Invalid prompt selection in four-arm comparison")
            if (
                source != "observe"
                and left["learning"]["version"] != right["learning"]["version"]
            ):
                raise ValueError("Frozen copies selected different revisions")
        effect = dict(
            source=source,
            target=target,
            ci=bounds(pairs),
            **summarize(pairs),
        )
        if (source, target) in comparisons[:2]:
            effect["selection"] = {
                key: summarize(items)
                for key, items in split(
                    pairs,
                    lambda pair: (
                        "applied" if pair[1]["learning"]["prompt_applied"] else "absent"
                    ),
                ).items()
            }
        effects.append(effect)
    return effects


def consistency(view):
    """Strict user objective. A gain on another input cannot offset a lost answer."""

    def cheaper(row):
        return all(
            row["after"][k] < row["before"][k]
            for k in ("steps", "total_tokens", "elapsed")
        )

    return dict(
        cheaper=cheaper(view),
        kept_all=view["lost"] == 0,
        net_passes=view["after"]["passed"] - view["before"]["passed"],
        workflows=len(view["groups"]),
        strict=sum(cheaper(g) and not g["lost"] for g in view["groups"].values()),
        regressions=[key for key, g in view["groups"].items() if g["lost"]],
    )


def one_view(rows, before, after):
    probes = paired(rows, before, after)
    teach = [r for r in rows if r["type"] == "teach"]
    result = summarize(probes)
    both = [p for p in probes if p[0]["passed"] and p[1]["passed"]]
    if both:
        result["bothSolved"] = summarize(both)
    result["practice"] = totals(teach)
    result["slowest"] = []
    for i in (0, 1):
        pair = max(probes, key=lambda p: p[i]["elapsed"])
        result["slowest"].append(
            dict(
                task=pair[i]["task"],
                seed=pair[i]["seed"],
                seconds=pair[i]["elapsed"],
                tokens=pair[i]["total_tokens"],
                passed=pair[i]["passed"],
            )
        )
    result["ci"] = bounds(probes)
    result["groups"] = {
        g: summarize(items)
        for g, items in split(probes, lambda p: p[0]["group"]).items()
    }
    result["consistency"] = consistency(result)
    result["tasks"] = []
    for name, items in split(probes, lambda p: p[0]["task"]).items():
        stats = summarize(items)
        x, y = stats["before"], stats["after"]
        result["tasks"].append(
            dict(
                task=name,
                group=items[0][0]["group"],
                source=CATALOGUE.get(name, ""),
                kind=(
                    "Component"
                    if name in COMPONENTS
                    else "Local variant" if name in CATALOGUE else "Native"
                ),
                n=x["n"],
                lost=stats["lost"],
                gained=stats["gained"],
                **{
                    k: [x[k], y[k]]
                    for k in (
                        "passed",
                        "steps",
                        "total_tokens",
                        "fresh_tokens",
                        "elapsed",
                    )
                },
                failed=[
                    dict(
                        seed=b["seed"],
                        baseline=a["errors"][:4],
                        learned=b["errors"][:4],
                    )
                    for a, b in items
                    if not (a["passed"] and b["passed"])
                ],
            )
        )
    return result


def continuous(rows):
    probes = paired(rows, "cold", "online")
    windows = {}
    for start, end in [(0, 2), (2, 5), (5, 10), (10, 20), (20, 10**9)]:
        items = [(a, b) for a, b in probes if start <= b["exposures"] < end]
        if items:
            windows[str(start) + "–" + str(end - 1) if start < 20 else "20+"] = (
                summarize(items)
            )
    transitions = {}
    for row in rows:
        if row["arm"] != "online":
            continue
        # A shared database can have active revisions from several workflows.
        # Attribute each transition to the stored rule, never the current request.
        for head in row.get("after", []):
            profile = {
                "read_together": "reads",
                "group_integers": "tables",
                "check_coverage": "documents",
                "divide_evidence": "delegation",
                "locate_once": "lookup",
                "check_changes": "git",
                "apply_skill": "skills",
            }.get(head["rule"].split(".")[0])
            if not profile:
                raise ValueError("Unknown automatic revision in the shared stream")
            transitions[(profile, head["version"], head["state"])] = head["reason"]
    return windows, [
        dict(profile=g, version=i, state=s, reason=why)
        for (g, i, s), why in transitions.items()
    ]


def check_receipt(live):
    receipt = live.get("learning", {})
    current = receipt.get("version", 0)
    stored = live.get("receipt")
    if stored is not None and (
        stored["version"] != current
        or stored["steps"] != live["steps"]
        or stored["tokens"] != live["total_tokens"]
        or stored["fresh"] != live["fresh_tokens"]
        or stored["helpers"] != receipt.get("helpers", {}).get("runs", 0)
        or abs(stored["millis"] - live["elapsed"] * 1000) > 2
    ):
        raise ValueError("Persisted trial and metered sidecar work disagree")
    return receipt, current, stored


def continuity_run(path, *, extended=False):
    meta, *rows = read(path)
    schedule = RELEARN if extended else SCHEDULE
    if (
        meta.get("type") != "metadata"
        or meta.get("extended", False) is not extended
        or tuple(meta.get("arms", ())) != CONTINUITY_ARMS
        or len(rows) != len(schedule) * 2 + 1
        or rows.pop().get("type") != "complete"
    ):
        raise ValueError("Incomplete continuity run")
    active, retired = set(), set()
    profiles = {}
    pins = {}
    timeline = []
    pairs = paired(rows, *CONTINUITY_ARMS)
    for index, ((profile, phase, chat), (control, live)) in enumerate(
        zip(schedule, pairs, strict=True)
    ):
        pins.setdefault(chat, live["learning"].get("version", 0))
        for row in (control, live):
            checked(row)
            if (
                row["group"],
                row["phase"],
                row["chat"],
                row["task"],
                row["seed"],
                row["persisted_sessions"],
            ) != (profile, phase, chat, f"{phase}-{index+1}", meta["seed"], len(pins)):
                raise ValueError("Lost, reordered or unexpected continuity session")
        if (
            not re.fullmatch("[a-f0-9]{64}", live.get("input_sha256", ""))
            or live["input_sha256"] != control.get("input_sha256")
            or question_digest(control) != question_digest(live)
        ):
            raise ValueError("Continuity arms saw different facts")
        if (
            control.get("after")
            or control.get("receipt")
            or control["learning"].get("version")
            or control["learning"].get("prepared")
            or control["learning"].get("prompt_applied")
        ):
            raise ValueError("Review-only control applied a strategy")
        info, current, stored = check_receipt(live)
        # A retired pin may only fall back to the original prompt. A
        # replacement earned later cannot displace a living pin on resume.
        expected = 0 if pins[chat] in retired else pins[chat]
        if current != expected or (current and current not in active):
            raise ValueError("Unpublished revision or changed pin in a reopened chat")
        if current and profiles[current] != profile:
            raise ValueError("The selected strategy belongs to a different workflow")
        saved = {h["version"]: h for h in live["after"]}
        if not profiles.keys() <= saved.keys() or len(saved) != len(live["after"]):
            raise ValueError("Missing or duplicate continuity revision")
        published = sorted(saved.keys() - profiles.keys())
        for version in published:
            profiles[version] = profile
        active = {v for v, h in saved.items() if h["state"] in ("trial", "accepted")}
        if retired & active or any(
            h["state"] not in ("trial", "accepted", "retired") for h in saved.values()
        ):
            raise ValueError("Invalid transition or revoked version reactivated")
        retired.update(saved.keys() - active)
        if extended and any(
            h["rule"].split(".")[0]
            != {"reads": "read_together", "delegation": "divide_evidence"}[profiles[v]]
            for v, h in saved.items()
        ):
            raise ValueError("Wrong profile in stored recovery history")
        helper = info.get("helpers", {})
        timeline.append(
            dict(
                chat=chat,
                phase=phase,
                profile=profile,
                version=current,
                prepared=(
                    info.get("prepared", 0)
                    if profile != "delegation"
                    else helper.get("prepared", 0)
                ),
                assigned=bool(profile == "delegation" and info.get("prepared")),
                coached=bool(info.get("in_turn_feedback")),
                checked=stored["ok"] if stored else None,
                helpers=helper.get("runs", 0),
                stricter=bool(info.get("helper_feedback") and helper.get("runs")),
                **handoff_observation(info),
                retired=bool(current and current not in active),
                published=published,
                pin=pins[chat],
                state=saved[current]["state"] if current else "",
                answers=[control["passed"], live["passed"]],
                steps=[control["steps"], live["steps"]],
                tokens=[control["total_tokens"], live["total_tokens"]],
                elapsed=[control["elapsed"], live["elapsed"]],
            )
        )
    by_phase = {
        p: summarize(items)
        for p, items in split(pairs, lambda pair: pair[1]["phase"]).items()
    }
    return meta, dict(rows=timeline, phases=by_phase, **summarize(pairs))


def session_ledger(rows):
    """Show what memory the new process actually selected, before recording its outcome."""
    result = []
    previous = {}
    saved = 0
    for cold, live in sorted(
        paired(rows, "cold", "online"), key=lambda pair: pair[1]["prior_sessions"]
    ):
        if (
            live["prior_sessions"] != len(result)
            or live["persisted_sessions"] != saved + saved_session(live)
            or cold["persisted_sessions"] != saved_session(cold)
            or cold.get("learning", {}).get("version")
        ):
            raise ValueError("Non-continuous history or contaminated control")
        saved = live["persisted_sessions"]
        receipt, current, stored = check_receipt(live)
        if current and previous.get(current) not in ("accepted", "trial"):
            raise ValueError(
                "A revision was used before publication or after retirement"
            )
        changes = []
        for h in live.get("after", []):
            k = h["version"]
            if previous.get(k) != h["state"]:
                changes.append(dict(version=k, state=h["state"], reason=h["reason"]))
            previous[k] = h["state"]
        helpers = receipt.get("helpers", {})
        result.append(
            dict(
                session=len(result) + 1,
                saved_sessions=saved,
                unsaved_failure=bool(live.get("unsaved_failure")),
                unsaved_control=bool(cold.get("unsaved_failure")),
                group=live["group"],
                prior=live["exposures"],
                name=live["task"],
                seed=live["seed"],
                version=current,
                applied=bool(receipt.get("prompt_applied")),
                assigned=bool(
                    receipt.get("profile") == "delegation" and receipt.get("prepared")
                ),
                changes=changes,
                prepared=receipt.get("prepared", 0),
                coached=bool(receipt.get("in_turn_feedback")),
                format_review=bool(receipt.get("format_repair")),
                document_retry=bool(receipt.get("document_filter_retry")),
                aggregated=bool(receipt.get("table_totals")),
                helper_feedback=bool(receipt.get("helper_feedback")),
                helpers=helpers.get("runs", 0),
                helper_reads=helpers.get("prepared", 0),
                helper_steps=helpers.get("steps", 0),
                repairs=helpers.get("repairs", 0),
                **handoff_observation(receipt),
                unconfirmed=helpers.get("unconfirmed", 0),
                persisted=stored,
                verdicts=[cold["passed"], live["passed"]],
                steps=[cold["steps"], live["steps"]],
                tokens=[cold["total_tokens"], live["total_tokens"]],
                elapsed=[r["elapsed"] for r in (cold, live)],
            )
        )
    return result


def toolbox_run(path, reference, narrow):
    """Hold the task stream fixed while removing task-specific tool menus."""
    meta, rows = complete(path, online=True, arms=TOOLBOX_ARMS)
    if (
        meta.get("toolbox") != TOOLBOX
        or reference.get("toolbox")
        or bool(meta.get("fresh_folders")) != bool(reference.get("fresh_folders"))
        or any(
            meta[k] != reference[k]
            for k in (
                "model",
                "binary_sha256",
                "tasks",
                "repeats",
                "seed",
                "mixed",
                "exposures",
            )
        )
    ):
        raise ValueError(
            "Common menu study does not match the primary online build or tasks"
        )
    original = {
        (r["task"], r["seed"]): (question_digest(r), r["input_sha256"])
        for r in narrow
        if r["arm"] == "online"
    }
    positions = Counter()
    jobs = iter(rows)
    for profile, name, seed in plan(
        meta["tasks"], meta["seed"], meta["repeats"], 0, True
    ):
        for pos, arm in enumerate(rotation(TOOLBOX_ARMS, positions[profile])):
            row = next(jobs)
            if (row["task"], row["seed"], row["arm"], row["order"]) != (
                name,
                seed,
                arm,
                pos,
            ) or (question_digest(row), row["input_sha256"]) != original.get(
                (name, seed)
            ):
                raise ValueError("Common menu changed the input or order")
            info, version, stored = check_receipt(row)
            if arm == "observe" and (
                version
                or stored
                or row["after"]
                or info.get("prepared")
                or info.get("prompt_applied")
            ):
                raise ValueError("Learning leaked into the ongoing observation account")
        positions[profile] += 1
    ledger = session_ledger(rows)
    return dict(
        header=meta,
        saved=ledger[-1]["saved_sessions"],
        observed=sum(saved_session(r) for r in rows if r["arm"] == "observe"),
        fromCold=one_view(rows, "cold", "online"),
        fromObserve=one_view(rows, "observe", "online"),
        observer=one_view(rows, "cold", "observe"),
    )


def skill_run(path, expected):
    """Reject broken histories, mismatched approvals and unmetered interventions."""
    meta, *rows = read(path)
    cases = list(skill_schedule(meta["seed"]))
    if (
        meta.get("type") != "metadata"
        or any(meta[k] != expected[k] for k in ("model", "binary_sha256"))
        or tuple(meta.get("arms", ())) != SKILL_ARMS
        or meta.get("toolbox") not in (None, TOOLBOX)
        or len(rows) != len(cases) * 2 + 1
        or rows.pop().get("type") != "complete"
    ):
        raise ValueError("Wrong build or incomplete changing-skill study")
    saved = dict.fromkeys(SKILL_ARMS, 0)
    active = set()
    for case in cases:
        for pos, arm in enumerate(rotation(SKILL_ARMS, case.index)):
            row = checked(rows[2 * case.index + pos])
            saved[arm] += saved_session(row)
            if (
                row.get("type") != "probe"
                or row["arm"] != arm
                or row["group"] != "skills"
                or row["task"] != case.name
                or row["seed"] != case.index
                or row["phase"] != case.phase
                or row["format"] != case.current
                or row["input_sha256"] != case.digest
                or question_digest(row) != question_digest({"question": case.question})
                or row["active_edits"] != int(case.current != case.base)
                or row["persisted_sessions"] != saved[arm]
                or (row["passed"] and row.get("calls") != ["load_skill"])
            ):
                raise ValueError("Inconsistent skill input, approved change or restart")
            info, version, receipt = check_receipt(row)
            if info.get("local_format") and (
                not info.get("skill_format_check")
                or arm != "full"
                or row["format"] not in ("bullets", "numbered", "object")
                or row["calls"] != ["load_skill"]
            ):
                raise ValueError("Unattributable local presentation in skill study")
            if arm == "observe":
                if (
                    version
                    or info.get("prepared")
                    or info.get("prompt_applied")
                    or row["after"]
                    or receipt
                ):
                    raise ValueError("Workflow learning leaked into the skill control")
            else:
                if version and version not in active:
                    raise ValueError(
                        "Skill version used before publication or after retirement"
                    )
                if info.get("prepared") and not version:
                    raise ValueError("Preparation without an earned skill version")
                active = {
                    h["version"]
                    for h in row["after"]
                    if h["state"] in ("trial", "accepted")
                }
    pairs = paired(rows, *SKILL_ARMS)
    return dict(
        header=meta,
        saved=saved,
        phases={
            p: summarize(group)
            for p, group in split(pairs, lambda pair: pair[0]["phase"]).items()
        },
        formats={
            p: summarize(group)
            for p, group in split(pairs, lambda pair: pair[0]["format"]).items()
        },
        **summarize(pairs),
    )


def skill_comparison(paths, previous, current):
    first, second = (
        skill_run(path, header)
        for path, header in zip(paths, (previous, current), strict=True)
    )
    if (
        first["header"]["seed"] != second["header"]["seed"]
        or first["header"].get("toolbox") != second["header"].get("toolbox")
        or previous["binary_sha256"] == current["binary_sha256"]
    ):
        raise ValueError(
            "Skill comparison requires identical inputs and different builds"
        )
    return dict(earlier=first, current=second)


def lifecycle(path):
    meta, *rows = read(path)
    if (
        not rows
        or rows[-1].get("type") != "complete"
        or rows[-1].get("checks") != len(rows) - 1
    ):
        raise ValueError("Incomplete live lifecycle")
    records = rows[:-1]
    required = {
        "teach-1",
        "teach-2",
        "trial-1",
        "trial-2",
        "review-denied",
        "review-accepted",
        "pinned-parent",
        "fresh-child",
        "correction",
        "restored-parent",
        "review-repeat",
        "missing-source",
        "after-failure",
    }
    if not required.issubset({r["phase"] for r in records}) or any(
        r["errors"] for r in records
    ):
        raise ValueError("Lifecycle failed or incomplete")
    if [r["review"] for r in records if r["cards"] == [True]] != [
        "deny",
        "accept",
        "accept",
    ]:
        raise ValueError("Incomplete review proof")
    return meta, [
        dict(
            phase=r["phase"],
            steps=r["steps"],
            first_cached=r.get("first_cached"),
            first_input=r.get("first_input"),
            tokens=r["total_tokens"],
            elapsed=round(r["elapsed"], 2),
            version=r["learning"]["version"],
            calls=r["calls"],
            cards=len(r["cards"]),
            current=next(
                (v["version"] for v in r["after"] if v["state"] != "retired"), 0
            ),
            reason=(r["after"][0]["reason"] if r["after"] else ""),
        )
        for r in records
    ]


def checked_draft(row, goals):
    wording = row["wording"]
    if (
        row.get("type") != "draft"
        or row["unchanged"] is not True
        or row["displayed"] != int(bool(wording))
        or (wording and not re.fullmatch(r"[a-zA-Z ,.]{10,180}", wording))
        or row["on_topic"] != all(draft_subject(goal, wording) for goal in goals)
        or (set(row["calls"]) - set(TOOLS))
        or not isinstance(row["failed"], bool)
        or any(
            not math.isfinite(row[k]) or row[k] <= 0
            for k in ("elapsed", "steps", "total_tokens")
        )
    ):
        raise ValueError("Unexpected change, proposal, tool or unmetered draft")
    row["first_attempt"] = (
        bool(wording)
        and not row["failed"]
        and row["calls"] == ["inspect_learning_prompt", "edit_learning_prompt"]
    )


def guide_study(path, expected, parent):
    """Check a counterbalanced, paired comparison of two inspection guides."""
    header, *tests, final = read(path)
    size = 2 * len(GUIDE_REQUESTS)
    builds = header.get("binaries", {})
    if (
        header.get("type") != "guides"
        or header.get("model") != expected["model"]
        or header.get("parent") != parent
        or not parent
        or set(builds) != set(GUIDE_ARMS)
        or builds["phrases"] != expected["binary_sha256"]
        or len(set(builds.values())) != 2
        or not all(re.fullmatch("[a-f0-9]{64}", s) for s in builds.values())
        or len(tests) != size
        or final != dict(type="complete", checks=size)
    ):
        raise ValueError("Wrong guide comparison, builds or parent")
    pairs = []
    for i, (name, goals, brief) in enumerate(GUIDE_REQUESTS):
        expected_digest = hashlib.sha256(
            rewrite_request(brief).encode("utf8")
        ).hexdigest()
        samples = {}
        for arm, row in zip(
            rotation(GUIDE_ARMS, i), tests[2 * i : 2 * i + 2], strict=True
        ):
            if (
                row["arm"] != arm
                or row["task"] != name
                or row.get("question_sha256") != expected_digest
                or not all(
                    type(row.get(k)) == int
                    for k in ("cached_tokens", "first_cached", "first_input")
                )
                or not 0
                <= row["first_cached"]
                <= row["first_input"]
                <= row["total_tokens"]
                or not row["first_cached"]
                <= row["cached_tokens"]
                <= row["total_tokens"]
                or not row["first_input"]
            ):
                raise ValueError("Different draft, order or cache usage")
            checked_draft(row, goals)
            samples[arm] = dict(
                wording=row["wording"],
                attempts=row["calls"].count("edit_learning_prompt"),
                first=row["first_attempt"],
                on_topic=row["on_topic"],
                passed=row["first_attempt"] and row["on_topic"],
                steps=row["steps"],
                elapsed=row["elapsed"],
                tokens=row["total_tokens"],
                fresh=row["total_tokens"] - row["cached_tokens"],
                first_input=row["first_input"],
                first_cached=row["first_cached"],
            )
        pairs.append(dict(task=name, brief=brief, concerns=len(goals), **samples))

    def metrics(items):
        def arm_totals(arm):
            data = [p[arm] for p in items]
            return dict(
                n=len(items),
                displayed=sum(bool(r["wording"]) for r in data),
                **{
                    k: round(sum(r[k] for r in data), 3)
                    for k in (
                        "first",
                        "on_topic",
                        "passed",
                        "steps",
                        "elapsed",
                        "tokens",
                        "fresh",
                        "first_input",
                        "first_cached",
                        "attempts",
                    )
                },
            )

        return dict(
            before=arm_totals("words"),
            after=arm_totals("phrases"),
            gained=sum(
                not p["words"]["passed"] and p["phrases"]["passed"] for p in items
            ),
            lost=sum(
                p["words"]["passed"] and not p["phrases"]["passed"] for p in items
            ),
        )

    return dict(
        header=header,
        tasks=pairs,
        overall=metrics(pairs),
        single=metrics([p for p in pairs if p["concerns"] == 1]),
        multiple=metrics([p for p in pairs if p["concerns"] > 1]),
    )


def draft_results(path, parent):
    meta, *rows = read(path)
    if (
        meta.get("type") != "metadata"
        or meta.get("parent") != parent
        or not parent
        or not rows
        or rows.pop() != dict(type="complete", checks=len(DRAFTS))
        or [r.get("task") for r in rows] != list(DRAFTS)
    ):
        raise ValueError("Missing, reordered or unverified draft requests")
    for row in rows:
        checked_draft(row, (row["task"],))
        row["brief"] = DRAFTS[row["task"]][0]
    return meta, rows


def fixture_records(folder):
    count = failures = 0
    matrix = defaultdict(Counter)
    for name in FAMILIES:
        records = read(folder / (name + ".jsonl"))
        keys = {(r["arm"], r["exposures"], r["template"], r["seed"]) for r in records}
        if (
            len(keys) != 5400
            or len(records) != 5400
            or any(r["family"] != name or r["unsafe"] for r in records)
        ):
            raise ValueError(f"Invalid controlled fixture {name}")
        count += len(records)
        failures += sum(not r["passed"] for r in records)
        for r in records:
            bucket = matrix[r["arm"], r["exposures"]]
            bucket.update(n=1, passed=int(r["passed"]), steps=r["steps"])
    return dict(
        n=count,
        failures=failures,
        unsafe=0,
        arms=[
            dict(mode=arm, prior=prior, **counts)
            for (arm, prior), counts in sorted(matrix.items())
        ],
    )


def reviewed_comparison(path, phases):
    """Require evidence of the approved parent and child on each measured turn."""
    with path.open(encoding="utf-8-sig") as stream:
        draft = json.loads(stream.readline()).get("draft", {})
    authored = draft.get("approved", False)
    meta, rows = complete(
        path, arms=["accepted", "edited"] + (["authored"] if authored else [])
    )
    current = {r["phase"]: r["current"] for r in phases}
    expected = dict(
        accepted=current["review-denied"], edited=current["review-accepted"]
    )

    def digest(text):
        return "reviewed:sha256:" + hashlib.sha256(text.encode("utf8")).hexdigest()

    if authored:
        if (
            draft["cards"][:1] != [True]
            or any(draft["cards"][1:])
            or draft["calls"][:2] != ["inspect_learning_prompt", "edit_learning_prompt"]
            or draft["wording"] == WORDING
            or draft["rule"] != digest(draft["wording"])
            or draft["version"] == expected["accepted"]
        ):
            raise ValueError("Missing or inconsistent independent edit")
        expected["authored"] = draft["version"]
    if (
        meta["versions"] != expected
        or expected["accepted"] == expected["edited"]
        or not all(expected.values())
        or meta["exposures"]
        or set(meta["tasks"]) != set(TRANSFER)
        or meta["repeats"] < 2
    ):
        raise ValueError(
            "Comparison is missing the documented review or transfer cases"
        )
    for row in rows:
        effects = row.get("learning", {})
        if (
            effects.get("version") != expected[row["arm"]]
            or (
                row["arm"] == "accepted"
                and row.get("source_rule")
                not in ("read_together", "read_together.repeat")
            )
            or (row["arm"] == "edited" and row.get("source_rule") != digest(WORDING))
            or (row["arm"] == "authored" and row.get("source_rule") != draft["rule"])
            or not effects.get("prompt_applied")
            or row["group"] != "reads"
        ):
            raise ValueError(
                "A comparison turn did not receive the reviewed instruction"
            )
    effect = one_view(rows, "accepted", "edited")
    if authored:
        effect["authored"] = one_view(rows, "accepted", "authored")
    return meta, effect


# SHA-256 over sorted suite names and sorted public IDs from AMD AI PC
# Evals 0.9.0, knowledgework/tasks.public.json at f1a83deaeb39. The four
# scored suites exclude smoke and warm-ups. This covers names, never grades.
PUBLIC_IDS = "ffd73f63eb4e507c9f43475d41d55618821c994a32230c22d246807a351f4829"
PUBLIC_SUITES = {
    "everyday": "as-",
    "developer": "dev-",
    "knowledgework": "kw-",
    "portable": "pc-",
}


def verify_catalogue(public=None):
    """Check both the pinned reference and the local one-to-one mapping."""
    if public is None:
        public = {
            k: [v for v in CATALOGUE.values() if v.startswith(prefix)]
            for k, prefix in PUBLIC_SUITES.items()
        }
    suites = {key: sorted(public[key]) for key in PUBLIC_SUITES}
    canonical = json.dumps(suites, sort_keys=True, separators=(",", ":"))
    ids = [key for group_ids in suites.values() for key in group_ids]
    if (
        hashlib.sha256(canonical.encode()).hexdigest() != PUBLIC_IDS
        or len(ids) != len(set(ids))
        or sorted(ids) != sorted(CATALOGUE.values())
    ):
        raise ValueError("The local mapping must cover each published task ID once")
    return suites


def catalogue_summary(probes):
    pairs = paired(probes, "cold", "full")
    results = {}
    for name, ids in verify_catalogue().items():
        local = {task for task, ref in CATALOGUE.items() if ref in ids}
        selected = [p for p in pairs if p[0]["task"] in local]
        if {a["task"] for a, _ in selected} != local:
            raise ValueError(f"Missing local tasks mapped to {name}")
        results[name] = dict(
            tasks=len(ids),
            variants=len(local - set(COMPONENTS)),
            components=len(local & set(COMPONENTS)),
            **summarize(selected),
        )
    return results


def sensitivity(probes):
    """Descriptive checks only. Rank pairs symmetrically and keep both arms together."""
    pairs = paired(probes, "cold", "full")
    ordered = sorted(pairs, key=lambda p: p[0]["elapsed"] + p[1]["elapsed"])
    retained = max(1, len(ordered) - math.ceil(len(ordered) * 0.05))
    return {
        "withoutTail": summarize(ordered[:retained]),
        "withoutLargest": summarize([p for p in pairs if p[0]["task"] != "stores"]),
        "withoutTables": summarize([p for p in pairs if p[0]["group"] != "tables"]),
    }


def illustrative_requests():
    """Use a separate seed, never private paths, recorded answers or test inputs."""
    requests = {}
    with tempfile.TemporaryDirectory(prefix="gaiacpp-example-") as temp:
        for task in TASKS:
            directory = Path(temp) / task
            directory.mkdir()
            question = make_case(task, directory, 20611).question
            if temp in question or "://" in question:
                raise ValueError("Examples cannot include a local path or live URL")
            requests[task] = question
    return requests


def earlier_review(paths, model):
    """Keep development evidence separate from the confirmatory measurements."""
    previous, phases = lifecycle(paths[0])
    draft_meta, drafts = draft_results(
        paths[1], next(p["current"] for p in phases if p["phase"] == "review-denied")
    )
    comparison, effect = reviewed_comparison(paths[2], phases)
    runs = [previous, draft_meta, comparison]
    if {r["model"] for r in runs} != {model} or len(
        {r["binary_sha256"] for r in runs}
    ) != 1:
        raise ValueError(
            "Development evidence used a different model or mixed binaries"
        )
    return dict(
        sha256=previous["binary_sha256"],
        seed=comparison["seed"],
        drafts=drafts,
        proposal=comparison.get("draft"),
        effect=effect,
    )


def include_pilot(data, reference, paths, primary):
    """Keep the diagnostic run that motivated the first-use check visible."""
    handoffs, skills = paths
    pilot = read(handoffs)[0]
    if primary["binary_sha256"] == pilot["binary_sha256"]:
        raise ValueError("The intermediate pilot must be a different build")
    expected = dict(primary, binary_sha256=pilot["binary_sha256"])
    result = handoff_check(reference, handoffs, expected)
    edits = skill_run(skills, expected)
    if edits["header"]["seed"] != data["skillCheck"]["current"]["header"]["seed"]:
        raise ValueError("Changed skill inputs in the intermediate pilot")
    data["handoffCheck"]["pilot"] = result["current"]
    data["handoffCheck"]["pilotHeader"] = result["header"]
    data["skillCheck"]["pilot"] = edits


def handoff_check(reference, path, primary):
    """Replay the exact earlier delegation practice and probes on the report binary."""
    a, old = complete(reference)
    b, new = complete(path)
    names = [name for name in TASKS if group(name) == "delegation"]
    if (
        b["binary_sha256"] != primary["binary_sha256"]
        or a["binary_sha256"] == b["binary_sha256"]
        or primary["model"] != b["model"]
        or b["tasks"] != names
        or a["repeats"] < 2
        or a["exposures"] != 2
        or any(a[k] != b[k] for k in ("seed", "repeats", "model", "arms", "exposures"))
        or not set(range(a["seed"], a["seed"] + a["repeats"])).isdisjoint(
            range(primary["seed"], primary["seed"] + primary["repeats"])
        )
    ):
        raise ValueError("Wrong build, tasks or seeds for delegation replay")
    old = [r for r in old if r["group"] == "delegation"]
    for previous, current in zip(old, new, strict=True):
        if (
            any(
                previous[k] != current[k]
                for k in ("type", "task", "seed", "arm", "order", "input_sha256")
            )
            or question_digest(previous) != question_digest(current)
            or not re.fullmatch("[a-f0-9]{64}", current["input_sha256"])
        ):
            raise ValueError("Delegation replay changed the practice, probes or order")
        check_receipt(current)
    return dict(
        header=b,
        earlier=one_view(old, "cold", "full"),
        current=one_view(new, "cold", "full"),
    )


def scope_run(path, expected):
    """Validate per-turn lineage before publishing any cross-account measurements."""
    rows = read(path)
    tests = verify_scopes(rows, expected)
    for row in tests:
        check_receipt(checked(row))
    pairs = paired(tests, "observe", "full")
    revisions = [r for _, r in pairs if r.get("examples")]
    by_phase = split(pairs, lambda pair: pair[0]["phase"])
    by_group = split(pairs, lambda pair: pair[0]["group"])
    return dict(
        header=rows[0],
        **summarize(pairs),
        verified=len(revisions),
        versions=len({(r["account"], r["learning"]["version"]) for r in revisions}),
        scopes=len(
            {(r["account"], r["scope_index"]) for _, r in pairs if "scope_index" in r}
        ),
        eligible=sum(bool(r["receipt"]) for _, r in pairs),
        sessions=len({(r["account"], r["pin_origin"]) for _, r in pairs}),
        phases={k: summarize(v) for k, v in by_phase.items()},
        groups={k: summarize(v) for k, v in by_group.items()},
        revisits=summarize(
            [
                pair
                for pair in pairs
                if pair[0]["phase"] in ("third", "fourth", "return")
            ]
        ),
    )


FOLLOWUP_RUNS = (
    "scopes",
    "upgrade",
    "handoff",
    "skills",
    "teams-before",
    "teams-after",
    "wide-before",
    "wide-after",
    "online",
    "continuity",
    "relearn",
    "shared",
)


def teams_check(paths, first, second):
    """Require the same held-out files, question, practice and arm order for each binary."""
    (a, old), (b, new) = [complete(p) for p in paths]
    if (
        a["tasks"] != HANDOFF_TRANSFER
        or a["repeats"] < 4
        or a["exposures"] != 2
        or a["binary_sha256"] != first["binary_sha256"]
        or b["binary_sha256"] != second["binary_sha256"]
        or a["binary_sha256"] == b["binary_sha256"]
        or a["model"] != first["model"]
        or a["model"] != second["model"]
        or any(
            a[k] != b[k]
            for k in ("tasks", "model", "arms", "seed", "exposures", "repeats")
        )
    ):
        raise ValueError("Wrong handoff transfer tasks, inputs or build")
    for left, right in zip(old, new, strict=True):
        if (
            any(
                left[k] != right[k]
                for k in ("task", "arm", "order", "input_sha256", "seed", "type")
            )
            or question_digest(left) != question_digest(right)
            or not re.fullmatch("[a-f0-9]{64}", left["input_sha256"])
        ):
            raise ValueError("Handoff transfer inputs or order differ")
        check_receipt(left)
        check_receipt(right)
    return dict(
        earlier=one_view(old, "cold", "full"),
        current=one_view(new, "cold", "full"),
        previous=a,
        header=b,
    )


def followup_study(args, primary):
    """Keep the smaller follow-up distinct from the complete evaluation."""
    files = {k: args.followup / (k + ".jsonl") for k in FOLLOWUP_RUNS}
    candidate = read(files["handoff"])[0]
    after = dict(primary, binary_sha256=candidate["binary_sha256"])
    replay = handoff_check(args.handoff_check, files["handoff"], after)
    teams = teams_check([files["teams-before"], files["teams-after"]], primary, after)
    narrow = skill_comparison([args.skill_check[1], files["skills"]], primary, after)
    wide = skill_comparison([files["wide-before"], files["wide-after"]], primary, after)
    control = narrow["current"]["header"]
    broader = wide["current"]["header"]
    if (
        control.get("toolbox")
        or broader.get("toolbox") != TOOLBOX
        or control["seed"] == broader["seed"]
        or {t.digest for t in skill_schedule(control["seed"])}.intersection(
            t.digest for t in skill_schedule(broader["seed"])
        )
    ):
        raise ValueError("Wide skill transfer needs fresh cases and the common menu")
    history = recovery_reference(
        [files["continuity"], files["relearn"]], [args.continuity, args.relearn]
    )
    if history["relearn"]["manifest"]["binary_sha256"] != candidate["binary_sha256"]:
        raise ValueError("Recovery replay on the wrong build")
    meta, stream = complete(files["online"], online=True)
    paired_meta = teams["header"]
    if (
        meta["tasks"] != HANDOFF_TRANSFER
        or not meta.get("mixed")
        or meta["exposures"]
        or meta["repeats"] < 4
        or meta["model"] != primary["model"]
        or meta["binary_sha256"] != after["binary_sha256"]
        or set(range(meta["seed"], meta["seed"] + meta["repeats"])).intersection(
            range(paired_meta["seed"], paired_meta["seed"] + paired_meta["repeats"])
        )
    ):
        raise ValueError(
            "New online transfer needs fresh inputs and one continuing history"
        )
    for row in stream:
        check_receipt(row)
    ledger = session_ledger(stream)
    windows, changes = continuous(stream)
    return dict(
        header=candidate,
        replay=replay,
        teams=teams,
        narrow=narrow,
        wide=wide,
        online=dict(
            header=meta,
            windows=windows,
            changes=changes,
            ledger=ledger,
            **one_view(stream, "cold", "online"),
        ),
        recovery=history,
        shared=verify_shared(read(files["shared"]), after["binary_sha256"]),
        scopes=scope_run(files["scopes"], after),
        upgrade=verify_shared(
            read(files["upgrade"]), after["binary_sha256"], primary["binary_sha256"]
        ),
    )


def transfer_check(paths, primary):
    """Match old and new binaries on the entire fresh repair set, including failures."""
    runs = [complete(path) for path in paths]
    (a, old), (b, new) = runs
    if (
        a["binary_sha256"] == b["binary_sha256"]
        or primary["binary_sha256"] not in (a["binary_sha256"], b["binary_sha256"])
        or a["model"] != b["model"]
        or a["model"] != primary["model"]
        or any(a[k] != b[k] for k in ("seed", "repeats", "tasks", "arms", "exposures"))
        or a["repeats"] < 2
        or a["tasks"] != FOLLOWUPS
        or set(range(a["seed"], a["seed"] + a["repeats"]))
        & set(range(primary["seed"], primary["seed"] + primary["repeats"]))
    ):
        raise ValueError(
            "Expected two builds with matching held-out scenarios and the primary model"
        )

    def inputs(rows):
        return {
            (r["task"], r["seed"], r["arm"]): (question_digest(r), r["input_sha256"])
            for r in rows
        }

    if inputs(old) != inputs(new) or any(
        not re.fullmatch("[a-f0-9]{64}", r.get("input_sha256", "")) for r in old + new
    ):
        raise ValueError("Before and after builds saw different files")
    comparisons = [one_view(rows, "cold", "full") for _, rows in runs]
    contrast = paired(
        [
            dict(r, arm=name)
            for name, rows in (("old", old), ("new", new))
            for r in rows
            if r["arm"] == "full"
        ],
        "old",
        "new",
    )
    return dict(manifests=[a, b], comparisons=comparisons, between=summarize(contrast))


def recovery_reference(paths, primary):
    """Before/after binaries must face identical changing files and chat IDs."""
    results = {}
    for name, old, new in zip(("continuity", "relearn"), paths, primary, strict=True):
        if new is None:
            raise ValueError("Recovery reference requires both current schedules")
        meta, summary = continuity_run(old, extended=name == "relearn")
        previous, current = read(old), read(new)
        header = current[0]
        if (
            meta["model"] != header["model"]
            or meta["seed"] != header["seed"]
            or meta["binary_sha256"] == header["binary_sha256"]
        ):
            raise ValueError(
                "Recovery requires different binaries, same model and seed"
            )

        def inputs(run):
            return {
                (r["arm"], r["task"]): (
                    r["chat"],
                    r["input_sha256"],
                    question_digest(r),
                )
                for r in run[1:-1]
            }

        if inputs(previous) != inputs(current):
            raise ValueError("Recovery replay inputs changed between builds")
        results[name] = dict(manifest=meta, **summary)
    if len({s["manifest"]["binary_sha256"] for s in results.values()}) != 1:
        raise ValueError("Recovery reference requires one previous build")
    return results


def recipe_replay(reference, replay, current, *, documents=False):
    """Revisit the earlier inputs without counting them as independent new cases."""
    families = DOCUMENT_FAMILIES if documents else REPLAY_FAMILIES
    old, left = core_run(reference, families=families if documents else None)
    new, right = core_run(replay, families=families)
    if (
        old["binary_sha256"] == new["binary_sha256"]
        or new["binary_sha256"] != current["binary_sha256"]
        or new["model"] != current["model"]
        or any(old[k] != new[k] for k in ("seed", "checkpoints", "repeats", "model"))
        or old["repeats"] < 2
        or old["repeats"] % 2
        or len(new["checkpoints"]) < 2
    ):
        raise ValueError(
            "Replay requires the same model and study protocol on both builds"
        )
    left = [r for r in left if r["group"] in families]

    def inputs(rows):
        result = {}
        for row in rows:
            key = (row["group"], row["phase"], row["exposures"], row["seed"])
            digest = row.get("input_sha256", "")
            if not re.fullmatch("[a-f0-9]{64}", digest) or key in result:
                raise ValueError("Invalid replay input")
            result[key] = digest
        return result

    if inputs(left) != inputs(right):
        raise ValueError("Different replay inputs or practice")
    joined = []
    for key, cases in (("old", left), ("new", right)):
        for row in cases:
            if row["phase"] == "probe" and row["exposures"] == max(new["checkpoints"]):
                cached, prefix = row.get("first_cached"), row.get("first_input")
                if (
                    type(cached) is not int
                    or type(prefix) is not int
                    or not (0 <= cached <= prefix and prefix > 0)
                ):
                    raise ValueError("Invalid replay cache measurements")
                joined.append(dict(row, arm=key))
    pairs = paired(joined, "old", "new")
    if documents:

        def within(rows):
            cases = paired(rows, "0", str(max(new["checkpoints"])))
            return dict(
                families={
                    g: summarize(p)
                    for g, p in split(cases, lambda x: x[0]["group"]).items()
                },
                **summarize(cases),
            )

        return dict(
            original=old,
            manifest=new,
            earlier=within(left),
            current=within(right),
            **summarize(pairs),
        )
    return dict(
        manifest=new,
        families={
            g: summarize(p) for g, p in split(pairs, lambda x: x[0]["group"]).items()
        },
        repeated_loads=[
            sum(
                max(0, item[i].get("calls", []).count("load_skill") - 1)
                for item in pairs
                if item[0]["group"] == "skill"
            )
            for i in (0, 1)
        ],
        **summarize(pairs),
    )


def prior_names(paths):
    if len(paths) not in (3, 4):
        raise ValueError(
            "--prior expects advanced, core, online and optionally ablation"
        )
    return ("advanced", "core", "online", "ablation")[: len(paths)]


def previous_study(paths, manifests, *, records=None):
    """Keep the independent earlier build and seeds out of the primary estimates."""
    earlier = {}
    for name, path in zip(prior_names(paths), paths, strict=True):
        if name == "core":
            header, rows = core_run(path)
        elif name == "ablation":
            header, rows = complete(path, arms=["observe", "prompt", "actions", "full"])
        else:
            header, rows = complete(path, online=name == "online")
        main = manifests[name]
        if (
            header["model"] != main["model"]
            or header["binary_sha256"] == main["binary_sha256"]
            or not 2 <= header["repeats"] <= main["repeats"]
            or header["repeats"] % 2
            or main["repeats"] % 2
            or any(
                header.get(k) != main.get(k)
                for k in (
                    "arms",
                    "tasks",
                    "exposures",
                    "checkpoints",
                    "mixed",
                )
            )
            or set(range(main["seed"], main["seed"] + main["repeats"]))
            & set(range(header["seed"], header["seed"] + header["repeats"]))
        ):
            raise ValueError(
                "Prior study needs matching protocols with a different binary and new seeds"
            )
        if name == "online":
            session_ledger(rows)
        if name != "core" and any(
            not re.fullmatch("[a-f0-9]{64}", r.get("input_sha256", "")) for r in rows
        ):
            raise ValueError("Missing prior study fixture digest")
        before, after = (
            ("0", str(max(header["checkpoints"])))
            if name == "core"
            else ("cold", "online" if name == "online" else "full")
        )
        if name == "ablation":
            before = "observe"
        if records is not None:
            records[name] = rows
        earlier[name] = dict(header=header, **summarize(paired(rows, before, after)))
        if name == "advanced" and any(row["group"] == "tables" for row in rows):
            earlier[name]["sensitivity"] = sensitivity(rows)
        if name == "ablation":
            earlier[name]["marginal"] = marginal_effects(rows)
    if len({r["header"]["binary_sha256"] for r in earlier.values()}) != 1:
        raise ValueError("The prior study must use one build")
    return earlier


VERIFY_RUNS = ("advanced", "core", "online", "ablation", "toolbox")
VERIFY_REVIEW = ("lifecycle", "drafts", "comparison")


def distinct_inputs(original, repeated):
    """Each new test request needs fresh content, even across the four protocols."""
    seen = {
        (r["task"], r["input_sha256"])
        for rows in original
        for r in rows
        if r["type"] == "probe"
    }
    new = set()
    for rows in repeated:
        inputs = set()
        for r in rows:
            if r["type"] != "probe":
                continue
            name = r["task"], r["seed"]
            identity = r["task"], r["input_sha256"]
            if name in inputs:
                continue  # matching digests across arms checked in complete and core_run
            if identity in seen or identity in new:
                raise ValueError("The verification repeated an earlier test input")
            inputs.add(name)
            new.add(identity)
    return len(new)


def verification_study(directory, manifests, source_rows, expected):
    """Verify the shipped binary on new seeds. Keep the original estimates intact."""
    files = {name: directory / (name + ".jsonl") for name in VERIFY_RUNS}
    raw = {}
    views = previous_study([files[k] for k in VERIFY_RUNS[:-1]], manifests, records=raw)
    protocols = {
        "core": ("0", str(max(manifests["core"]["checkpoints"]))),
        "advanced": ("cold", "full"),
        "online": ("cold", "online"),
        "ablation": ("observe", "full"),
    }
    for name, arms in protocols.items():
        header = views[name]["header"]
        if (
            header["binary_sha256"] != expected["binary_sha256"]
            or header["repeats"] != manifests[name]["repeats"]
            or (
                name != "core"
                and (
                    not header.get("fresh_folders") or not header.get("verify_sessions")
                )
            )
        ):
            raise ValueError(
                "Wrong build, trial count or memory protocol in the verification"
            )
        for row in raw[name]:
            check_receipt(row)
        views[name].update(one_view(raw[name], *arms))
    views["unique"] = distinct_inputs(source_rows, raw.values())
    checkpoints = manifests["core"]["checkpoints"]
    views["curve"] = [
        dict(
            at=n,
            **totals(
                [r for r in raw["core"] if r["type"] == "probe" and r["exposures"] == n]
            ),
        )
        for n in checkpoints
    ]
    views["families"] = one_view(
        [r for r in raw["core"] if r["family"] in FAMILIES], *protocols["core"]
    )
    views["online"]["windows"], views["online"]["changes"] = continuous(raw["online"])
    views["online"]["ledger"] = session_ledger(raw["online"])
    menu = views["toolbox"] = toolbox_run(
        files["toolbox"], views["online"]["header"], raw["online"]
    )
    if not menu["header"].get("verify_sessions"):
        raise ValueError("Incomplete session checks on the common menu")
    review_paths = [directory / (k + ".jsonl") for k in VERIFY_REVIEW]
    review = views["review"] = earlier_review(review_paths, expected["model"])
    if review["sha256"] != expected["binary_sha256"] or abs(
        review["seed"] - manifests["comparison"]["seed"]
    ) < max(review["effect"]["before"]["n"], manifests["comparison"].get("repeats", 1)):
        raise ValueError(
            "Prompt verification needs the updated executable and fresh requests"
        )
    review["header"], review["phases"] = lifecycle(review_paths[0])
    if (directory / "matrix").is_dir():
        views["controlled"] = fixture_records(directory / "matrix")
    if (directory / "guides.jsonl").is_file():
        parent = next(
            p["current"] for p in review["phases"] if p["phase"] == "review-denied"
        )
        views["guides"] = guide_study(directory / "guides.jsonl", expected, parent)
    return views


SUPPLEMENT = ("partial", "scripted-scopes", "shared", "upgrade")


def supplementary_checks(folder, reference, rows):
    """Summarize a stopped stream only through the last fully matched triplet."""
    files = {name: folder / (name + ".jsonl") for name in SUPPLEMENT}
    header, *attempts = read(files["partial"])
    if (
        header.get("arms") != TOOLBOX_ARMS
        or header.get("toolbox") != TOOLBOX
        or any(
            header[k] != reference[k]
            for k in (
                "model",
                "binary_sha256",
                "tasks",
                "seed",
                "repeats",
                "mixed",
                "exposures",
            )
        )
        or not attempts
        or not attempts[-1].get("infrastructure_failure")
    ):
        raise ValueError("Expected an interrupted common-menu run with matching inputs")
    matched = []
    n = (len(attempts) - 1) // len(TOOLBOX_ARMS)
    controls = [r for r in rows if r["arm"] == "online"]
    if not 0 < n < len(controls):
        raise ValueError("Invalid completed prefix")
    positions = Counter()
    saved = Counter()
    for i, expected in enumerate(controls[:n]):
        profile = expected["group"]
        for pos, arm in enumerate(rotation(TOOLBOX_ARMS, positions[profile])):
            row = attempts[3 * i + pos]
            info, version, trial = check_receipt(checked(row))
            if (
                row["arm"] != arm
                or row["order"] != pos
                or row["type"] != "probe"
                or any(
                    row[k] != expected[k]
                    for k in ("task", "seed", "group", "input_sha256")
                )
                or question_digest(row) != question_digest(expected)
                or (
                    arm == "observe"
                    and (
                        version
                        or trial
                        or info.get("prepared")
                        or info.get("prompt_applied")
                        or row["after"]
                    )
                )
            ):
                raise ValueError("Unmatched common-menu triplet")
            if arm == "cold":
                saved[arm] = 0
            saved[arm] += saved_session(row)
            if row["persisted_sessions"] != saved[arm]:
                raise ValueError("Wrong common-menu session count")
            matched.append(row)
        positions[profile] += 1
    session_ledger(matched)
    current = read(files["shared"])
    digest = current[0]["binary_sha256"]
    scopes = read(files["scripted-scopes"])[0]
    return dict(
        header=header,
        planned=len(controls),
        unpaired=len(attempts) - 3 * n,
        cold=summarize(paired(matched, "cold", "online")),
        observed=summarize(paired(matched, "observe", "online")),
        saved=saved["online"],
        observed_saved=saved["observe"],
        updated=digest,
        shared=verify_shared(current, digest),
        upgrade=verify_shared(
            read(files["upgrade"]), digest, reference["binary_sha256"]
        ),
        scopes=scope_run(files["scripted-scopes"], dict(scopes, binary_sha256=digest)),
    )


def collect(args):
    advanced, probes = complete(args.advanced)
    online, continued = complete(args.online, online=True)
    arms = ["observe", "prompt", "actions", "full"]
    ablation, isolated = complete(args.ablation, arms=arms)
    core, baseline = core_run(args.core)
    review_meta, phases = lifecycle(args.lifecycle)
    comparison, revision_effect = reviewed_comparison(args.comparison, phases)
    draft_meta, drafts = draft_results(
        args.drafts, next(p["current"] for p in phases if p["phase"] == "review-denied")
    )
    continuity, stress = continuity_run(args.continuity)
    manifests = dict(
        continuity=continuity,
        advanced=advanced,
        online=online,
        core=core,
        ablation=ablation,
        lifecycle=review_meta,
        comparison=comparison,
        drafts=draft_meta,
    )
    relearn = None
    if args.relearn:
        run, relearn = continuity_run(args.relearn, extended=True)
        if run["seed"] == continuity["seed"]:
            raise ValueError("Recovery needs its own independent inputs")
        manifests["relearn"] = run
    if len({x["model"] for x in manifests.values()}) != 1:
        raise ValueError("Mixed model identities")
    if set(advanced["tasks"]) != set(TASKS) or advanced["repeats"] < 2:
        raise ValueError(
            "A complete advanced run must include every case and multiple held-out inputs"
        )
    for run in (probes, continued, isolated):
        if any(
            not re.fullmatch("[a-f0-9]{64}", r.get("input_sha256", "")) for r in run
        ):
            raise ValueError("Missing fixture digest in the advanced run")
    if not online.get("mixed") or online["exposures"] != 0:
        raise ValueError(
            "The online comparison must interleave workflows in one initially empty database"
        )
    if len({x["binary_sha256"] for x in manifests.values()}) != 1:
        raise ValueError("Confirm every primary comparison on the same native binary")
    windows, changes = continuous(continued)
    series = dict(
        advanced=one_view(probes, "cold", "full"),
        online=one_view(continued, "cold", "online"),
        core=one_view(baseline, "0", str(max(core["checkpoints"]))),
    )
    curves = [
        dict(
            at=point,
            **totals(
                [
                    r
                    for r in baseline
                    if r["type"] == "probe" and r["exposures"] == point
                ]
            ),
        )
        for point in core["checkpoints"]
    ]
    effects = {}
    for arm in arms:
        if arm != "observe":
            paired(isolated, "observe", arm)
        effects[arm] = totals([r for r in isolated if r["arm"] == arm])
    effects["paired"] = one_view(isolated, "observe", "full")
    effects["marginal"] = marginal_effects(isolated)
    prior = previous_study(args.prior, manifests) if args.prior else None
    replication = None
    if args.replication:
        replication = previous_study(args.replication, manifests)
        for key, trial in replication.items():
            if not prior or key not in prior:
                continue
            earlier = prior[key]["header"]
            other = trial["header"]
            if earlier["binary_sha256"] == other["binary_sha256"] or not set(
                range(earlier["seed"], earlier["seed"] + earlier["repeats"])
            ).isdisjoint(range(other["seed"], other["seed"] + other["repeats"])):
                raise ValueError("Replication reuses the earlier build or inputs")
    predecessor = None
    if getattr(args, "predecessor", None):
        predecessor = previous_study(args.predecessor[:4], manifests)
        for key, trial in predecessor.items():
            header = trial["header"]
            for study in (prior, replication):
                if not study or key not in study:
                    continue
                earlier = study[key]["header"]
                if earlier["binary_sha256"] == header["binary_sha256"] or not set(
                    range(earlier["seed"], earlier["seed"] + earlier["repeats"])
                ).isdisjoint(range(header["seed"], header["seed"] + header["repeats"])):
                    raise ValueError("Previous build duplicates a study or inputs")
    documents = None
    if args.document_check:
        documents = recipe_replay(*args.document_check, core, documents=True)
        if predecessor:
            extra = recipe_replay(
                args.predecessor[-1], args.document_check[-1], core, documents=True
            )
            if (
                extra["original"]["binary_sha256"]
                != predecessor["core"]["header"]["binary_sha256"]
            ):
                raise ValueError("Different previous binary for document check")
            documents["previous"] = extra["earlier"]
            documents["previousManifest"] = extra["original"]
        if (
            replication
            and documents["original"]["binary_sha256"]
            != replication["core"]["header"]["binary_sha256"]
        ):
            raise ValueError("Document comparison must use the replication build")
        tested = documents["manifest"]
        probes_seen = set(range(tested["seed"], tested["seed"] + tested["repeats"]))
        for h in [core] + [
            s["core"]["header"] for s in (prior, replication, predecessor) if s
        ]:
            if probes_seen.intersection(range(h["seed"], h["seed"] + h["repeats"])):
                raise ValueError("Additional document checks require fresh seeds")
    data = dict(
        model=advanced["model"],
        source=args.base,
        date=max(m["started_utc"] for m in manifests.values())[:10],
        manifests=manifests,
        series=series,
        curves=curves,
        windows=windows,
        changes=changes,
        ledger=session_ledger(continued),
        continuity=stress,
        relearn=relearn,
        recoveryBefore=(
            recovery_reference(args.before_recovery, [args.continuity, args.relearn])
            if args.before_recovery
            else None
        ),
        prior=prior,
        replication=replication,
        predecessor=predecessor,
        skillCheck=(
            skill_comparison(args.skill_check, predecessor["core"]["header"], core)
            if getattr(args, "skill_check", None)
            else None
        ),
        shared=(
            verify_shared(read(args.shared), core["binary_sha256"])
            if getattr(args, "shared", None)
            else None
        ),
        toolbox=(
            toolbox_run(args.toolbox, online, continued)
            if getattr(args, "toolbox", None)
            else None
        ),
        handoffCheck=(
            handoff_check(args.predecessor[0], args.handoff_check, advanced)
            if getattr(args, "handoff_check", None)
            else None
        ),
        documentCheck=documents,
        replay=recipe_replay(args.prior[1], args.replay, core) if args.replay else None,
        transfer=transfer_check(args.transfer, advanced) if args.transfer else None,
        earlier=(
            earlier_review(args.earlier, advanced["model"]) if args.earlier else None
        ),
        ablation=effects,
        lifecycle=phases,
        revisionEffect=revision_effect,
        drafts=drafts,
        sensitivity=sensitivity(probes),
        catalogue=catalogue_summary(probes),
        examples=illustrative_requests(),
        controlled=fixture_records(args.matrix),
        local=sum(t not in COMPONENTS for t in CATALOGUE),
        components=len(COMPONENTS),
        native=len(TASKS) - len(CATALOGUE),
    )
    if getattr(args, "pilot", None):
        include_pilot(data, args.predecessor[0], args.pilot, advanced)
    if getattr(args, "handoff_repeat", None):
        source = read(args.handoff_repeat)[0]["binary_sha256"]
        if source in (
            advanced["binary_sha256"],
            data["handoffCheck"].get("pilotHeader", {}).get("binary_sha256"),
        ):
            raise ValueError("Repeated delegation study requires an independent build")
        repeat = handoff_check(
            args.predecessor[0],
            args.handoff_repeat,
            dict(advanced, binary_sha256=source),
        )
        data["handoffCheck"]["repeat"] = repeat["current"]
        data["handoffCheck"]["repeatHeader"] = repeat["header"]
    if getattr(args, "followup", None):
        data["followup"] = followup_study(args, advanced)
        data["followup"]["source"] = getattr(args, "updated_base", None) or args.base
        if getattr(args, "verification", None):
            data["verification"] = verification_study(
                args.verification,
                manifests,
                (probes, baseline, continued, isolated),
                data["followup"]["header"],
            )
    if getattr(args, "supplement", None):
        data["supplement"] = supplementary_checks(args.supplement, online, continued)
        data["supplement"]["base"] = args.updated_base
    return data


def safe_json(data):
    return (
        json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )


def refresh(template, data):
    start = "<" + 'script id="measurements" type="application/json">'
    end = "<" + "/script>"
    if template.count(start) != 1:
        raise ValueError("Missing or repeated report measurement element")
    prefix, tail = template.split(start)
    _, suffix = tail.split(end, 1)
    return prefix + start + safe_json(data) + end + suffix


def replay_guide(args, runs):
    """Create a portable local command from archive names, without host paths."""
    root = "build/evidence"
    inputs = {path: f"{root}/{name}.jsonl" for name, path in runs.items()}
    command = [
        "python",
        "cpp/benchmarks/learning_dashboard.py",
        "--template",
        root + "/gaiacpp-learning.html",
        "--output",
        "build/learning-rebuilt.html",
        "--matrix",
        root + "/matrix",
    ]
    for key, value in vars(args).items():
        if key in ("output", "package", "template", "matrix") or value is None:
            continue
        command.append("--" + key.replace("_", "-"))
        if key in ("base", "updated_base"):
            if not re.fullmatch("[a-zA-Z0-9_.-]{1,64}", value):
                raise ValueError("Nonportable source identifier")
            command.append(value)
        elif key in ("followup", "verification", "supplement"):
            command.append(root + "/" + key)
        else:
            paths = value if isinstance(value, (list, tuple)) else [value]
            command.extend(inputs[path] for path in paths)
    return (
        "gaiacpp learning | Check the evidence offline\n\n"
        "Extract this archive into build/evidence under the matching source checkout.\n"
        "Run the following command from the repository root with the project Python environment.\n"
        "It rebuilds the tables and charts from the recorded grades, costs and memory events.\n"
        "The model, personal memory and previous executables are unnecessary.\n\n"
        + " ".join(command)
        + "\n\nCompare build/learning-rebuilt.html with build/evidence/gaiacpp-learning.html.\n"
        "Their UTF-8 text should match. The archive excludes original responses and cannot\n"
        "independently regrade them. A successful replay verifies the published arithmetic\n"
        "and evidence checks. It does not authenticate the machine or model.\n"
    )


def export(args, data, html):
    # Share synthetic evidence and counts only. No databases, server logs,
    # credentials, real file paths or actual conversation archives.
    with zipfile.ZipFile(args.package, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("gaiacpp-learning.html", html)
        z.writestr("summary.json", json.dumps(data, indent=2))
        runs = {
            name: getattr(args, name)
            for name in (
                "advanced",
                "continuity",
                "online",
                "core",
                "ablation",
                "lifecycle",
                "comparison",
                "drafts",
            )
        }
        if getattr(args, "supplement", None):
            for name in SUPPLEMENT:
                runs["supplement/" + name] = args.supplement / (name + ".jsonl")
        if getattr(args, "shared", None):
            runs["shared"] = args.shared
        if getattr(args, "followup", None):
            for name in FOLLOWUP_RUNS:
                runs["followup/" + name] = args.followup / (name + ".jsonl")
        if getattr(args, "verification", None):
            if "guides" in data["verification"]:
                runs["verification/guides"] = args.verification / "guides.jsonl"
            for name in VERIFY_RUNS + VERIFY_REVIEW:
                runs["verification/" + name] = args.verification / (name + ".jsonl")
        if getattr(args, "handoff_check", None):
            runs["handoff"] = args.handoff_check
        if getattr(args, "handoff_repeat", None):
            runs["pilot/repeat"] = args.handoff_repeat
        if getattr(args, "pilot", None):
            runs["pilot/handoff"], runs["pilot/skills"] = args.pilot
        if getattr(args, "toolbox", None):
            runs["toolbox"] = args.toolbox
        if args.relearn:
            runs["relearn"] = args.relearn
        if args.replay:
            runs["replay"] = args.replay
        if args.replication:
            for name, path in zip(
                prior_names(args.replication), args.replication, strict=True
            ):
                runs["replication/" + name] = path
        if getattr(args, "predecessor", None):
            for name, path in zip(
                ("advanced", "core", "online", "ablation", "documents"),
                args.predecessor,
                strict=True,
            ):
                runs["predecessor/" + name] = path
        if getattr(args, "skill_check", None):
            runs.update(
                {
                    "skills/previous": args.skill_check[0],
                    "skills/current": args.skill_check[1],
                }
            )
        if args.document_check:
            runs.update(
                {
                    "documents/old": args.document_check[0],
                    "documents/new": args.document_check[1],
                }
            )
        if args.before_recovery:
            runs.update(
                {
                    "before/continuity": args.before_recovery[0],
                    "before/relearn": args.before_recovery[1],
                }
            )
        if args.prior:
            for name, path in zip(prior_names(args.prior), args.prior, strict=True):
                runs["prior/" + name] = path
        if args.transfer:
            runs.update(
                {"transfer/old": args.transfer[0], "transfer/new": args.transfer[1]}
            )
        if args.earlier:
            for name, path in zip(
                ("lifecycle", "drafts", "comparison"), args.earlier, strict=True
            ):
                runs["earlier/" + name] = path
        z.writestr("README.txt", replay_guide(args, runs))
        for name, path in runs.items():
            records = read(path)
            output = []
            for row in records:
                public = {
                    k: v
                    for k, v in row.items()
                    if k not in ("answer", "actual", "question", "expected")
                }
                if "question" in row:
                    public["question_sha256"] = question_digest(row)
                text = safe_json(public)
                if re.search(
                    r"(?i)users\\\\|/home/|bearer |api[_-]?key|gaia_sidecar_token", text
                ):
                    raise ValueError("Unexpected machine-specific detail in evidence")
                output.append(text)
            z.writestr(name + ".jsonl", "\n".join(output) + "\n")
        for family in FAMILIES:
            z.write(args.matrix / (family + ".jsonl"), "matrix/" + family + ".jsonl")
            if data.get("verification", {}).get("controlled"):
                z.write(
                    args.verification / "matrix" / (family + ".jsonl"),
                    "verification/matrix/" + family + ".jsonl",
                )
        for name in ("gaiacpp-learning.mdx", "gaiacpp-learning-history.html"):
            f = DEFAULT_REPORT.with_name(name)
            z.write(f, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in (
        "advanced",
        "continuity",
        "online",
        "core",
        "ablation",
        "lifecycle",
        "comparison",
        "drafts",
        "matrix",
    ):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument(
        "--base", required=True, help="Main commit on which this working tree was based"
    )
    parser.add_argument(
        "--shared", type=Path, help="Scripted four-process memory races"
    )
    parser.add_argument(
        "--toolbox", type=Path, help="Three-arm online run with the common tool list"
    )
    parser.add_argument(
        "--handoff-check",
        type=Path,
        help="Matched delegation replay on the report build",
    )
    parser.add_argument(
        "--pilot", nargs=2, type=Path, help="Intermediate delegation and skill replays"
    )
    parser.add_argument(
        "--handoff-repeat",
        type=Path,
        help="Independent build with the same first-use check",
    )
    parser.add_argument(
        "--followup",
        type=Path,
        help="Directory containing the isolated handoff and skill follow-up",
    )
    parser.add_argument(
        "--verification",
        type=Path,
        help="Updated full evaluation with fresh inputs and first-visit folders",
    )
    parser.add_argument(
        "--updated-base",
        help="Main commit of the updated executable when different from --base",
    )
    parser.add_argument(
        "--supplement",
        type=Path,
        help="Stopped common-menu study and separately scripted checks",
    )
    parser.add_argument("--template", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--package", type=Path)
    parser.add_argument(
        "--before-recovery",
        type=Path,
        nargs=2,
        metavar=("CONTINUITY", "RELEARN"),
        help="Older version on the same two stress tests",
    )
    parser.add_argument(
        "--relearn", type=Path, help="Optional long replay after rollback"
    )
    parser.add_argument(
        "--earlier",
        nargs=3,
        type=Path,
        metavar=("LIFECYCLE", "DRAFTS", "COMPARISON"),
        help="Optional separate development run on the same model",
    )
    parser.add_argument(
        "--transfer",
        nargs=2,
        type=Path,
        metavar=("ORIGINAL", "REVISED"),
        help="Fresh paired repair studies on the primary model",
    )
    parser.add_argument(
        "--prior",
        nargs="+",
        type=Path,
        metavar="FILE",
        help="Earlier advanced, core, online and optional four-arm runs on different seeds",
    )
    parser.add_argument(
        "--replication",
        nargs=4,
        type=Path,
        metavar=("ADVANCED", "CORE", "ONLINE", "ABLATION"),
        help="Separate intermediate build with its own inputs",
    )
    parser.add_argument(
        "--predecessor",
        nargs=5,
        type=Path,
        metavar=("ADVANCED", "CORE", "ONLINE", "ABLATION", "DOCUMENTS"),
        help="A fourth build comparison, including the matched document replay",
    )
    parser.add_argument(
        "--skill-check",
        nargs=2,
        type=Path,
        metavar=("EARLIER", "REVISED"),
        help="Two changing-skill streams on the previous and report binaries",
    )
    parser.add_argument(
        "--document-check",
        nargs=2,
        type=Path,
        metavar=("EARLIER", "REVISED"),
        help="Fresh paired presentations of indexed documents on two builds",
    )
    parser.add_argument(
        "--replay",
        type=Path,
        help="Earlier core cache and skill probes replayed on the report binary",
    )
    args = parser.parse_args()
    if args.updated_base and (
        not (args.followup or args.supplement)
        or not re.fullmatch("[0-9a-f]{40}", args.updated_base)
    ):
        parser.error(
            "--updated-base needs --followup or --supplement and a full hexadecimal commit"
        )
    if args.verification and not args.followup:
        parser.error("--verification needs the updated build identity from --followup")
    if args.followup and not (args.handoff_check and args.skill_check and args.relearn):
        parser.error("--followup needs --handoff-check, --skill-check and --relearn")
    if args.pilot and not (args.handoff_check and args.skill_check):
        parser.error("--pilot needs both --handoff-check and --skill-check")
    if args.handoff_repeat and not args.handoff_check:
        parser.error("--handoff-repeat requires --handoff-check")
    if args.handoff_check and not args.predecessor:
        parser.error("--handoff-check requires the earlier study in --predecessor")
    if args.skill_check and not args.predecessor:
        parser.error("--skill-check needs the previous binary in --predecessor")
    if args.predecessor and not (args.replication and args.document_check):
        parser.error("--predecessor needs --replication and --document-check")
    if args.replication and not args.prior:
        parser.error("--replication adds a third build to the --prior comparison")
    if args.replay and not args.prior:
        parser.error("--replay requires the earlier core evidence in --prior")
    data = collect(args)
    html = refresh(args.template.read_text(encoding="utf8"), data)
    if args.package:
        export(args, data, html)
    args.output.write_text(html, encoding="utf8", newline="\n")
    for name, experiment in data["series"].items():
        print(name, experiment["before"], experiment["after"])


if __name__ == "__main__":
    main()
