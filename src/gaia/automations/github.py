# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GitHub reads automations use: a token, and a branch's CI verdict."""

from __future__ import annotations

import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from gaia.automations.checks import program_on_path
from gaia.logger import get_logger

log = get_logger(__name__)

API = "https://api.github.com"


def github_token() -> Optional[str]:
    """``GITHUB_TOKEN``, else the gh CLI's login, else ``None`` (anonymous)."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    gh = program_on_path("gh")
    if not gh:
        return None
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv
            [gh, "auth", "token"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,  # a nonzero exit means "not logged in", handled below
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("Could not ask gh for its token, watching anonymously: %s", e)
        return None
    token = result.stdout.strip()
    return token if result.returncode == 0 and token else None


#: A run that ended these ways says nothing about the branch's health.
_NOT_A_VERDICT = frozenset(
    {"cancelled", "skipped", "neutral", "stale", "action_required"}
)

#: Runs fetched per page of a 100-item list, and the most pages fetched
#: for any one list. Ten pages of 100 is also where GitHub stops
#: serving a list from its start, so a longer global list needs the
#: per-workflow lookup below rather than more pages (see
#: :func:`ci_failures`).
_CI_RUNS_PER_PAGE = 100
_CI_MAX_PAGES = 10

#: When signed out, GitHub allows about 60 requests an hour. A check
#: on a busy repository can need one lookup per unseen workflow, so
#: past this many missing workflows an anonymous check stops and
#: asks for sign-in instead of spending requests it cannot finish.
_CI_ANON_WORKFLOW_LOOKUP_BUDGET = 40


def _ci_get_json(
    client: Any, url: str, params: Dict[str, str], headers: Dict[str, str]
) -> Any:
    response = client.get(url, params=params, headers=headers, timeout=30)
    if response.status_code in (403, 429):
        remaining = str(response.headers.get("x-ratelimit-remaining", ""))
        message = ""
        try:
            payload = response.json()
            if isinstance(payload, dict):
                message = str(payload.get("message", ""))
        except Exception as exc:
            message = response.text or str(exc)
        rate_limited = (
            response.status_code == 429
            or remaining == "0"
            or "rate limit" in message.lower()
        )
        if rate_limited:
            err = RuntimeError(
                f"GitHub rate-limited the CI check (HTTP {response.status_code}). Sign "
                "in to the gh CLI so GAIA checks with your account's higher limit."
            )
        else:
            err = RuntimeError(
                f"GitHub denied the CI check (HTTP {response.status_code})."
            )
        err.response = response
        err.status_code = response.status_code
        err.rate_limited = rate_limited
        raise err
    response.raise_for_status()
    return response.json()


def _paged_items(
    client: Any,
    url: str,
    params: Dict[str, str],
    headers: Dict[str, str],
    key: str,
):
    """Every item in a list endpoint, up to the page cap.

    Returns ``(items, total_count, capped)``. ``total_count`` is the
    largest the API reported, because past its serving limit GitHub
    answers with an empty page and a total of 0. ``capped`` means the
    last page fetched was full, so more items may follow.
    """
    items: List[Any] = []
    total: Optional[int] = None
    for page in range(1, _CI_MAX_PAGES + 1):
        payload = _ci_get_json(client, url, {**params, "page": str(page)}, headers)
        batch = payload.get(key) or []
        items.extend(batch)
        reported = payload.get("total_count")
        if isinstance(reported, int):
            total = reported if total is None else max(total, reported)
        if len(batch) < _CI_RUNS_PER_PAGE:
            return items, total, False
    return items, total, True


def _is_verdict(run: Dict[str, Any], full_name: str) -> bool:
    if run.get("conclusion") in _NOT_A_VERDICT:
        return False
    head = (run.get("head_repository") or {}).get("full_name") or full_name
    return str(head).lower() == full_name


def _record_latest(latest: Dict[Any, Dict[str, Any]], run: Dict[str, Any]) -> None:
    key = run.get("workflow_id") or run.get("path") or run.get("name")
    if key not in latest or run.get("created_at", "") > latest[key].get(
        "created_at", ""
    ):
        latest[key] = run


def _latest_workflow_verdict(
    client: Any,
    repo: str,
    workflow_id: Any,
    branch: str,
    headers: Dict[str, str],
    full_name: str,
    stop: Optional[threading.Event] = None,
):
    """The newest verdict run of one workflow, however old it is.

    Pages (100 newest first) only until a page holds a verdict, so a
    long streak of skipped or cancelled runs is stepped past without
    discarding a failure behind it. Returns ``(run, unknown)``: the
    newest verdict, or ``(None, False)`` when the workflow has no
    verdict run on the branch at all, or ``(None, True)`` when the
    page cap was reached without finding one, so the caller can name
    the workflow instead of hiding every other verdict behind an
    error for this one.
    """
    url = f"{API}/repos/{repo}/actions/workflows/{workflow_id}/runs"
    fetched = 0
    total: Optional[int] = None
    for page in range(1, _CI_MAX_PAGES + 1):
        if stop is not None and stop.is_set():
            raise RuntimeError(
                "GitHub rate-limited the CI check (stopped remaining "
                "workflow lookups). Sign in to the gh CLI so GAIA checks "
                "with your account's higher limit."
            )
        try:
            payload = _ci_get_json(
                client,
                url,
                {
                    "branch": branch,
                    "event": "push",
                    "status": "completed",
                    "per_page": str(_CI_RUNS_PER_PAGE),
                    "page": str(page),
                },
                headers,
            )
        except RuntimeError as exc:
            if stop is not None and "rate-limited" in str(exc):
                stop.set()
            raise
        batch = payload.get("workflow_runs") or []
        fetched += len(batch)
        reported = payload.get("total_count")
        if isinstance(reported, int):
            total = reported if total is None else max(total, reported)
        verdicts = [run for run in batch if _is_verdict(run, full_name)]
        if verdicts:
            return max(verdicts, key=lambda run: run.get("created_at", "")), False
        if len(batch) < _CI_RUNS_PER_PAGE:
            return None, False
    if total is not None and fetched >= total:
        return None, False
    return None, True


def _workflows_by_id(
    client: Any, repo: str, headers: Dict[str, str]
) -> Dict[Any, Dict[str, Any]]:
    """Every workflow GitHub lists for *repo*, keyed by workflow id."""
    workflows, _total, _capped = _paged_items(
        client,
        f"{API}/repos/{repo}/actions/workflows",
        {"per_page": str(_CI_RUNS_PER_PAGE)},
        headers,
        "workflows",
    )
    by_id: Dict[Any, Dict[str, Any]] = {}
    for workflow in workflows:
        workflow_id = workflow.get("id")
        if workflow_id is not None and workflow_id not in by_id:
            by_id[workflow_id] = workflow
    return by_id


def _workflow_dir_names(
    client: Any, repo: str, branch: str, headers: Dict[str, str]
) -> Optional[set]:
    """File names in ``.github/workflows`` on *branch*, or ``None``.

    One contents request covers every workflow path. ``None`` means
    the listing could not be read as a directory, so a missing-file
    verdict is unknown and nothing is dropped on that basis.
    """
    try:
        payload = _ci_get_json(
            client,
            f"{API}/repos/{repo}/contents/.github/workflows",
            {"ref": branch},
            headers,
        )
    except Exception as exc:
        response = getattr(exc, "response", None)
        status = getattr(exc, "status_code", None) or getattr(
            response, "status_code", None
        )
        rate_limited = bool(getattr(exc, "rate_limited", False))
        if status == 404:
            # Distinguish "workflows dir missing on an existing branch"
            # from "branch/ref cannot be read" (which must preserve failures).
            try:
                _ci_get_json(
                    client,
                    f"{API}/repos/{repo}/branches/{branch}",
                    {},
                    headers,
                )
            except Exception as branch_exc:
                response = getattr(branch_exc, "response", None)
                branch_status = getattr(branch_exc, "status_code", None) or getattr(
                    response, "status_code", None
                )
                branch_rate_limited = bool(getattr(branch_exc, "rate_limited", False))
                if branch_status == 404 or (
                    branch_status == 403 and not branch_rate_limited
                ):
                    return None
                raise
            return set()
        if status == 403 and not rate_limited:
            return None
        raise
    if not isinstance(payload, list):
        return None
    return {
        str(item.get("name"))
        for item in payload
        if isinstance(item, dict) and item.get("name")
    }


def _path_on_branch(path: Any, dir_names: Optional[set]) -> bool:
    """Whether a workflow path is still present on the branch.

    Only ``.github/workflows/`` files are looked for in the tree:
    ``dynamic/`` workflow paths never live there, and an unreadable
    listing (``dir_names is None``) proves nothing either way.
    """
    if not path or dir_names is None:
        return True
    path = str(path)
    if path.startswith("dynamic/") or not path.startswith(".github/workflows/"):
        return True
    return path.rsplit("/", 1)[-1] in dir_names


def _drop_removed_or_disabled(
    latest: Dict[Any, Dict[str, Any]],
    workflows_by_id: Dict[Any, Dict[str, Any]],
    dir_names: Optional[set],
) -> None:
    """Drop failing verdicts for workflows that can never run again.

    A disabled workflow's last failure can never be replaced, and a
    workflow whose file is gone from the branch is the same. Only
    positive evidence drops a verdict: a listed state other than
    ``active``, or a ``.github/workflows/`` path absent from the
    branch listing. Successful verdicts are left alone either way.
    """
    for key, run in list(latest.items()):
        if run.get("conclusion") == "success":
            continue
        workflow_id = run.get("workflow_id")
        entry = workflows_by_id.get(workflow_id) if workflow_id is not None else None
        state = entry.get("state") if entry else None
        if state is not None and state != "active":
            del latest[key]
            continue
        if not _path_on_branch(run.get("path"), dir_names):
            del latest[key]


def ci_failures(repo: str, branch: str, token: Optional[str]) -> List[str]:
    """Workflows whose latest finished run on *branch* failed, sorted.

    Only pushes to the branch in *repo* itself: a fork's PR from its own
    ``main`` is not this repo's main. Runs are grouped by workflow, not by run
    name, which a workflow can set per run. Cancelled and skipped runs are not
    a verdict, so a push that cancels a run never reads as a break or a fix.

    The run list is paged, not read once: a workflow that runs rarely (one
    touched only by some paths) can have its latest run past the first page.
    GitHub stops serving that list after its first 1000 runs and then
    answers with an empty page, so when the API reports more runs than
    were fetched, workflows with no verdict yet are looked up one by one,
    which reaches back as far as each workflow's own history. Hitting a
    page cap without knowing whether everything was seen raises instead
    of reporting a verdict the data cannot support. Workflows stopped
    for good (disabled, or their file gone from the branch) never
    count as failing, and a workflow whose verdict cannot be found
    is named as unknown instead of hiding the verdicts that were found.
    """
    import httpx

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "GAIA-discord-watch",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    repo = repo.strip().strip("/")
    full_name = repo.lower()
    # One client for every request: a fresh connection per request makes
    # the per-workflow lookup below take minutes on a busy repository.
    with httpx.Client() as client:
        runs, total, capped = _paged_items(
            client,
            f"{API}/repos/{repo}/actions/runs",
            {
                "branch": branch,
                "event": "push",
                "status": "completed",
                "per_page": str(_CI_RUNS_PER_PAGE),
            },
            headers,
            "workflow_runs",
        )
        latest: Dict[Any, Dict[str, Any]] = {}
        for run in runs:
            if _is_verdict(run, full_name):
                _record_latest(latest, run)
        workflows_by_id: Optional[Dict[Any, Dict[str, Any]]] = None
        dir_names: Optional[set] = None
        dir_fetched = False
        unknown_names = set()
        if total is not None and len(runs) < total:
            workflows, workflows_total, workflows_capped = _paged_items(
                client,
                f"{API}/repos/{repo}/actions/workflows",
                {"per_page": str(_CI_RUNS_PER_PAGE)},
                headers,
                "workflows",
            )
            if (workflows_total is None and workflows_capped) or (
                workflows_total is not None and len(workflows) < workflows_total
            ):
                raise RuntimeError(
                    f"GitHub CI check for {repo}@{branch} could not list every "
                    f"workflow ({len(workflows)} seen), so some workflows' latest "
                    "verdicts are unknown. Check CI on GitHub directly."
                )
            workflows_by_id = {}
            for workflow in workflows:
                workflow_id = workflow.get("id")
                if workflow_id is not None and workflow_id not in workflows_by_id:
                    workflows_by_id[workflow_id] = workflow
            # One directory listing decides which workflow files are
            # still on the branch, before any per-workflow lookup.
            dir_names = _workflow_dir_names(client, repo, branch, headers)
            dir_fetched = True
            missing = []
            for workflow_id, workflow in workflows_by_id.items():
                state = workflow.get("state")
                if state is not None and state != "active":
                    continue
                if workflow_id in latest:
                    continue
                if not _path_on_branch(workflow.get("path"), dir_names):
                    continue
                missing.append(workflow_id)
            if token is None and len(missing) > _CI_ANON_WORKFLOW_LOOKUP_BUDGET:
                raise RuntimeError(
                    f"GitHub CI check for {repo}@{branch} needs {len(missing)} "
                    "more workflow lookups, which signed-out GitHub use (about "
                    "60 requests an hour) cannot do. Sign in to the gh CLI "
                    "(gh auth login) or set GITHUB_TOKEN, then try again."
                )
            # In parallel: one by one, these outrun a trigger check's
            # timeout on a busy repository, and none depends on another.
            # A rate limit stops the queued lookups instead of spending
            # requests a server that just said stop will only refuse.
            stop = threading.Event()
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [
                    pool.submit(
                        _latest_workflow_verdict,
                        client,
                        repo,
                        workflow_id,
                        branch,
                        headers,
                        full_name,
                        stop,
                    )
                    for workflow_id in missing
                ]
                try:
                    for workflow_id, future in zip(missing, futures):
                        verdict, unknown = future.result()
                        if unknown:
                            entry = workflows_by_id.get(workflow_id) or {}
                            unknown_names.add(
                                str(
                                    entry.get("name")
                                    or entry.get("path")
                                    or f"workflow {workflow_id}"
                                )
                            )
                        elif verdict is not None:
                            _record_latest(latest, verdict)
                except Exception:
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise
        elif capped and total is None:
            raise RuntimeError(
                f"GitHub CI check for {repo}@{branch} stopped after "
                f"{_CI_MAX_PAGES * _CI_RUNS_PER_PAGE} runs without reaching the "
                "end of the run list, so some workflows' latest verdicts are "
                "unknown. Check CI on GitHub directly."
            )
        # Only a failing verdict can be stale forever, so the workflow
        # list and the branch directory listing are fetched here only
        # when something is failing and the fallback did not fetch them.
        if any(run.get("conclusion") != "success" for run in latest.values()):
            if workflows_by_id is None:
                workflows_by_id = _workflows_by_id(client, repo, headers)
            if not dir_fetched:
                dir_names = _workflow_dir_names(client, repo, branch, headers)
            _drop_removed_or_disabled(latest, workflows_by_id, dir_names)
        return sorted(
            {
                str(run.get("name") or run.get("path") or "workflow")
                for run in latest.values()
                if run.get("conclusion") != "success"
            }
            | {f"{name} (latest verdict unknown)" for name in unknown_names}
        )
