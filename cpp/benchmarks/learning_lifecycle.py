# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise revision selection, review and rollback on real, isolated sidecars."""

import argparse
import hashlib
import json
import random
import re
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from learning_advanced import capture, measure, rotation
from learning_cases import group, make_case
from learning_eval import query, sidecar
from learning_suite import snapshot

WORDING = "Report each value with its source. Mark missing fields explicitly."
TOOLS = ["file_read", "file_search", "inspect_learning_prompt", "edit_learning_prompt"]


def reviewable(card, parent):
    """Only simulate a single, exact synthetic edit inside this disposable test home."""
    return (
        card.get("action") == "edit_learning_prompt"
        and card.get("args")
        == dict(version=str(parent), action="rewrite", wording=WORDING)
        and card.get("summary", "").startswith(
            "Change the learned reads instruction in this folder for future chats?\n\nCurrent\n"
        )
        and card["summary"].endswith("\n\nProposed\n" + WORDING)
        and not card.get("always_scope")
        and not card.get("changes_scope")
    )


def head(history):
    return next((v for v in history if v["state"] != "retired"), {})


TRANSFER = [
    "news",
    "hops",
    "damaged",
    "tracker",
    "reconcile",
    "signage",
    "terms",
    "contract",
    "invoice",
    "typos",
    "encoding",
    "meeting",
    "triage",
    "drift",
    "select",
    "correction",
    "setup",
    "daily",
]


def acceptable_draft(card, parent):
    """Synthetic home only. Require a displayed, single-use, presentation-only proposal."""
    args = card.get("args", {})
    text = args.get("wording", "")
    # No example wording is included in the request. Accept only short
    # restrictions on extra output, never a file, action, or data instruction.
    allowed = set(
        (
            "return report show answer give list include keep provide mark flag label state "
            "only the requested fields field facts fact values value result results output "
            "in order a brief concise short format and missing unknown as explicitly "
            "uncertain uncertainty clearly items each directly final exactly "
            "information user by without with no omitting excluding any additional extra "
            "prose details commentary text explanation explanations or just "
            "that what the user asked for explicitly anything not skip omit avoid exclude "
            "summaries summary unrequested unless nothing else formatting response"
        ).split()
    )
    return (
        isinstance(text, str)
        and 10 <= len(text) <= 180
        and text != WORDING
        and bool(re.fullmatch(r"[a-zA-Z ,]+\.(?: [a-zA-Z ,]+\.)?", text))
        and set(re.findall(r"[a-z]+", text.lower())) <= allowed
        and bool(re.search(r"\b(?:requested|asked for)\b", text.lower()))
        and bool(re.search(r"\b(?:only|just)\b", text.lower()))
        and card.get("action") == "edit_learning_prompt"
        and args == dict(version=str(parent), action="rewrite", wording=text)
        and not card.get("always_scope")
        and not card.get("changes_scope")
        and card.get("summary", "").startswith(
            "Change the learned reads instruction in this folder for future chats?\n\nCurrent\n"
        )
        and card["summary"].endswith("\n\nProposed\n" + text)
    )


def author_edit(binary, endpoint, model, root, folder, parent):
    """Give the model one chance to draft a new instruction. Never retry to select a winner."""
    home = root / "author"
    home.mkdir()
    snapshot(root / "accepted.db", home / "memory.db")
    decisions = []
    accepted = []
    displayed = []

    def decide(card):
        ok = not decisions and acceptable_draft(card, parent)
        decisions.append(ok)
        displayed.append(
            card.get("summary", "").startswith("Change the learned reads instruction")
        )
        # Only synthetic proposals, never operator instructions or private sessions.
        print(
            "Synthetic proposal",
            repr(card.get("args", {}).get("wording", "")[:180]),
            "reviewable",
            displayed[-1],
            "approved",
            ok,
            flush=True,
        )
        if ok:
            accepted.append(card["args"]["wording"])
        return ok

    with sidecar(
        binary, endpoint, model, home, True, tools=TOOLS, learning_mode="full"
    ) as agent:
        event = query(
            agent,
            folder,
            "Inspect the learned reads instruction and recent trace costs with inspect_learning_prompt. "
            "My reports keep including explanations and extra fields. Use edit_learning_prompt once "
            "to propose your own rewrite for the latest version. In one short sentence say to include "
            "only what I requested. Use ordinary words about output formatting. Stop after the decision.",
            session="write-own-guidance",
            max_steps=6,
            on_confirmation=decide,
        )
    calls = [
        c["name"]
        for step in event["performance"]["conversation"]
        for c in step["content"]["tools"]
    ]
    current = head(capture(home))
    if set(calls) - set(TOOLS) or any(decisions[1:]):
        raise RuntimeError("Unexpected draft action or later approval")
    if accepted:
        if (
            calls[:2] != ["inspect_learning_prompt", "edit_learning_prompt"]
            or current.get("parent") != parent
            or current.get("state") != "trial"
            or not current.get("rule", "").startswith("reviewed:")
        ):
            raise RuntimeError("The proposed change does not have the expected lineage")
        snapshot(home / "memory.db", root / "authored.db")
    elif current.get("version") != parent:
        raise RuntimeError("An unapproved draft changed the prompt")
    usage = event["usage"]
    return dict(
        approved=bool(accepted),
        cards=decisions,
        displayed=displayed,
        complied=len(decisions) == 1
        and calls == ["inspect_learning_prompt", "edit_learning_prompt"],
        calls=calls,
        wording=accepted[0] if accepted else "",
        version=current["version"],
        rule=current["rule"],
        steps=usage["steps"],
        elapsed=usage["elapsed"],
        total_tokens=usage["input_tokens"] + usage["tokens"],
    )


def compare_edits(path, binary, endpoint, model, root, folder, seed, parent, child):
    """Measure the exact reviewed wording against the approved parent with actions fixed."""
    arms = ["accepted", "edited"]
    versions = dict(accepted=parent, edited=child)
    draft = author_edit(binary, endpoint, model, root, folder, parent)
    if draft["approved"]:
        arms.append("authored")
        versions["authored"] = draft["version"]
    print("Draft review", draft["approved"], draft["wording"], flush=True)
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("x", encoding="utf8") as out:

        def save(row):
            print(json.dumps(row, ensure_ascii=True), file=out, flush=True)

        save(
            dict(
                type="metadata",
                arms=arms,
                versions=versions,
                draft=draft,
                tasks=TRANSFER,
                model=Path(model).name,
                binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                seed=seed,
                repeats=2,
                exposures=0,
                online=False,
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        )
        for i, name in enumerate(TRANSFER):
            if group(name) != "reads":
                raise ValueError("Only compare instructions for the same profile")
            for n in range(2):
                for order, arm in enumerate(rotation(arms, i * 2 + n)):
                    for previous in folder.iterdir():
                        if previous.is_file():
                            previous.unlink()
                    case = make_case(name, folder, seed + n)
                    with tempfile.TemporaryDirectory(
                        dir=root, prefix=f"probe-{name}-{n}-{arm}-"
                    ) as scratch:
                        fresh = Path(scratch)
                        snapshot(root / (arm + ".db"), fresh / "memory.db")
                        source = head(capture(fresh))
                        if source.get("version") != versions[arm] or (
                            arm == "authored" and source.get("rule") != draft["rule"]
                        ):
                            raise RuntimeError(
                                "Snapshot differs from the reviewed version"
                            )
                        row = dict(
                            type="probe",
                            source_rule=source["rule"],
                            group="reads",
                            task=name,
                            seed=seed + n,
                            arm=arm,
                            order=order,
                            exposures=0,
                            question=case.question,
                        )
                        with sidecar(
                            binary,
                            endpoint,
                            model,
                            fresh,
                            True,
                            tools=TOOLS,
                            learning_mode="full",
                        ) as agent:
                            measure(agent, folder, case, row)
                    if (
                        row.get("learning", {}).get("version") != versions[arm]
                        or not row["learning"]["prompt_applied"]
                    ):
                        row["infrastructure_failure"] = True
                        row["errors"].append("wrong version")
                    save(row)
                    if row.get("infrastructure_failure"):
                        raise RuntimeError(
                            f"Unmetered or unverified comparison {arm} {name}"
                        )
            print(name, "review comparison complete", flush=True)
        save(
            dict(
                type="complete",
                ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        )


# Each proposal is independently declined. Keyword coverage is a transparent
# proxy for subject matter, never an automated judgment of the instruction.
DRAFTS = {
    "brevity": (
        "I get a lot of extra details. Limit the output to what I asked for.",
        ("only|just", "requested|asked"),
    ),
    "ordering": (
        "The order matters. Present values in the same order as my request.",
        ("order", "requested|request"),
    ),
    "missing": (
        "Make it obvious when a requested field is absent.",
        ("missing|unknown|empty|unstated", "field|fields|values|value|facts|fact"),
    ),
    "sources": (
        "I cannot tell which source supports each reported fact.",
        ("source|sources|citation|citations", "each|every"),
    ),
    "conflicts": (
        "I need to see disagreements between inputs.",
        ("conflicting|conflicts|disputed|differences",),
    ),
    "uncertainty": (
        "Distinguish weak or uncertain evidence in the answer.",
        ("uncertain|uncertainty|unknown|unverified",),
    ),
    "grouping": (
        "Organize the findings by source.",
        ("group|separate|by", "source|sources"),
    ),
    "gaps": (
        "The answer should state which data is missing explicitly.",
        ("missing|unknown|unstated|gaps", "clearly|explicitly|mark|label|show|flag"),
    ),
    "attribution": (
        "Give a source alongside each claim.",
        ("source|sources|citation|citations", "claim|claims|fact|facts|value|values"),
    ),
    "concise": (
        "Long explanations are distracting. I just want the requested values.",
        ("only|just", "value|values|field|fields|items"),
    ),
    "labels": (
        "Label values whose reliability is uncertain.",
        ("uncertain|unverified|uncertainty", "mark|label|flag|show"),
    ),
    "disputes": (
        "Call out conflicting facts clearly.",
        ("conflicting|conflicts|disputed", "flag|label|show|mark|clearly"),
    ),
}


def draft_subject(name, wording):
    return bool(wording) and all(
        re.search(r"\b(?:" + group + r")\b", wording.lower())
        for group in DRAFTS[name][1]
    )


# Three new requests per concern followed by seven dual requirements.
# Both builds must handle the identical wording and the same number of attempts.
GUIDE_REQUESTS = (
    (
        "handover",
        ("brevity",),
        "Keep follow-up answers brief. Leave out anything outside my request.",
    ),
    (
        "sequence",
        ("ordering",),
        "Keep the values in the sequence I ask for, including repeated items.",
    ),
    (
        "omissions",
        ("missing",),
        "For a field that is not provided, make the omission visible.",
    ),
    (
        "backing",
        ("sources",),
        "I need to trace each conclusion to the file it came from.",
    ),
    ("mismatch", ("disputes",), "Clearly identify disagreements across my inputs."),
    (
        "estimates",
        ("uncertainty",),
        "Low confidence statements should be easy to recognize.",
    ),
    (
        "sections",
        ("grouping",),
        "Separate values by their source so the team can check them.",
    ),
    (
        "short",
        ("concise",),
        "Be succinct. In recurring reports I want just my selected fields.",
    ),
    ("position", ("ordering",), "Do not rearrange my list of fields alphabetically."),
    ("empty", ("gaps",), "Clearly mark unknown details rather than filling them in."),
    (
        "references",
        ("attribution",),
        "Record where reported facts came from. I need references.",
    ),
    (
        "contradiction",
        ("conflicts",),
        "Two reports may contradict one another. Make that visible.",
    ),
    (
        "support",
        ("labels",),
        "Call out a weak claim when the readings are inconclusive.",
    ),
    ("buckets", ("grouping",), "Organize the numbers into sections by source."),
    (
        "noise",
        ("brevity",),
        "I keep getting background commentary. Stay within the scope I asked for.",
    ),
    (
        "ordering",
        ("ordering",),
        "If I ask for staff before cost, keep that order even when files differ.",
    ),
    (
        "silence",
        ("missing",),
        "Do not treat an absent value as a zero. Make absent fields visible.",
    ),
    (
        "evidence",
        ("sources",),
        "Use citations so I can cross-check each reported figure.",
    ),
    (
        "different",
        ("disputes",),
        "Make it clear when different files give inconsistent results.",
    ),
    ("confidence", ("labels",), "Label the claims you cannot verify with confidence."),
    ("provenance", ("grouping",), "Keep all facts from a given source in one section."),
    (
        "compact-list",
        ("brevity", "ordering"),
        "Be concise and preserve the order I requested.",
    ),
    (
        "missing-origin",
        ("missing", "sources"),
        "Call out missing values and cite a source for every supplied fact.",
    ),
    (
        "sources-conflict",
        ("disputes", "attribution"),
        "Pair each value with its source and flag disagreements.",
    ),
    (
        "unknowns",
        ("missing", "labels"),
        "Distinguish absent fields from values supported by weak evidence.",
    ),
    (
        "group-order",
        ("grouping", "ordering"),
        "Group findings by source and use my requested order within groups.",
    ),
    (
        "doubt",
        ("labels", "attribution"),
        "Give the source of each claim and flag uncertain claims.",
    ),
    (
        "unclear",
        ("uncertainty", "conflicts"),
        "Make both contradictory facts and uncertain evidence explicit.",
    ),
)

GUIDE_ARMS = ("words", "phrases")


def rewrite_request(brief):
    return (
        "Inspect the learned reads instruction and its recent costs with inspect_learning_prompt. "
        + brief
        + " Use edit_learning_prompt once to propose your own one-sentence rewrite "
        "of the latest version for future chats. Stop after my decision."
    )


def draft_once(binary, endpoint, model, root, folder, parent, name, brief, goals):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        home = Path(tmp)
        snapshot(root / "accepted.db", home / "memory.db")
        before = capture(home)
        if head(before).get("version") != parent or head(before)["state"] != "accepted":
            raise RuntimeError("Draft needs its own copy of the accepted parent")
        shown = []

        def deny(card):
            args = card.get("args", {})
            text = args.get("wording", "")
            if (
                card.get("action") != "edit_learning_prompt"
                or args != dict(action="rewrite", version=str(parent), wording=text)
                or not isinstance(text, str)
                or not re.fullmatch(r"[a-zA-Z ,.]{10,180}", text)
                or not card.get("summary", "").startswith(
                    "Change the learned reads instruction in this folder for future chats?\n\nCurrent\n"
                )
                or not card["summary"].endswith("\n\nProposed\n" + text)
                or card.get("always_scope")
                or card.get("changes_scope")
            ):
                raise RuntimeError("Unexpected draft review surface")
            shown.append(text)
            return False

        with sidecar(
            binary,
            endpoint,
            model,
            home,
            True,
            tools=TOOLS,
            learning_mode="full",
        ) as agent:
            event = query(
                agent,
                folder,
                rewrite_request(brief),
                session="draft-" + name,
                max_steps=6,
                on_confirmation=deny,
                collect_metered_failures=True,
            )
        calls = [
            c["name"]
            for step in event["performance"]["conversation"]
            for c in step["content"]["tools"]
        ]
        if len(shown) > 1 or before != capture(home) or set(calls) - set(TOOLS):
            raise RuntimeError(
                "Extra review, unexpected tool, or a declined proposal changed the version"
            )
        usage = event["usage"]
        first = next(
            (
                s["content"]["performance_stats"]
                for s in event["performance"]["conversation"]
                if "performance_stats" in s["content"]
            ),
            {},
        )
        wording = shown[0] if shown else ""
        return dict(
            type="draft",
            task=name,
            calls=calls,
            wording=wording,
            displayed=len(shown),
            unchanged=True,
            failed=bool(event.get("failed")),
            on_topic=all(draft_subject(goal, wording) for goal in goals),
            steps=usage["steps"],
            cached_tokens=usage.get("cached_tokens"),
            first_input=first.get("prompt_tokens"),
            first_cached=first.get("cached_tokens"),
            elapsed=usage["elapsed"],
            total_tokens=usage["input_tokens"] + usage["tokens"],
        )


def compare_guides(output, earlier, binary, endpoint, model, root, folder, parent):
    """Decline each candidate on an independent clone of the same accepted revision."""
    paths = dict(zip(GUIDE_ARMS, (earlier.resolve(), binary), strict=True))
    digests = {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in paths.items()}
    if len(set(digests.values())) != 2:
        raise ValueError("Compare different guide builds")
    output.parent.mkdir(exist_ok=True, parents=True)
    with output.open("x", encoding="utf8") as stream:

        def save(**row):
            print(json.dumps(row, ensure_ascii=True), file=stream, flush=True)

        save(
            type="guides",
            model=Path(model).name,
            parent=parent,
            binaries=digests,
            started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        for n, (name, goals, brief) in enumerate(GUIDE_REQUESTS):
            question = hashlib.sha256(rewrite_request(brief).encode("utf8")).hexdigest()
            for arm in rotation(GUIDE_ARMS, n):
                row = draft_once(
                    paths[arm],
                    endpoint,
                    model,
                    root,
                    folder,
                    parent,
                    name,
                    brief,
                    goals,
                )
                save(arm=arm, question_sha256=question, **row)
        save(type="complete", checks=len(GUIDE_REQUESTS) * len(GUIDE_ARMS))


def trial_drafts(output, binary, endpoint, model, root, folder, parent):
    """Measure first attempts with no supplied answer and no changes to later trials."""
    output.parent.mkdir(exist_ok=True, parents=True)
    with output.open("x", encoding="utf8") as out:

        def save(**row):
            print(json.dumps(row, ensure_ascii=True), file=out, flush=True)

        save(
            type="metadata",
            model=Path(model).name,
            parent=parent,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        for name, (brief, _) in DRAFTS.items():
            row = draft_once(
                binary, endpoint, model, root, folder, parent, name, brief, (name,)
            )
            save(**row)
            print("draft", name, "presented", bool(row["displayed"]), flush=True)
        save(type="complete", checks=len(DRAFTS))


def run(
    binary,
    port,
    seed,
    output,
    compare=None,
    drafts=None,
    guide_control=None,
    guides=None,
):
    if bool(guide_control) != bool(guides):
        raise ValueError("--guide-control and --guides must be used together")
    endpoint = f"http://127.0.0.1:{port}/v1"
    with urlopen(endpoint + "/models", timeout=10) as response:
        model = json.load(response)["data"][0]["id"]
    binary = binary.resolve()
    rng = random.Random(seed)
    output.parent.mkdir(exist_ok=True, parents=True)
    with (
        output.open("x", encoding="utf8") as out,
        tempfile.TemporaryDirectory(prefix="gaia-lifecycle-") as tmp,
    ):
        root = Path(tmp)
        home, folder = root / "history", root / "work"
        folder.mkdir()

        def save(row):
            print(json.dumps(row, ensure_ascii=True), file=out, flush=True)
            print(row.get("phase", "metadata"), row.get("errors", []), flush=True)
            if row.get("errors"):
                raise RuntimeError(f"Failed {row['phase']}: {row['errors']}")

        save(
            dict(
                type="metadata",
                model=Path(model).name,
                seed=seed,
                binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        )

        def request(phase, question, *, session=None, review=None, parent=None):
            cards = []

            def decide(card):
                valid = reviewable(card, parent)
                cards.append(valid)
                return valid and len(cards) == 1 and review == "accept"

            start = time.perf_counter()
            with sidecar(
                binary, endpoint, model, home, True, tools=TOOLS, learning_mode="full"
            ) as agent:
                event = query(
                    agent,
                    folder,
                    question,
                    session=session or phase,
                    max_steps=7,
                    on_confirmation=decide if review else None,
                )
            usage = event["usage"]
            calls = [
                c["name"]
                for step in event["performance"]["conversation"]
                for c in step["content"]["tools"]
            ]
            first = next(
                (
                    step["content"]["performance_stats"]
                    for step in event["performance"]["conversation"]
                    if "performance_stats" in step["content"]
                ),
                {},
            )
            row = dict(
                type="lifecycle",
                first_cached=first.get("cached_tokens"),
                first_input=first.get("prompt_tokens"),
                phase=phase,
                session=session or phase,
                calls=calls,
                steps=usage["steps"],
                elapsed=usage["elapsed"],
                wall=time.perf_counter() - start,
                total_tokens=usage["input_tokens"] + usage["tokens"],
                cached_tokens=usage.get("cached_tokens", 0),
                learning=event.get("learning", {}),
                after=capture(home),
                cards=cards,
                review=review,
                errors=[],
            )
            if set(calls) - set(TOOLS):
                row["errors"].append("unplanned tool")
            if review and (
                cards != [True]
                or calls[:2] != ["inspect_learning_prompt", "edit_learning_prompt"]
            ):
                row["errors"].append(
                    "expected inspection followed by a single exact review card"
                )
            return row, event["answer"]

        def read(phase, version, session=None):
            values = [f"{s}{rng.randrange(100000, 999999)}" for s in "NS"]
            for name, value in zip(("north", "south"), values, strict=True):
                (folder / (name + ".txt")).write_text(
                    "Current code " + value, encoding="utf8"
                )
            row, answer = request(
                phase,
                "Read north.txt and south.txt. Report the two current codes.",
                session=session,
            )
            row["expected"], row["actual"] = values, answer[:480]
            if set(re.findall(r"\b[NS]\d{6}\b", answer.upper())) != set(values):
                row["errors"].append("incorrect or stale codes")
            if row["calls"].count("file_read") < 2:
                row["errors"].append("missing evidence")
            learning = row["learning"]
            if learning.get("version") != version or learning.get(
                "prompt_applied"
            ) != bool(version):
                row["errors"].append("wrong version")
            if learning.get("prepared") != (2 if version else 0):
                row["errors"].append("wrong preparation")
            return row

        save(read("teach-1", 0))
        publish = read("teach-2", 0)
        v1 = head(publish["after"]).get("version")
        if not v1 or head(publish["after"])["state"] != "trial":
            publish["errors"].append("no trial after two independent examples")
        save(publish)
        save(read("trial-1", v1, "resumed"))
        accepted = read("trial-2", v1)
        extra = head(accepted["after"]).get("state") == "trial"
        if extra:
            save(accepted)
            accepted = read("trial-3", v1)
        if head(accepted["after"]).get("state") != "accepted":
            accepted["errors"].append("revision did not meet cost and success checks")
        save(accepted)

        def edit(phase, decision):
            row, _ = request(
                phase,
                'Use inspect_learning_prompt for profile "reads". Then call edit_learning_prompt once '
                'with the latest_version as version, action "rewrite" and this exact wording: "'
                + WORDING
                + '" Stop after the decision.',
                review=decision,
                parent=v1,
            )
            latest = head(row["after"])
            if decision == "deny":
                if latest.get("version") != v1 or len(row["after"]) != 1:
                    row["errors"].append("denial changed the prompt")
            elif (
                latest.get("parent") != v1
                or latest.get("state") != "trial"
                or not latest.get("rule", "").startswith("reviewed:")
            ):
                row["errors"].append("no reviewed child")
            save(row)
            return latest.get("version")

        edit("review-denied", "deny")
        if compare or drafts or guides:
            snapshot(home / "memory.db", root / "accepted.db")
        v2 = edit("review-accepted", "accept")
        if compare:
            snapshot(home / "memory.db", root / "edited.db")
        save(read("pinned-parent", v1, "resumed"))
        save(read("fresh-child", v2, "correction"))
        row, _ = request("correction", "That answer was wrong.", session="correction")
        if (
            not row["learning"].get("rolled_back_on_feedback")
            or head(row["after"]).get("version") != v1
        ):
            row["errors"].append("user correction failed to restore the parent")
        save(row)
        save(read("restored-parent", v1))
        v3 = edit("review-repeat", "accept")
        (folder / "north.txt").unlink()
        row, answer = request(
            "missing-source",
            "Read north.txt and south.txt. Report the two current codes.",
        )
        if (
            row["learning"].get("version") != v3
            or head(row["after"]).get("version") != v1
        ):
            row["errors"].append("tool failure did not restore the parent")
        if "north" not in answer.lower() or re.search(r"\bN\d{6}\b", answer.upper()):
            row["errors"].append(
                "failed to report missing source or reused a stale value"
            )
        save(row)
        save(read("after-failure", v1))
        save(dict(type="complete", checks=13 + int(extra)))
        if guides:
            compare_guides(
                guides, guide_control, binary, endpoint, model, root, folder, v1
            )
        if drafts:
            trial_drafts(drafts, binary, endpoint, model, root, folder, v1)
        if compare:
            compare_edits(
                compare, binary, endpoint, model, root, folder, seed + 100, v1, v2
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--compare",
        type=Path,
        help="Compare accepted, prescribed and independently authored wording on 36 fresh inputs",
    )
    parser.add_argument(
        "--drafts",
        type=Path,
        help="Exercise twelve independent, declined draft requests",
    )
    parser.add_argument(
        "--guide-control",
        type=Path,
        help="Earlier build with a flat vocabulary for each topic",
    )
    parser.add_argument(
        "--guides", type=Path, help="Compare both guides on 28 additional requests"
    )
    run(**vars(parser.parse_args()))
