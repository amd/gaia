# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Flag job `if:` conditions that silently inherit GitHub Actions' implicit success().

A job's `if:` expression is implicitly ANDed with `success()` unless the
expression itself calls one of the status-check functions (`success()`,
`failure()`, `cancelled()`, `always()`). So a condition like

    if: needs.version.outputs.dry_run == 'false'

does not mean "run when dry_run is false": it means "run when dry_run is
false AND every job in the transitive `needs:` chain succeeded". A job
anywhere upstream that reports `'skipped'` (a conditional path skipping on
purpose, not a failure) silently skips this job too, with nothing in the run
log to say why: the condition just never became true.

This is not hypothetical: it fully blocked v0.24.0's GitHub Release for three
retags (#3915-#3917), and a second, independent instance was found and fixed
in `release_components.yml`'s `redeploy-website` job (#3929) by manually
auditing every job in the file. This check automates that audit so the
pattern can't recur silently a third time.

The fix depends on what the job should do after a skipped ancestor. A job
that should only run after its predecessors succeed keeps today's behavior
explicitly: prefix with `!cancelled() &&` plus one
`needs.<job>.result == 'success'` check per job in `needs:`. When a needed
job itself runs with `always()` or `!cancelled()` without requiring its own
predecessors to succeed, that parent succeeding no longer implies the whole
chain succeeded, so guard every ancestor whose success is required, or
acknowledge the loosening explicitly. A job that must run anyway opts out
with `always()` (or `!cancelled()`) and then handles a 'skipped' or
'failure' result explicitly.

Only flags a job that has `needs:`. With no predecessor there is no ancestor
to skip, so the implicit success() AND cannot silently drop the job. Whether
the condition mentions `needs.` is irrelevant: the implicit AND applies
whenever the job has `needs:` and the expression holds no status function.

Runs as part of `python util/lint.py --all` and fails it. Run directly with
`python util/check_workflow_ancestor_skip.py`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml

# Anchor to the repo root so the script works regardless of CWD, matching the
# convention in util/check_workflow_triggers.py.
REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"

_STATUS_CALL_RE = re.compile(r"\b(?:success|failure|cancelled|always)\s*\(")
# Actions expression string literals are single-quoted; '' escapes a quote.
_STRING_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")


def _code_only(condition: str) -> str:
    """The expression with string literals blanked, so `'always()'` counts for nothing."""
    return _STRING_LITERAL_RE.sub("''", condition)


def _job_needs(job: Dict[str, Any]) -> List[str]:
    """The job's `needs:` entries (a bare string or a list in workflow YAML)."""
    needs = job.get("needs")
    if isinstance(needs, str):
        return [needs] if needs.strip() else []
    if isinstance(needs, list):
        return [str(entry) for entry in needs if str(entry).strip()]
    return []


def _job_if_conditions(workflow: Any) -> List[tuple]:
    """Every (job_id, if_expression, needs) triple with a non-empty `if:` string."""
    if not isinstance(workflow, dict):
        return []
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict):
        return []

    found = []
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            continue
        condition = job.get("if")
        if isinstance(condition, str) and condition.strip():
            found.append((job_id, condition, _job_needs(job)))
    return found


def run_check() -> int:
    """Validate every job's `if:` condition. 0 on success, 1 on error."""
    if not WORKFLOW_DIR.is_dir():
        print(f"[!] {WORKFLOW_DIR} not found", file=sys.stderr)
        return 1

    errors: List[str] = []
    checked = 0

    workflows = sorted(
        p for p in WORKFLOW_DIR.iterdir() if p.suffix in (".yml", ".yaml")
    )

    for path in workflows:
        try:
            workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            errors.append(f"{path.name}: failed to parse: {exc}")
            continue

        for job_id, condition, needs in _job_if_conditions(workflow):
            checked += 1
            if not needs:
                continue
            code = _code_only(condition)
            if _STATUS_CALL_RE.search(code):
                continue
            needs_list = ", ".join(needs)
            errors.append(
                f"{path.name}: job `{job_id}` has `needs: {needs_list}` and "
                f"`if: {condition.strip()}` with no success()/failure()/"
                f"cancelled()/always() call, so GitHub Actions implicitly ANDs "
                f"it with success(). A 'skipped' job anywhere in the transitive "
                f"needs: chain silently skips this job too, even when the "
                f"written condition would otherwise be true. If this job "
                f"should only run after its predecessors succeed, prefix with "
                f"`!cancelled() &&` plus one `needs.<job>.result == 'success'` "
                f"check per job in `needs:`. If a needed job itself runs with "
                f"`always()` or `!cancelled()` without requiring its own "
                f"predecessors to succeed, that parent succeeding no longer "
                f"implies the whole chain succeeded, so also guard every "
                f"ancestor whose success is required here, or acknowledge the "
                f"loosening explicitly. If it must run after a 'skipped' or "
                f"'failure' ancestor, prefix with `always() &&` (or "
                f"`!cancelled() &&`) and handle that outcome explicitly "
                f"(#3929, #3948)."
            )

    if errors:
        print("[!] Ancestor-skip risk found:", file=sys.stderr)
        for err in errors:
            print(f"    - {err}", file=sys.stderr)
        return 1

    print(f"[OK] {checked} job `if:` condition(s) checked for ancestor-skip risk.")
    return 0


if __name__ == "__main__":
    sys.exit(run_check())
