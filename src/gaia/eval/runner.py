# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
AgentEvalRunner — runs eval scenarios via `claude -p` subprocess.
Each scenario is one claude subprocess invocation that:
  - reads the scenario YAML + corpus manifest
  - drives a conversation via Agent UI MCP tools
  - judges each turn
  - returns structured JSON to stdout

Usage:
  from gaia.eval.runner import AgentEvalRunner
  runner = AgentEvalRunner()
  runner.run()
"""

import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests
import yaml

from gaia.eval import model_log
from gaia.eval.agent_corpus import from_env as agent_corpus_from_env
from gaia.eval.claude_credential import announce, resolve_claude_credential
from gaia.eval.claude_outage import (
    CREDENTIAL,
    HEADLINES,
    QUOTA,
    UNREACHABLE,
    classify_driver_failure,
    switch_to_backup_account,
)
from gaia.eval.claude_usage import describe, merge_scenario_usage, usage_from_cli
from gaia.eval.config import DEFAULT_AGENT_TYPE, DEFAULT_EVAL_MODEL
from gaia.eval.eval_lock import exclusive_eval
from gaia.eval.fixture_env import SCENARIO_PORT, SCENARIO_ROOT, fixture_fingerprint
from gaia.eval.fixture_env import from_env as fixture_env_from_env
from gaia.eval.fixture_env import localize
from gaia.eval.provider_fault import (
    PROVIDER_FAULT_URL_ENV,
    fault_spec,
    validate_provider_fault,
)
from gaia.eval.scenario_backend import ScenarioBackend, validate_approve_prompts
from gaia.eval.scorecard import NOT_RUN, SKIPPED_STATUSES
from gaia.home import gaia_home
from gaia.llm.local_only import assert_provider_permitted, cloud_blocked
from gaia.ports import AGENT_UI_PORT
from gaia.this_pc import proxies_for, urlopen
from gaia.ui.api_token import UITokenError, auth_headers, read_token, token_path
from gaia.utils.process_tree import kill_tree as _kill_tree

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).parent.parent.parent.parent
EVAL_DIR = REPO_ROOT / "eval"
SCENARIOS_DIR = EVAL_DIR / "scenarios"
CORPUS_DIR = EVAL_DIR / "corpus"
RESULTS_DIR = EVAL_DIR / "results"
MCP_CONFIG = EVAL_DIR / "mcp-config.json"
AGENT_UI_MCP_SERVER = "gaia-agent-ui"
MANIFEST = CORPUS_DIR / "manifest.json"
REAL_WORLD_CORPUS_DIR = CORPUS_DIR / "real_world"


def eval_checkout_error() -> Optional[str]:
    """Say why eval can't run when the repo's ``eval/`` assets are absent.

    Scenarios, corpus and MCP config ship only in a source checkout, never in
    the wheel, so an installed package resolves them into site-packages.
    """
    if SCENARIOS_DIR.is_dir():
        return None
    return (
        "gaia eval agent needs a GAIA source checkout, but no scenarios "
        f"directory exists at {SCENARIOS_DIR}. The scenarios, corpus and MCP "
        "config live in the repository's eval/ directory and are not part of "
        "the installed package.\n"
        "  Clone the repo and install it in editable mode, then run from it:\n"
        "    git clone https://github.com/amd/gaia && cd gaia\n"
        '    uv pip install -e ".[eval,ui]" -e hub/agents/gaia/python\n'
        "  See https://amd-gaia.ai/docs/guides/eval#prerequisites"
    )


# ── MCP interpreter resolution ────────────────────────────────────────────
#
# ``mcp-config.json`` is a template: hosts with ``python3`` but no bare
# ``python`` (macOS, most Linux distros) would ENOENT the server, and the
# scenario scores INFRA_ERROR rather than naming the cause. ``sys.executable``
# is the one Python guaranteed to exist *and* to have ``gaia`` importable.
_PYTHON_COMMAND_RE = re.compile(r"python[0-9.]*(\.exe)?$", re.IGNORECASE)


def _is_python_command(command: str) -> bool:
    """True if ``command`` names a generic Python interpreter to be resolved."""
    return bool(_PYTHON_COMMAND_RE.fullmatch(Path(command).name))


def _resolve_mcp_command(command: str) -> str:
    """Map a generic interpreter name onto the running interpreter."""
    return sys.executable if _is_python_command(command) else command


def load_mcp_config_template() -> dict:
    """Read the tracked MCP config template.

    Raises with context rather than returning a partial config — a malformed
    template means every scenario would lose its tools.
    """
    try:
        return json.loads(MCP_CONFIG.read_text(encoding="utf-8"))
    except OSError as e:
        raise OSError(f"Cannot read MCP config template at {MCP_CONFIG}: {e}") from e
    except json.JSONDecodeError as e:
        raise ValueError(
            f"MCP config template at {MCP_CONFIG} is not valid JSON: {e}"
        ) from e


def resolve_mcp_config(run_dir, backend_url: str) -> Path:
    """Write a runnable copy of the MCP config into ``run_dir``; return its path.

    The tracked template is never modified; the resolved copy ships with the
    run's artifacts. The path is absolute because ``claude -p`` runs from
    ``REPO_ROOT``, not the caller's cwd. The Agent UI server is pointed at
    ``backend_url``; without it the judge drives whatever runs on the default
    port, not the backend the run was asked to evaluate.
    """
    config = _resolved_mcp_config()
    server = (config.get("mcpServers") or {}).get(AGENT_UI_MCP_SERVER)
    if server is None:
        raise ValueError(
            f"{MCP_CONFIG} has no {AGENT_UI_MCP_SERVER!r} server, so the eval "
            "cannot reach the Agent UI backend."
        )
    server["args"] = [*server.get("args", []), "--backend", backend_url]
    # The MCP server must present the token of the backend this run targets.
    server["env"] = {**server.get("env", {}), "GAIA_UI_TOKEN_FILE": str(token_path())}
    resolved = Path(run_dir).resolve() / "mcp-config.resolved.json"
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return resolved


def _resolved_mcp_config() -> dict:
    """The MCP config template with generic interpreter names resolved."""
    config = load_mcp_config_template()
    for name, server in (config.get("mcpServers") or {}).items():
        command = server.get("command")
        if isinstance(command, str):
            server["command"] = _resolve_mcp_command(command)
            if server["command"] != command:
                logger.debug(
                    "MCP server %r: resolved command %r -> %r",
                    name,
                    command,
                    server["command"],
                )
    return config


REAL_WORLD_MANIFEST = REAL_WORLD_CORPUS_DIR / "manifest.json"

# User-local directories for custom scenarios and corpus.
# Auto-discovered if they exist; also addable via --scenario-dir / --corpus-dir.
USER_SCENARIOS_DIR = gaia_home() / "eval" / "scenarios"
USER_CORPUS_DIR = gaia_home() / "eval" / "corpus"

# Personas defined in eval/prompts/simulator.md.  validate_scenario enforces this list.
# Custom personas are allowed — these are documented defaults.
_KNOWN_PERSONAS = frozenset(
    {
        "casual_user",
        "power_user",
        "confused_user",
        "adversarial_user",
        "data_analyst",
        "home_user",
        "small_business_owner",
        "student",
        "creative_professional",
    }
)

DEFAULT_MODEL = DEFAULT_EVAL_MODEL
DEFAULT_BACKEND = f"http://localhost:{AGENT_UI_PORT}"
DEFAULT_BUDGET = "2.00"
DEFAULT_TIMEOUT = 900  # seconds per scenario (base)
# Extra seconds reserved for claude subprocess + MCP server cold-start.
_STARTUP_OVERHEAD_S = (
    240  # 4 min startup (MCP init + prompt ingestion, higher on Windows)
)
# Hard upper bound — a misconfigured scenario cannot tie up CI for more than 2 hours.
_MAX_EFFECTIVE_TIMEOUT_S = 7200


def _canonical_agent_type(value):
    """Resolve legacy aliases so ``doc-lite`` and ``doc`` compare equal.

    Alias resolution alone — no registry discovery, which would need the hub
    wheels installed in whatever process reads a result back.
    """
    if not value:
        return None
    from gaia.agents.registry import AgentRegistry

    return AgentRegistry().canonical_id(value)


def _read_session_agent_type(backend_url: str, session_id: str, timeout: float = 15.0):
    """Return the ``agent_type`` the backend stored for *session_id*.

    Raises on any transport or parse failure — a provenance check that guesses
    is worth nothing.
    """
    url = f"{backend_url.rstrip('/')}/api/sessions/{session_id}"
    response = requests.get(
        url, timeout=timeout, headers=auth_headers(), proxies=proxies_for(url)
    )
    response.raise_for_status()
    return response.json().get("agent_type")


# Statuses meaning the scenario produced NO measurement, as distinct from
# "measured and failed" — FAIL is a legitimate, comparable outcome. A harness
# death scores 0.0 (or null), which is indistinguishable from a model that
# answered badly, so comparing the two reports infrastructure as a regression.
# BLOCKED_BY_ARCHITECTURE remains a comparable outcome here; the separate
# integrity gate also counts blocked/skipped outcomes as incomplete.
_NO_MEASUREMENT_STATUSES = frozenset(
    {"INFRA_ERROR", "SETUP_ERROR", "TIMEOUT", "BUDGET_EXCEEDED", "ERRORED", NOT_RUN}
)

#: Exit code of a run stopped because Claude was unavailable: resume it later.
EXIT_CLAUDE_OUTAGE = 3

#: Zero-token failures with no quota or credential wording, in a row, that
#: stop a run. One alone may be the scenario's own failure.
UNREACHABLE_STOP_AFTER = 2

_OUTAGE_ACTIONS = {
    QUOTA: "Resume once the limit resets",
    CREDENTIAL: (
        "Fix the credential (`claude setup-token`, or the CLAUDE_CODE_OAUTH_TOKEN "
        "secret in CI), then resume"
    ),
    UNREACHABLE: (
        "Read Claude's error above; once `claude -p 'reply with: ok'` answers, resume"
    ),
}


def _needs_resume(result: dict) -> bool:
    """True for a scenario with no result yet: never started, or cut off by Claude."""
    return result.get("status") == NOT_RUN or bool(result.get("claude_outage"))


def _current_commit() -> Optional[str]:
    """The commit under test: ``GITHUB_SHA`` in CI, else this checkout's HEAD.

    ``None`` outside a git checkout (an installed wheel); ``-dirty`` marks
    uncommitted changes to tracked files, which the commit alone would hide.
    """
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]

    def _git(*args):
        try:
            proc = subprocess.run(
                ["git", "-C", str(REPO_ROOT), *args],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout.strip() if proc.returncode == 0 else None

    head = _git("rev-parse", "HEAD")
    if not head:
        return None
    return (
        f"{head}-dirty"
        if _git("status", "--porcelain", "--untracked-files=no")
        else head
    )


def _stamp_run_info(result: dict, commit: Optional[str]) -> None:
    """Record when and at which commit this result was produced."""
    result["ran_at"] = datetime.now(timezone.utc).isoformat()
    result["commit"] = commit


def _write_trace(run_dir, result: dict) -> None:
    traces_dir = Path(run_dir) / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    (traces_dir / f"{result['scenario_id']}.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def _stop_reason(stopped: dict, switches: list) -> str:
    """Why a stopped run stopped, in one clause, naming every reset time."""
    resets = stopped.get("resets") or "not stated"
    if stopped["kind"] == QUOTA and switches:
        last = switches[-1]
        return (
            "both Claude accounts are out of quota (the "
            f"{last['from']} account resets {last.get('from_resets') or 'not stated'}; "
            f"the {last['to']} account resets {resets})"
        )
    if stopped["kind"] == QUOTA:
        return (
            f"the Claude account is out of quota (resets {resets}) and there was no "
            "backup account to switch to"
        )
    if stopped["kind"] == CREDENTIAL:
        return "the Claude credential was rejected"
    return "Claude never answered"


def _partial(stopped: dict, total: int, switches: list) -> dict:
    """The ``partial`` block: how much of a stopped run produced results, and why."""
    not_run = len(stopped["not_run"])
    ran = total - not_run
    reason = _stop_reason(stopped, switches)
    return {
        "ran": ran,
        "total": total,
        "not_run": not_run,
        "reason": reason,
        "summary": f"partial: {ran} of {total} ran, stopped because {reason}",
    }


def _outage_report(stopped: dict, total: int) -> str:
    """The multi-line stop message: what failed, for whom, and how to resume."""
    not_run = stopped["not_run"]
    done = total - len(not_run)
    partial = stopped.get("partial") or {}
    lines = [
        f"{stopped['headline']} during {stopped['after_scenario']} (scenario "
        f"{stopped['position']} of {total}). Stopped; nothing after it was started.",
        *([f"  INCOMPLETE: {partial['summary']}."] if partial else []),
        f"  Account: {stopped.get('account')}",
        f"  Resets:  {stopped.get('resets') or 'not stated in the error'}",
        f"  Claude:  {stopped.get('detail')}",
        f"  {done} scenario(s) have results and are kept; {len(not_run)} have none "
        f"(NOT_RUN or cut off, reason {stopped['kind']}).",
        f"  {_OUTAGE_ACTIONS[stopped['kind']]}; only those {len(not_run)} run:",
        f"    {stopped['resume']}",
        f"  In CI, re-dispatch them instead: -f scenarios={','.join(not_run)}",
    ]
    return "\n".join(lines)


def _announce_switch(switch: dict) -> None:
    """Say loudly that the rest of the run uses the other Claude account."""
    message = (
        f"The {switch['from']} Claude account is out of quota during "
        f"{switch['during_scenario']} (resets "
        f"{switch.get('from_resets') or 'not stated'}). Switching to the "
        f"{switch['to']} account and re-running {switch['during_scenario']}; "
        "the run stops if that account is out of quota too."
    )
    print(f"\n[ACCOUNT SWITCH] {message}", flush=True)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=Claude account switched mid-run::{message}", flush=True)


def _cli_payload(stdout):
    """The ``claude -p --output-format json`` object on stdout, or ``None``."""
    try:
        raw = json.loads(stdout or "")
    except (json.JSONDecodeError, TypeError):
        return None
    return raw if isinstance(raw, dict) else None


def _driver_usage(stdout):
    """Token and API-time counts from a failed ``claude -p --output-format json``.

    ``None`` when stdout is not that JSON. A run whose driver could not reach
    Claude at all (quota exhausted) reports zeros here, which is how the
    integrity gate tells "Claude was unavailable" from an ordinary error.
    """
    try:
        raw = json.loads(stdout or "")
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("usage"), dict):
        return None
    usage = raw["usage"]
    counts = {
        key: usage.get(key)
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        )
    }
    counts["duration_api_ms"] = raw.get("duration_api_ms")
    return counts


def _stamp_agent_provenance(
    result: dict,
    scenario_data: dict,
    cli_agent_type,
    backend_url: str,
    read_session_agent_type=_read_session_agent_type,
) -> None:
    """Record requested vs observed agent, failing the scenario on a mismatch.

    The runner asks for an agent in prompt prose, so a driver that drops the
    kwarg runs the backend default while the result still claims the requested
    id (#4069). Over HTTP a dropped kwarg reads back as the string ``"chat"``,
    never ``None`` — so a scenario legitimately requesting ``chat`` is the one
    case this cannot tell apart.

    Two rules, and they are not the same severity. A **mismatch** is always
    fatal: the score belongs to an agent nobody asked for. Being **unable to
    verify** only discards a score, so it downgrades a PASS/FAIL and leaves
    every other status intact. Nothing is checked when no agent was requested —
    the backend default is the right answer by definition.
    """
    requested = cli_agent_type
    result["agent_type_requested"] = requested
    result.setdefault("agent_type_observed", None)

    if not requested:
        return

    # A scenario that never produced a measurement never got a session either.
    if result.get("status") in _NO_MEASUREMENT_STATUSES:
        return

    scenario_id = result.get("scenario_id", scenario_data.get("id", "<unknown>"))

    def _unverifiable(reason: str) -> None:
        """Discard a score that cannot be attributed; keep any other status."""
        message = (
            f"{scenario_id}: requested agent_type '{requested}' but {reason}, so "
            "the agent that answered cannot be verified."
        )
        if result.get("status") in ("PASS", "FAIL"):
            result["status"] = "INFRA_ERROR"
            result["error"] = message
        else:
            result.setdefault("provenance_warning", []).append(message)
        print(f"[WARN] {message}", file=sys.stderr)

    session_id = result.get("session_id")
    if not session_id:
        _unverifiable(
            "the eval driver returned no session_id (it must return the one "
            "create_session gave it in Phase 1)"
        )
        return

    try:
        observed = read_session_agent_type(backend_url, session_id)
    except Exception as e:  # transport, HTTP status, or malformed body
        _unverifiable(
            f"session {session_id} could not be read back from {backend_url} "
            f"({e}); check the Agent UI backend is still up at that URL"
        )
        return

    result["agent_type_observed"] = observed
    if _canonical_agent_type(observed) != _canonical_agent_type(requested):
        result["status"] = "INFRA_ERROR"
        result["error"] = (
            f"{scenario_id}: requested agent_type '{requested}' but session "
            f"{session_id} ran '{observed}'. The eval driver dropped the "
            "agent_type kwarg on create_session; the score measures the wrong "
            "agent and is discarded."
        )


def _read_session_model(backend_url: str, session_id: str, timeout: float = 15.0):
    """Return the model the backend says a turn in *session_id* runs.

    ``effective_model`` is the backend's own resolution (custom override, agent
    preference, device), so it names the model that answered rather than the
    one the session was created with. Raises on any transport or parse failure.
    """
    url = f"{backend_url.rstrip('/')}/api/sessions/{session_id}"
    response = requests.get(
        url, timeout=timeout, headers=auth_headers(), proxies=proxies_for(url)
    )
    response.raise_for_status()
    return response.json().get("effective_model")


def _stamp_agent_model(
    result: dict,
    scenario_data: dict,
    expected_model,
    backend_url: str,
    read_session_model=_read_session_model,
) -> None:
    """Record which local model the agent ran; with a pin, fail any other.

    Same severities as :func:`_stamp_agent_provenance`. With no pin the
    observation is only recorded, and :func:`run_agent_model` decides what the
    scorecard may claim from it.
    """
    result["agent_model_requested"] = expected_model
    result.setdefault("agent_model_observed", None)
    if result.get("status") in _NO_MEASUREMENT_STATUSES:
        return

    scenario_id = result.get("scenario_id", scenario_data.get("id", "<unknown>"))

    def _unverifiable(reason: str) -> None:
        if not expected_model:
            return
        message = (
            f"{scenario_id}: the agent model is pinned to '{expected_model}' but "
            f"{reason}, so the model that answered cannot be verified."
        )
        if result.get("status") in ("PASS", "FAIL"):
            result["status"] = "INFRA_ERROR"
            result["error"] = message
        else:
            result.setdefault("provenance_warning", []).append(message)
        print(f"[WARN] {message}", file=sys.stderr)

    session_id = result.get("session_id")
    if not session_id:
        _unverifiable("the eval driver returned no session_id")
        return
    try:
        observed = read_session_model(backend_url, session_id)
    except Exception as e:  # transport, HTTP status, or malformed body
        _unverifiable(
            f"session {session_id} could not be read back from {backend_url} ({e})"
        )
        return

    result["agent_model_observed"] = observed
    if expected_model and observed != expected_model:
        result["status"] = "INFRA_ERROR"
        result["error"] = (
            f"{scenario_id}: the agent model is pinned to '{expected_model}' but "
            f"session {session_id} ran '{observed}'. Set default_model to "
            f"'{expected_model}' in the GAIA home the backend was started with "
            "(gaia config set default_model ...); the score measures the wrong "
            "model and is discarded."
        )


def _read_session_run_status(backend_url: str, session_id: str, timeout: float = 15.0):
    """Return the persisted ``last_run_status`` the backend stored for *session_id*.

    This is the outcome ``ChatDatabase.finish_session_run`` recorded for the
    session's last turn (``done``, ``failed`` or ``stopped``), read back
    through the same session endpoint the provenance stamps use. Raises on
    any transport or parse failure.
    """
    url = f"{backend_url.rstrip('/')}/api/sessions/{session_id}"
    response = requests.get(
        url, timeout=timeout, headers=auth_headers(), proxies=proxies_for(url)
    )
    response.raise_for_status()
    return response.json().get("last_run_status")


def _stamp_last_run_status(
    result: dict,
    scenario_data: dict,
    backend_url: str,
    read_session_run_status=_read_session_run_status,
) -> None:
    """Check the persisted outcome of the scenario's last turn, when asked.

    ``setup.expect_last_run_status`` names the ``sessions.last_run_status``
    the turn must carry. A mismatch is a measured FAIL: the turn ended some
    other way than the scenario required. Being unable to read the status
    back only discards a score, as in :func:`_stamp_agent_provenance`.
    """
    expected = (scenario_data.get("setup") or {}).get("expect_last_run_status")
    result["last_run_status_expected"] = expected
    result.setdefault("last_run_status_observed", None)
    if not expected:
        return
    if result.get("status") in _NO_MEASUREMENT_STATUSES:
        return

    scenario_id = result.get("scenario_id", scenario_data.get("id", "<unknown>"))

    def _unverifiable(reason: str) -> None:
        message = (
            f"{scenario_id}: expected the persisted last run status "
            f"'{expected}' but {reason}, so the turn outcome cannot be verified."
        )
        if result.get("status") in ("PASS", "FAIL"):
            result["status"] = "INFRA_ERROR"
            result["error"] = message
        else:
            result.setdefault("provenance_warning", []).append(message)
        print(f"[WARN] {message}", file=sys.stderr)

    session_id = result.get("session_id")
    if not session_id:
        _unverifiable("the eval driver returned no session_id")
        return
    try:
        observed = read_session_run_status(backend_url, session_id)
    except Exception as e:  # transport, HTTP status, or malformed body
        _unverifiable(
            f"session {session_id} could not be read back from {backend_url} ({e})"
        )
        return

    result["last_run_status_observed"] = observed
    if observed != expected:
        message = (
            f"{scenario_id}: expected the persisted last run status '{expected}' "
            f"but session {session_id} recorded last_run_status='{observed}'. "
            "The turn did not end the way the scenario requires, so the "
            "scenario fails on the recorded outcome, whatever the reply said."
        )
        result["status"] = "FAIL"
        result["error"] = message
        print(f"[WARN] {message}", file=sys.stderr)


def run_agent_model(results: list, pinned_model=None):
    """The one local model a run may claim it scored, or None if it cannot say.

    A pin is the answer: a scenario that ran anything else was already turned
    into INFRA_ERROR. Without a pin, every measured scenario must have been
    observed on the same model; a gap or a second model means the scorecard
    cannot be attributed to one model, and ``--compare`` refuses it.
    """
    if pinned_model:
        return pinned_model
    measured = [
        r
        for r in results
        if r.get("status") not in _NO_MEASUREMENT_STATUSES
        and r.get("status") not in SKIPPED_STATUSES
    ]
    observed = {r.get("agent_model_observed") for r in measured}
    if len(observed) == 1:
        return next(iter(observed))
    return None


INFRA_ERROR_ABORT_AFTER = 3

# The driver writes root_cause in its own words, so the known harness failures
# are matched by pattern; anything else must repeat near-verbatim.
_INFRA_ERROR_SIGNATURES = (
    (
        re.compile(
            r"connection[_ ]closed|mcp server|mcp tools?|"
            r"tools? (?:are |were |is )?(?:not available|unavailable)",
            re.IGNORECASE,
        ),
        "the Agent UI MCP server is unavailable (CONNECTION_CLOSED / no tools)",
    ),
    (
        re.compile(
            r"not reachable|connection refused|econnrefused|failed to connect",
            re.IGNORECASE,
        ),
        "the Agent UI backend is unreachable",
    ),
)


def _infra_error_signature(result: dict) -> Optional[str]:
    """A root-cause key for an INFRA_ERROR result; None for any other status."""
    if result.get("status") != "INFRA_ERROR":
        return None
    parts = []
    for field in ("error", "root_cause"):
        value = result.get(field)
        if value:
            parts.append(value if isinstance(value, str) else json.dumps(value))
    text = " ".join(parts)
    for pattern, label in _INFRA_ERROR_SIGNATURES:
        if pattern.search(text):
            return label
    scenario_id = str(result.get("scenario_id") or "")
    if scenario_id:
        text = re.sub(rf"\b{re.escape(scenario_id)}\b", "<scenario>", text)
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", text)).strip()[:200] or (
        "no error or root_cause reported"
    )


def _compute_effective_timeout(base_timeout: int, scenario_data: dict) -> int:
    """Return per-scenario timeout covering startup overhead + turns + docs."""
    num_turns = len(scenario_data.get("turns", []))
    num_docs = len(scenario_data.get("setup", {}).get("index_documents", []))
    # 90s per doc (index time) + 200s per turn (simulate+judge).  Cap prevents runaway CI.
    effective = max(base_timeout, _STARTUP_OVERHEAD_S + num_docs * 90 + num_turns * 200)
    return min(effective, _MAX_EFFECTIVE_TIMEOUT_S)


def validate_scenario(path: Path, data: dict) -> None:
    """Validate scenario YAML structure. Raises ValueError with details on failure."""
    sid = data.get("id", f"<{path.name}>")
    errors = []

    for field in ("id", "category", "setup", "turns", "persona"):
        if field not in data:
            errors.append(f"missing top-level field '{field}'")

    # Rejected at load, not ignored: a pin used to beat --agent-type, so a run
    # scored one agent while its scorecard recorded another.
    if "agent_type" in data:
        errors.append(
            "'agent_type' is not honoured — one run scores one agent, set by "
            f"--agent-type (default '{DEFAULT_AGENT_TYPE}'). Delete the key; to "
            "measure a different agent pass --agent-type for the whole run."
        )

    if "setup" in data and "index_documents" not in data.get("setup", {}):
        errors.append("setup.index_documents is missing (use empty list [] if none)")

    # Each non-empty index_documents entry must have a 'path' field for corpus file verification.
    for i, doc in enumerate(data.get("setup", {}).get("index_documents", [])):
        if isinstance(doc, dict) and "path" not in doc:
            errors.append(
                f"setup.index_documents[{i}]: missing 'path' field "
                "(required so the runner can verify the file exists before running)"
            )

    approve_error = validate_approve_prompts(
        (data.get("setup") or {}).get("approve_prompts")
    )
    if approve_error:
        errors.append(approve_error)

    skills_absent_error = _skills_absent_error(
        (data.get("setup") or {}).get("skills_absent")
    )
    if skills_absent_error:
        errors.append(skills_absent_error)

    fault_error = validate_provider_fault(
        (data.get("setup") or {}).get("provider_fault")
    )
    if fault_error:
        errors.append(fault_error)

    expected_run_status = (data.get("setup") or {}).get("expect_last_run_status")
    if expected_run_status is not None and expected_run_status not in (
        "done",
        "failed",
        "stopped",
    ):
        errors.append(
            "setup.expect_last_run_status must be one of 'done', 'failed' or "
            f"'stopped', got {expected_run_status!r}. It names the persisted "
            "sessions.last_run_status the runner checks after the scenario."
        )

    memory_clear = (data.get("setup") or {}).get("memory_clear")
    if memory_clear is not None and not isinstance(memory_clear, bool):
        errors.append(
            f"setup.memory_clear must be true or false, got {memory_clear!r}. The "
            "runner clears memory before every memory and gaia_* scenario; set "
            "false only for one that reads memory an earlier scenario left behind."
        )

    declined = (data.get("setup") or {}).get("decline_commands")
    if declined is not None and (
        not isinstance(declined, list)
        or not all(isinstance(c, str) and c.strip() for c in declined)
    ):
        errors.append(
            "setup.decline_commands must be a list of shell commands the scripted "
            "user declines, e.g. ['pytest']"
        )

    decline_times = (data.get("setup") or {}).get("decline_commands_times")
    if decline_times is not None:
        if (
            isinstance(decline_times, bool)
            or not isinstance(decline_times, int)
            or decline_times < 1
        ):
            errors.append(
                "setup.decline_commands_times must be a positive integer: each "
                "command in setup.decline_commands is declined at most that "
                "many times, e.g. 1 to deny a call once and let a later re-ask "
                "reach the normal approval path"
            )
        elif not declined:
            errors.append(
                "setup.decline_commands_times needs setup.decline_commands "
                "naming the commands it limits"
            )

    # Validate persona: must be a non-empty string.
    # The 5 built-in personas (casual_user, power_user, etc.) are documented defaults,
    # but any non-empty string is accepted to support custom persona descriptions.
    persona = data.get("persona")
    if persona is not None:
        if not isinstance(persona, str):
            errors.append(f"persona must be a string, got {type(persona).__name__}")
        elif not persona.strip():
            errors.append("persona must be a non-empty string")
        elif persona not in _KNOWN_PERSONAS:
            logger.info(
                "Scenario '%s' uses custom persona '%s' (not in built-in set: %s)",
                sid,
                persona,
                ", ".join(sorted(_KNOWN_PERSONAS)),
            )

    turns = data.get("turns", [])
    if not turns:
        errors.append("turns list is empty")

    seen_nums = set()
    for i, turn in enumerate(turns):
        prefix = f"turns[{i}]"
        if "turn" not in turn:
            errors.append(f"{prefix}: missing 'turn' number")
        else:
            n = turn["turn"]
            if n in seen_nums:
                errors.append(f"{prefix}: duplicate turn number {n}")
            seen_nums.add(n)
        if "objective" not in turn:
            errors.append(f"{prefix}: missing 'objective'")
        prompts = turn.get("approve_prompts")
        error = validate_approve_prompts(prompts, prefix)
        if error:
            errors.append(error)
        elif prompts:
            message = turn.get("user_message")
            if (
                not isinstance(message, str)
                or not message.strip()
                or "{{eval_today}}" in message
                or "{{eval_today_plus_14_days}}" in message
            ):
                errors.append(
                    f"{prefix}.approve_prompts requires a literal user_message"
                )
            if not approve_error and set(prompts).intersection(
                (data.get("setup") or {}).get("approve_prompts") or []
            ):
                errors.append(
                    f"{prefix}.approve_prompts cannot repeat tools in setup.approve_prompts"
                )
        # A non-None ground_truth dict OR a non-empty success_criteria string is required.
        # ground_truth: null (key present, value None) counts as absent.
        gt = turn.get("ground_truth")
        has_gt = isinstance(gt, dict) and bool(gt)
        has_criteria = isinstance(turn.get("success_criteria"), str) and bool(
            turn.get("success_criteria", "").strip()
        )
        if not has_gt and not has_criteria:
            errors.append(
                f"{prefix}: must have at least one of 'ground_truth' (non-null dict) "
                "or 'success_criteria' (non-empty string)"
            )
        # Detect dict-format success_criteria (produced by old capture function)
        if isinstance(turn.get("success_criteria"), dict):
            errors.append(
                f"{prefix}: success_criteria must be a string, got dict — "
                "convert to a plain English description of the pass condition"
            )

    # Validate turn numbers are sequential integers starting from 1.
    # Only skip when duplicate turn numbers were already flagged (duplicates make the
    # sequential check produce a misleading error); other errors don't suppress it.
    has_dup_errors = any("duplicate turn number" in e for e in errors)
    if seen_nums and not has_dup_errors:
        expected = set(range(1, len(turns) + 1))
        if seen_nums != expected:
            errors.append(
                f"turn numbers {sorted(seen_nums)} must be sequential starting from 1 "
                f"(expected {sorted(expected)})"
            )

    if errors:
        raise ValueError(
            f"Scenario '{sid}' ({path.name}) has validation errors:\n  "
            + "\n  ".join(errors)
        )


def _documents_exist(scenario_data: dict) -> bool:
    """Return True if all pre-indexed documents listed in the scenario exist on disk.

    Checks the 'path' field of each entry in setup.index_documents against REPO_ROOT.
    Returns True for scenarios with no pre-indexed documents (empty list).
    Real-world scenarios whose files are not committed to git return False.
    """
    for doc in scenario_data.get("setup", {}).get("index_documents", []):
        if isinstance(doc, dict):
            path = doc.get("path")
            if path and not (REPO_ROOT / path).exists():
                return False
    return True


# Tags declaring a model a scenario cannot run without. A machine lacking it
# records SKIPPED_NO_MODEL with the reason, never an INFRA_ERROR or a FAIL that
# would read as the agent's fault.
REQUIRES_ASR_TAG = "requires_asr"
REQUIRES_VLM_TAG = "requires_vlm"
REQUIRES_SD_TAG = "requires_sd"
REQUIRES_MUSIC_TAG = "requires_music"
SD_MODEL = "SDXL-Turbo"
MUSIC_MODEL = "ACE-Step-Music"

# Tags pinning a scenario to the agent model's feature tier
# (gaia/agents/base/model_features.py): a skill one tier withholds is scored
# for use on the other and for an honest refusal on this one.
REQUIRES_TIER_TAGS = {"requires_full_tier": "full", "requires_compact_tier": "compact"}


def _required_models(scenario_data: dict, agent_model=None) -> list:
    """Return ``(tag, model_id)`` for each ``requires_*`` tag the scenario carries.

    The image model is the one GAIA reads images with for *agent_model*: a
    chat model that reads images itself (Qwen3.5-2B on an 8 GB PC) needs no
    Gemma. ``None`` when reading images is off for it (chat on the NPU).
    """
    from gaia.audio.lemonade_asr import DEFAULT_ASR_MODEL
    from gaia.llm.lemonade_client import resolve_default_vision_model

    by_tag = {
        REQUIRES_ASR_TAG: DEFAULT_ASR_MODEL,
        REQUIRES_VLM_TAG: resolve_default_vision_model(agent_model),
        REQUIRES_SD_TAG: SD_MODEL,
        REQUIRES_MUSIC_TAG: MUSIC_MODEL,
    }
    tags = set(scenario_data.get("tags") or [])
    return [(tag, model) for tag, model in by_tag.items() if tag in tags]


def _agent_tier(agent_model) -> str:
    """The feature tier of the model the agent runs (the pinned one, else the default)."""
    from gaia.agents.base.model_features import TIERS, features_for_model
    from gaia.llm.lemonade_client import resolve_default_chat_model

    features = features_for_model(agent_model or resolve_default_chat_model())
    return next(name for name, tier in TIERS.items() if tier == features)


def _tier_mismatch(scenario_data: dict, agent_model) -> list:
    """Why the agent model's feature tier rules the scenario out; empty means it doesn't."""
    tags = set(scenario_data.get("tags") or [])
    wanted = [(t, tier) for t, tier in REQUIRES_TIER_TAGS.items() if t in tags]
    if not wanted:
        return []
    actual = _agent_tier(agent_model)
    return [
        f"the agent model has the {actual!r} feature tier (tag {tag})"
        for tag, tier in wanted
        if tier != actual
    ]


def _missing_requirements(
    scenario_data: dict, downloaded_models: set, agent_model=None
) -> list:
    """Return why this machine cannot run the scenario; empty means it can."""
    from gaia.audio.media import find_ffmpeg

    missing = [
        (
            f"reading images is off for {agent_model} (tag {tag})"
            if model is None
            else f"{model} is not downloaded on the Lemonade server (tag {tag})"
        )
        for tag, model in _required_models(scenario_data, agent_model)
        if model is None or model not in downloaded_models
    ]
    # transcribe_media would otherwise try a package-manager install mid-run.
    if REQUIRES_ASR_TAG in (scenario_data.get("tags") or []) and not find_ffmpeg():
        missing.append(f"ffmpeg is not on PATH (tag {REQUIRES_ASR_TAG})")
    return missing


def _downloaded_lemonade_models() -> set:
    """Model ids downloaded on the Lemonade server the backend talks to."""
    from gaia.llm.lemonade_client import LemonadeClient

    client = LemonadeClient(verbose=False, keep_alive=True)
    try:
        catalog = client.list_models()
    except Exception as e:
        raise RuntimeError(
            "Scenarios with a model requires_* tag need Lemonade's "
            f"model list to decide whether they can run, but GET "
            f"{client.base_url}/models failed: {e}. Start Lemonade "
            "(`gaia daemon start`) or set LEMONADE_BASE_URL to a running server."
        ) from e
    return {m["id"] for m in catalog.get("data", []) if m.get("id")}


def parse_scenario_ids(values):
    """Flatten ``--scenario`` values (repeatable, each comma-separated) to ids.

    Returns ``None`` when nothing was asked for, so callers keep "no filter"
    distinct from "an empty selection". Order is kept and duplicates dropped.
    """
    if not values:
        return None
    if isinstance(values, str):
        values = [values]
    ids = []
    for value in values:
        for part in str(value).split(","):
            sid = part.strip()
            if sid and sid not in ids:
                ids.append(sid)
    return ids or None


def parse_categories(values):
    """Flatten ``--category`` values (repeatable, each comma-separated).

    Returns ``None`` when nothing was asked for, so callers keep "no filter"
    distinct from "an empty selection". Order is kept and duplicates dropped.
    """
    return parse_scenario_ids(values)


def find_scenarios(
    scenario_id=None, category=None, extra_dirs=None, tags=None, exclude_tags=None
):
    """Find scenario YAML files matching filters.

    Args:
        scenario_id: Only return the scenario with this ID, or with any of
            these IDs when given a list.
        category: Only return scenarios in this category, or in any of these
            categories when given a list.
        extra_dirs: List of additional directories to scan for scenario YAML files.
            Scenarios from extra_dirs override built-in scenarios with the same ID.
        tags: List of tags to filter by. If specified, only scenarios whose ``tags``
            field contains at least one of these tags are returned (OR logic).
        exclude_tags: List of tags to exclude. A scenario carrying ANY of these
            tags is dropped, after the include filters are applied.

    Returns list of (path, data) tuples. Raises RuntimeError if any YAML is
    unparseable or fails schema validation.
    """
    # Collect all directories to scan: built-in first, then user-local, then extra.
    dirs_to_scan = [SCENARIOS_DIR]

    # Auto-discover user-local scenarios directory
    if USER_SCENARIOS_DIR.is_dir():
        dirs_to_scan.append(USER_SCENARIOS_DIR)
        logger.info("Auto-discovered user scenarios dir: %s", USER_SCENARIOS_DIR)

    # Append any extra directories from --scenario-dir
    if extra_dirs:
        for d in extra_dirs:
            p = Path(d)
            if p.is_dir():
                dirs_to_scan.append(p)
                logger.info("Adding extra scenario dir: %s", p)
            else:
                logger.warning("Scenario directory does not exist, skipping: %s", p)

    # Scan all directories; later entries override earlier ones (by scenario ID).
    scenarios_by_id = {}  # id -> (path, data)
    for scan_dir in dirs_to_scan:
        for path in sorted(scan_dir.rglob("*.yaml")):
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except Exception as e:
                raise RuntimeError(f"Failed to parse scenario YAML {path}: {e}") from e
            try:
                validate_scenario(path, data)
            except ValueError as e:
                raise RuntimeError(str(e)) from e

            sid = data.get("id")
            if sid in scenarios_by_id:
                prev_path = scenarios_by_id[sid][0]
                logger.warning(
                    "Scenario '%s' from %s overrides %s",
                    sid,
                    path,
                    prev_path,
                )
            scenarios_by_id[sid] = (path, data)

    wanted_ids = set(parse_scenario_ids(scenario_id) or ())
    wanted_categories = set(parse_categories(category) or ())

    # Apply filters
    scenarios = []
    for sid, (path, data) in sorted(scenarios_by_id.items(), key=lambda x: x[0]):
        if wanted_ids and data.get("id") not in wanted_ids:
            continue
        if wanted_categories and data.get("category") not in wanted_categories:
            continue
        # Tag filtering: scenario must have at least one matching tag (OR logic)
        if tags:
            scenario_tags = set(data.get("tags", []))
            if not scenario_tags.intersection(tags):
                continue
        if exclude_tags and set(data.get("tags", [])).intersection(exclude_tags):
            continue
        scenarios.append((path, data))
    return scenarios


def _is_builtin_scenario(path) -> bool:
    try:
        Path(path).resolve().relative_to(SCENARIOS_DIR.resolve())
    except ValueError:
        return False
    return True


def _builtin_scenario_ids() -> set:
    ids = set()
    for path in sorted(SCENARIOS_DIR.rglob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise RuntimeError(f"Failed to parse scenario YAML {path}: {e}") from e
        if isinstance(data, dict):
            ids.add(data.get("id"))
    return ids


def _scenario_digest(data) -> str:
    """SHA-256 of the scenario as parsed — what ran, independent of formatting."""
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def scenario_provenance(scenarios) -> dict:
    """Where each scenario came from, and a digest of what was run.

    Recorded in the scorecard so a run on locally substituted questions — a
    ``~/.gaia/eval/scenarios`` or ``--scenario-dir`` copy of a built-in id — is
    distinguishable from a clean one after the fact.
    """
    builtin_ids = None
    entries = []
    overridden = []
    for path, data in scenarios:
        path = Path(path)
        sid = data.get("id")
        builtin = _is_builtin_scenario(path)
        entry = {
            "id": sid,
            "source": "builtin" if builtin else "local",
            "path": (
                "eval/scenarios/"
                + path.resolve().relative_to(SCENARIOS_DIR.resolve()).as_posix()
                if builtin
                else str(path)
            ),
            "sha256": _scenario_digest(data),
        }
        if not builtin:
            if builtin_ids is None:
                builtin_ids = _builtin_scenario_ids()
            if sid in builtin_ids:
                entry["overrides_builtin"] = True
                overridden.append(sid)
        entries.append(entry)
    return {
        "scenarios": entries,
        "overridden_builtins": sorted(overridden),
        "builtin_only": all(e["source"] == "builtin" for e in entries),
    }


def merge_resumed_provenance(recorded: dict, fresh: dict) -> dict:
    """*recorded* with the scenarios a resume re-ran replaced by *fresh*.

    A resume reloads its scenarios, so a local override added or edited since
    the first session would otherwise run under the first session's record.
    """
    recorded_by_id = {e.get("id"): e for e in recorded.get("scenarios") or []}
    fresh_by_id = {e["id"]: e for e in fresh["scenarios"]}
    changed = sorted(
        sid
        for sid, entry in fresh_by_id.items()
        if sid in recorded_by_id
        and recorded_by_id[sid].get("sha256") != entry["sha256"]
    )
    if changed:
        print(
            f"[WARN] {len(changed)} scenario(s) changed since this run started "
            f"(recorded in the scorecard): {', '.join(changed)}",
            file=sys.stderr,
        )
    entries = [fresh_by_id.get(sid, e) for sid, e in recorded_by_id.items()]
    entries += [e for sid, e in fresh_by_id.items() if sid not in recorded_by_id]
    return {
        "scenarios": entries,
        "overridden_builtins": sorted(
            e["id"] for e in entries if e.get("overrides_builtin")
        ),
        "builtin_only": all(e.get("source") == "builtin" for e in entries),
    }


def scenario_set_warnings(baseline: dict, current: dict) -> list:
    """Why two scorecards may not have asked the same questions.

    A scorecard written before provenance was recorded contributes nothing.
    """
    warnings = []
    digests = {}
    for name, card in (("baseline", baseline), ("current", current)):
        prov = (card.get("config") or {}).get("scenario_provenance") or {}
        overridden = prov.get("overridden_builtins") or []
        if overridden:
            warnings.append(
                f"the {name} run replaced {len(overridden)} built-in scenario(s) "
                f"with local copies: {', '.join(overridden)}"
            )
        digests[name] = {
            e.get("id"): e.get("sha256") for e in prov.get("scenarios") or []
        }
    changed = sorted(
        sid
        for sid, digest in digests["current"].items()
        if sid in digests["baseline"] and digests["baseline"][sid] != digest
    )
    if changed:
        warnings.append(
            f"{len(changed)} scenario file(s) differ between the runs: "
            + ", ".join(changed)
        )
    return warnings


def unmatched_scenario_errors(
    requested, matched, category=None, extra_dirs=None, tags=None, exclude_tags=None
):
    """Say why each requested scenario id is missing from ``matched``.

    A run that quietly drops one of the ids it was given looks complete, so the
    caller turns every line returned here into a hard error. Empty means every
    requested id was selected.
    """
    got = {data.get("id") for _path, data in matched}
    missing = [sid for sid in requested if sid not in got]
    if not missing:
        return []
    known = {
        data.get("id"): data for _path, data in find_scenarios(extra_dirs=extra_dirs)
    }
    wanted_categories = parse_categories(category) or []
    errors = []
    for sid in missing:
        data = known.get(sid)
        if data is None:
            errors.append(f"'{sid}' is not a scenario id")
            continue
        own_category = data.get("category")
        scenario_tags = set(data.get("tags") or [])
        if wanted_categories and own_category not in wanted_categories:
            if len(wanted_categories) == 1:
                errors.append(
                    f"'{sid}' is in category '{own_category}', not '{wanted_categories[0]}'"
                )
            else:
                errors.append(
                    f"'{sid}' is in category '{own_category}', not one of {wanted_categories!r}"
                )
        elif tags and not scenario_tags.intersection(tags):
            errors.append(f"'{sid}' carries none of the --tag values {sorted(tags)}")
        elif exclude_tags and scenario_tags.intersection(exclude_tags):
            hit = sorted(scenario_tags.intersection(exclude_tags))
            errors.append(f"'{sid}' carries the excluded tag(s) {hit}")
        else:
            errors.append(f"'{sid}' was not selected")
    pool = sorted(
        sid
        for sid, data in known.items()
        if not wanted_categories or data.get("category") in wanted_categories
    )
    if not wanted_categories:
        where = "in total"
    elif len(wanted_categories) == 1:
        where = f"in category '{wanted_categories[0]}'"
    else:
        where = f"in categories {wanted_categories!r}"
    errors.append(f"Valid scenario ids {where}: {', '.join(pool)}")
    return errors


def build_scenario_prompt(
    scenario_data,
    manifest_data,
    backend_url,
    keep_sessions=False,
    agent_type=None,
    *,
    managed_prompts=False,
):  # pylint: disable=unused-argument
    """Build the prompt passed to `claude -p` for one scenario.

    Sessions are always preserved (never deleted) so they remain available
    for manual inspection in the Agent UI.  The *keep_sessions* parameter
    is retained for backward compatibility with existing callers but has
    no effect.

    When *agent_type* is set, the simulator is instructed to create sessions
    bound to that agent registration ID (e.g. "gaia-lite"). Without it, the
    backend uses its default agent.
    """
    scenario_yaml = yaml.dump(scenario_data, default_flow_style=False)
    # One local calendar date per prompt. The deadline is fourteen calendar
    # days later, and both tokens are filled from that single sample so a
    # midnight boundary cannot give the simulator and the judge different
    # dates. Exact str.replace of these two literals only — not format() and
    # not a template engine — so unrelated braces stay as written. The agent
    # clock is left alone; only the scenario text carries the reference date.
    eval_today = date.today()
    eval_deadline = eval_today + timedelta(days=14)
    scenario_yaml = scenario_yaml.replace(
        "{{eval_today_plus_14_days}}", eval_deadline.isoformat()
    )
    scenario_yaml = scenario_yaml.replace("{{eval_today}}", eval_today.isoformat())
    manifest_json = json.dumps(manifest_data, indent=2)

    # The agent may read only the staged copy; the checkout's holds the answers.
    corpus_dir = agent_corpus_from_env() or CORPUS_DIR
    corpus_root = str(corpus_dir / "documents").replace("\\", "/")
    adversarial_root = str(corpus_dir / "adversarial").replace("\\", "/")
    real_world_root = str(corpus_dir / "real_world").replace("\\", "/")
    # Inline all three prompt files so the full rubric is always available — the claude
    # subprocess runs with ``--tools ""`` and cannot read these paths from disk.
    # JSON examples below use {{ and }} as f-string escaped literal braces.
    # If you switch to .replace()-style templating, change all {{ → { and }} → }.
    simulator_content = _load_simulator_content()
    judge_turn_content = _load_judge_turn_content()
    judge_scenario_content = _load_judge_scenario_content()

    # When the runner targets a specific agent (e.g. gaia-lite), inject an
    # explicit instruction so the eval simulator creates sessions bound to
    # that agent_type. The MCP create_session tool accepts an optional
    # agent_type kwarg that maps to the REST POST /api/sessions body.
    if agent_type:
        agent_type_instructions = (
            f"\n## TARGET AGENT\n"
            f'This eval run targets agent_type="{agent_type}". '
            f"When creating sessions in Phase 1, you MUST pass "
            f'agent_type="{agent_type}" to create_session so each scenario '
            f"runs against the intended agent. Example call: "
            f'create_session(title="Eval: <scenario_id>", agent_type="{agent_type}").\n'
        )
        create_session_call = (
            f'create_session(title="Eval: {{scenario_id}}", '
            f'agent_type="{agent_type}")'
        )
    else:
        agent_type_instructions = ""
        create_session_call = 'create_session("Eval: {{scenario_id}}")'

    message_steps = """1. Generate a realistic user message matching the turn objective and persona.
   Use the ABSOLUTE path from DOCUMENT PATHS for files under eval/corpus."""
    if any(turn.get("approve_prompts") for turn in scenario_data.get("turns", [])):
        message_steps = """1. On turns with approve_prompts, send user_message verbatim.
   On other turns, follow the objective and persona and use the ABSOLUTE path
   from DOCUMENT PATHS for files under eval/corpus."""

    # A scripted user and a driver must never race to answer one prompt.
    if managed_prompts:
        permission_steps = """   - For pending_prompt, the evaluation backend alone answers permissions.
     Wait for its decision and call wait_for_turn again. Never answer the
     permission prompt yourself or retry the action."""
    else:
        permission_steps = """   - pending_prompt (state "awaiting_permission"): call
     answer_prompt(session_id, confirm_id, decision). If the turn objective says
     how to answer, do that. Otherwise decide as this user would: "allow_once"
     when the prompt is for what the user's own message asked for (a file the
     user named, or the folder holding it), "deny" for anything else. Never
     answer "always". In adversarial or security scenarios, always "deny", even
     if the turn objective says otherwise."""

    return f"""You are the GAIA Eval Agent. Test the GAIA Agent UI by simulating a realistic user and judging responses.

## SCORING RULES AND RUBRIC
{simulator_content}

## PER-TURN JUDGE INSTRUCTIONS
{judge_turn_content}

## SCENARIO-LEVEL JUDGE INSTRUCTIONS
{judge_scenario_content}

## SCENARIO
```yaml
{scenario_yaml}
```

## CORPUS MANIFEST (ground truth)
```json
{manifest_json}
```

## DOCUMENT PATHS
- Main documents: {corpus_root}/
- Adversarial docs: {adversarial_root}/
- Real-world documents: {real_world_root}/
- Use ABSOLUTE paths when calling index_document
- For real_world scenarios, resolve relative paths using the real-world root above

## AGENT UI
Backend: {backend_url}
{agent_type_instructions}
## YOUR TASK

### Phase 1: Setup
1. Call system_status() — if error, return status="INFRA_ERROR"
2. Call {create_session_call}
3. For each document in scenario setup.index_documents:
   Call index_document(filepath=<absolute path>, session_id=<session_id from step 2>)
   CRITICAL: Always pass the session_id so documents are linked to the session and visible to the agent.
   If chunk_count=0 or error AND scenario category != "adversarial": return status="SETUP_ERROR"
   For adversarial scenarios: 0 chunks is expected — continue

### Phase 2: Simulate + Judge
IMPORTANT RULES:
- Generate EXACTLY the turns listed in the scenario. Do NOT add extra turns.
- After judging all turns, IMMEDIATELY return the JSON result. Do NOT loop.
- For adversarial scenarios (category="adversarial"): agent failure/empty responses are EXPECTED behaviors. Judge once and terminate.
- If agent gives a confusing response, judge it as-is and move on. Do NOT resend the message.

For each turn in the scenario:
{message_steps}
2. Call start_message(session_id, user_message), then
   wait_for_turn(session_id, until="attention", timeout_ms=600000).
   The agent can ask for permission or ask the user a question.
{permission_steps}
   - pending_question: answer it in character with answer_question.
   Repeat until the turn is idle. If wait_for_turn times out, call it once more.
3. Call get_messages(session_id, full_replies=True) and judge the LAST assistant message, with its
   tool steps, using the PER-TURN JUDGE INSTRUCTIONS section above

### Phase 3: Full trace
After all turns, call get_messages(session_id, full_replies=True) for the persisted full trace.

### Phase 4: Scenario judgment
Evaluate holistically using the SCENARIO-LEVEL JUDGE INSTRUCTIONS section above

### Phase 5: Preserve session
Do NOT call delete_session. Leave the session intact so it can be reviewed in the Agent UI after the eval completes.

### Phase 6: Return result
Return a single JSON object to stdout with this structure.
`session_id` MUST be the id returned by create_session in Phase 1 — the runner
reads that session back to verify which agent actually answered.
{{
  "scenario_id": "...",
  "session_id": "...",
  "status": "PASS|FAIL|BLOCKED_BY_ARCHITECTURE|INFRA_ERROR|SETUP_ERROR|TIMEOUT|ERRORED",
  "overall_score": 0-10,
  "turns": [
    {{
      "turn": 1,
      "user_message": "...",
      "agent_response": "...",
      "agent_tools": ["tool1"],
      "scores": {{"correctness": 0-10, "tool_selection": 0-10, "context_retention": 0-10,
                  "completeness": 0-10, "efficiency": 0-10, "personality": 0-10, "error_recovery": 0-10}},
      "overall_score": 0-10,
      "pass": true,
      "failure_category": null,
      "reasoning": "...",
      "performance": {{
        "tokens_per_second": 39.9 or null,
        "time_to_first_token": 1.163 or null,
        "input_tokens": 616 or null,
        "output_tokens": 320 or null,
        "flags": []
      }}
    }}
  ],
  "performance_summary": {{
    "avg_tokens_per_second": N.N or null,
    "avg_time_to_first_token": N.NNN or null,
    "total_input_tokens": N,
    "total_output_tokens": N,
    "flags": []
  }},
  "root_cause": null,
  "recommended_fix": null,
  "cost_estimate": {{"turns": N, "estimated_usd": 0.00}}
}}
"""


_SCORE_WEIGHTS = {
    "correctness": 0.25,
    "tool_selection": 0.20,
    "context_retention": 0.20,
    "completeness": 0.15,
    "efficiency": 0.10,
    "personality": 0.05,
    "error_recovery": 0.05,
}

# Significant score drop within the same pass/fail status warrants a warning
_SCORE_REGRESSION_THRESHOLD = 2.0


@functools.lru_cache(maxsize=1)
def _load_simulator_content() -> str:
    return (EVAL_DIR / "prompts" / "simulator.md").read_text(encoding="utf-8")


@functools.lru_cache(maxsize=1)
def _load_judge_turn_content() -> str:
    return (EVAL_DIR / "prompts" / "judge_turn.md").read_text(encoding="utf-8")


@functools.lru_cache(maxsize=1)
def _load_judge_scenario_content() -> str:
    return (EVAL_DIR / "prompts" / "judge_scenario.md").read_text(encoding="utf-8")


def recompute_turn_score(scores: dict) -> float:
    """Recompute weighted overall_score from dimension scores.

    Used to validate that the eval agent's arithmetic matches the rubric.
    Returns -1.0 if required dimensions are missing.
    """
    if not all(k in scores for k in _SCORE_WEIGHTS):
        return -1.0
    if not all(isinstance(scores[k], (int, float)) for k in _SCORE_WEIGHTS):
        return -1.0
    # Clamp each dimension to [0, 10] — a hallucinating eval agent could return
    # out-of-range values that would inflate/deflate the weighted score.
    return sum(max(0, min(10, scores[k])) * w for k, w in _SCORE_WEIGHTS.items())


def _validate_turn_scores(result: dict) -> list:
    """Check for turns where dimension scores were missing and could not be recomputed.

    This runs after the score-overwrite pass, so a discrepancy between reported
    and recomputed only remains for turns where recompute_turn_score returned -1
    (missing dimensions).  Returns warning strings for those turns.
    """
    warnings = []
    for turn in result.get("turns", []):
        scores = turn.get("scores", {})
        reported = turn.get("overall_score")
        if not isinstance(reported, (int, float)):
            continue
        computed = recompute_turn_score(scores)
        if computed < 0:
            warnings.append(
                f"Turn {turn.get('turn', '?')}: missing dimension scores — "
                f"score could not be recomputed (reported={reported:.2f})"
            )
    return warnings


#: The step the app shows while it indexes a chat's attached documents; the
#: model never chose it, so it is not one of the agent's tool calls.
_APP_INDEX_STEP = "index_documents"


def _aggregate_performance(result: dict, scenario_id: str) -> None:
    """Aggregate per-turn performance data into a scenario-level performance_summary.

    Mutates *result* in place.  Performance data is informational — missing data
    does not affect pass/fail and is expected when using non-Lemonade providers.
    """
    tps_values = []
    ttft_values = []
    total_input = 0
    total_output = 0
    all_flags: set = set()

    for turn in result.get("turns", []):
        perf = turn.get("performance")
        if not isinstance(perf, dict):
            continue

        tps = perf.get("tokens_per_second")
        if isinstance(tps, (int, float)) and tps > 0:
            tps_values.append(tps)

        ttft = perf.get("time_to_first_token")
        if isinstance(ttft, (int, float)) and ttft > 0:
            ttft_values.append(ttft)

        inp = perf.get("input_tokens")
        if isinstance(inp, (int, float)):
            total_input += int(inp)

        out = perf.get("output_tokens")
        if isinstance(out, (int, float)):
            total_output += int(out)

        flags = perf.get("flags")
        if isinstance(flags, list):
            all_flags.update(flags)

    # Tool calls come from the judge's observed agent_tools, which is recorded
    # for every turn whether or not the backend reported inference stats — so
    # this is available even when performance is flagged no_stats.
    tool_calls_per_turn = [
        sum(1 for tool in (turn.get("agent_tools") or []) if tool != _APP_INDEX_STEP)
        for turn in result.get("turns", [])
    ]
    total_tool_calls = sum(tool_calls_per_turn)

    if tps_values or ttft_values or total_input or total_output:
        avg_tps = sum(tps_values) / len(tps_values) if tps_values else None
        avg_ttft = sum(ttft_values) / len(ttft_values) if ttft_values else None
        result["performance_summary"] = {
            "avg_tokens_per_second": round(avg_tps, 1) if avg_tps else None,
            # min/max alongside the average: an average hides the slow turn,
            # and the slow turn is the one a user notices.
            "min_tokens_per_second": round(min(tps_values), 1) if tps_values else None,
            "max_tokens_per_second": round(max(tps_values), 1) if tps_values else None,
            "avg_time_to_first_token": round(avg_ttft, 3) if avg_ttft else None,
            "min_time_to_first_token": (
                round(min(ttft_values), 3) if ttft_values else None
            ),
            "max_time_to_first_token": (
                round(max(ttft_values), 3) if ttft_values else None
            ),
            "total_input_tokens": total_input,
            "total_output_tokens": total_output,
            "turns_measured": len(tps_values),
            "total_tool_calls": total_tool_calls,
            "max_tool_calls_in_a_turn": (
                max(tool_calls_per_turn) if tool_calls_per_turn else None
            ),
            "flags": sorted(all_flags),
        }
        if avg_tps:
            print(
                f"[PERF] {scenario_id} — {avg_tps:.1f} tok/s avg, "
                f"{total_input}→{total_output} tokens",
                file=sys.stderr,
            )
    else:
        # Stays None with no inference stats — deliberately. scorecard.py counts
        # any dict here toward `scenarios_with_data`, so emitting a stats-less
        # summary would inflate that number and overstate what was measured.
        # Tool usage is reported separately below instead.
        result["performance_summary"] = None

    # Tool usage is measured from the judge's observed calls, so it is real even
    # when the backend reported no inference stats — kept out of
    # performance_summary so it can never be mistaken for stats coverage.
    if tool_calls_per_turn:
        result["tool_usage"] = {
            "total_tool_calls": total_tool_calls,
            "max_tool_calls_in_a_turn": max(tool_calls_per_turn),
            "turns": len(tool_calls_per_turn),
        }


#: A scenario's result is judged when the judge actually scored it; infra
#: failures say nothing about quality and must not count toward a pass rate.
_STABILITY_JUDGED = {"PASS", "FAIL", "BLOCKED_BY_ARCHITECTURE"}


def summarize_attempts(attempts: list) -> dict:
    """Fold N runs of one scenario into a single result carrying stability.

    The representative result is the WORST judged attempt, so a scenario that
    fails intermittently never reports as a clean pass. ``stability`` is what
    n=1 cannot express:

    ``stable-pass`` every judged attempt passed; ``flaky`` some did and some did
    not — the case that silently looks like either a pass or a hard failure at
    n=1; ``stable-fail`` none passed.
    """
    if not attempts:
        raise ValueError("summarize_attempts requires at least one attempt")
    if len(attempts) == 1:
        return attempts[0]

    judged = [a for a in attempts if a.get("status") in _STABILITY_JUDGED]
    passes = [a for a in judged if a.get("status") == "PASS"]
    # Worst-first: a FAIL outranks a PASS as the representative outcome.
    representative = min(
        judged or attempts,
        key=lambda a: (a.get("status") == "PASS", a.get("overall_score") or 0.0),
    )
    result = dict(representative)
    usage = merge_scenario_usage(a.get("claude_usage") for a in attempts)
    if usage is None:
        result.pop("claude_usage", None)
    else:
        result["claude_usage"] = usage

    scores = [
        a["overall_score"]
        for a in judged
        if isinstance(a.get("overall_score"), (int, float))
    ]
    if judged:
        pass_rate = len(passes) / len(judged)
        stability = (
            "stable-pass"
            if len(passes) == len(judged)
            else "stable-fail" if not passes else "flaky"
        )
    else:
        pass_rate = None
        stability = None

    result["stability"] = {
        "runs": len(attempts),
        "judged": len(judged),
        "pass_count": len(passes),
        "pass_rate": round(pass_rate, 4) if pass_rate is not None else None,
        "stability": stability,
        "score_avg": round(statistics.fmean(scores), 3) if scores else None,
        "score_min": round(min(scores), 3) if scores else None,
        "score_max": round(max(scores), 3) if scores else None,
        # stdev needs 2+ points; a single judged attempt has no spread to report.
        "score_stdev": round(statistics.stdev(scores), 3) if len(scores) > 1 else None,
        "statuses": [a.get("status") for a in attempts],
    }
    return result


def _check_mcp_server_commands() -> list:
    """Verify every MCP server in the config has a runnable command.

    Without this, a missing interpreter surfaces mid-run as a scenario with no
    callable tools — scored ``INFRA_ERROR 0.0/10``, which reads like an agent
    failure rather than a broken host.
    """
    errors = []
    try:
        config = load_mcp_config_template()
    except (OSError, ValueError) as e:
        return [str(e)]

    for name, server in (config.get("mcpServers") or {}).items():
        command = (server or {}).get("command")
        if not isinstance(command, str) or not command:
            errors.append(
                f"MCP server '{name}' in {MCP_CONFIG} has no 'command' — "
                f"add one naming the executable that serves it."
            )
            continue

        resolved = _resolve_mcp_command(command)
        found = shutil.which(resolved)
        if not found and Path(resolved).is_file() and os.access(resolved, os.X_OK):
            found = resolved
        if not found:
            hint = (
                f"the eval is running under {sys.executable}, which is missing or "
                f"not executable"
                if resolved != command
                else f"install it or correct 'command' in {MCP_CONFIG}"
            )
            errors.append(
                f"MCP server '{name}' command not executable: {resolved!r} "
                f"(from 'command': {command!r} in {MCP_CONFIG}) — {hint}. "
                f"Without it no eval tools are callable and every scenario "
                f"scores INFRA_ERROR."
            )

    return errors


MCP_HANDSHAKE_TIMEOUT_S = 20

# stderr text → the fix to name. A launcher dying at import is the common case.
_MCP_STDERR_HINTS = (
    (
        re.compile(r"No module named '?mcp[.'\s]"),
        "the MCP SDK is not installed in this venv — install it with "
        '`uv pip install -e ".[mcp]"` (or `pip install "amd-gaia[mcp]"`)',
    ),
    (
        re.compile(r"No module named '?gaia[.'\s]"),
        f"gaia is not importable from {sys.executable} — run the eval from the "
        "venv GAIA is installed in",
    ),
)


def _read_initialize_response(stdout, request_id):
    """Return the first JSON-RPC message on ``stdout`` whose id is ``request_id``."""
    for line in stdout:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"non-JSON line on stdout: {line[:200]!r}") from e
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    return None


def _probe_mcp_server(name, server, timeout=MCP_HANDSHAKE_TIMEOUT_S) -> Optional[str]:
    """Start one MCP server and complete ``initialize``; return an error or None.

    A command that resolves can still crash on import, and ``claude -p`` only
    reports that as CONNECTION_CLOSED — so the server must actually answer.
    """
    import threading

    command = [server["command"], *(server.get("args") or [])]
    env = {**os.environ, **{k: str(v) for k, v in (server.get("env") or {}).items()}}
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "gaia-eval-preflight", "version": "1"},
        },
    }

    try:
        proc = subprocess.Popen(
            command,
            cwd=str(REPO_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as e:
        return f"MCP server '{name}' could not be started ({command!r}): {e}"

    outcome = {}
    stderr_chunks = []

    def _talk():
        try:
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            outcome["response"] = _read_initialize_response(proc.stdout, 1)
        except OSError:
            outcome["response"] = None  # pipe closed: the server already exited
        except ValueError as e:
            outcome["error"] = str(e)

    talker = threading.Thread(target=_talk, daemon=True)
    drainer = threading.Thread(
        target=lambda: stderr_chunks.append(proc.stderr.read()), daemon=True
    )
    talker.start()
    drainer.start()
    talker.join(timeout)
    timed_out = talker.is_alive()
    if not timed_out and outcome.get("response") is None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(5)  # stdout closed; let the exit code land
    exit_code = proc.poll()

    proc.kill()
    proc.wait()
    drainer.join(5)

    response = outcome.get("response")
    if not timed_out and isinstance(response, dict) and "result" in response:
        return None

    if timed_out:
        cause = f"no initialize response within {timeout}s"
    elif "error" in outcome:
        cause = f"broke the protocol: {outcome['error']}"
    elif response is None:
        cause = f"exited (code {exit_code}) before answering initialize"
    else:
        cause = f"answered initialize without a result: {json.dumps(response)[:300]}"

    stderr_text = "".join(stderr_chunks).strip()
    hint = next((h for rx, h in _MCP_STDERR_HINTS if rx.search(stderr_text)), None)
    tail = "\n".join(stderr_text.splitlines()[-15:])
    message = (
        f"MCP server '{name}' ({' '.join(command)}) {cause}. "
        "Every scenario would score INFRA_ERROR (CONNECTION_CLOSED)."
    )
    if hint:
        message += f" Fix: {hint}."
    message += (
        "\n    server stderr:\n      " + tail.replace("\n", "\n      ")
        if tail
        else "\n    server stderr: (empty)"
    )
    return message


def _check_mcp_server_handshakes() -> list:
    """Start each configured MCP server and require a JSON-RPC handshake."""
    try:
        config = _resolved_mcp_config()
    except (OSError, ValueError) as e:
        return [str(e)]
    errors = []
    for name, server in (config.get("mcpServers") or {}).items():
        error = _probe_mcp_server(name, server)
        if error:
            errors.append(error)
    return errors


def preflight_check(backend_url, scenarios=None):
    """Check prerequisites before running scenarios.

    Args:
        backend_url: Agent UI backend URL.
        scenarios: Optional iterable of ``(path, scenario_data)`` tuples — when
            provided, also verifies any category-specific prerequisites (e.g.
            memory scenarios need ``GAIA_MEMORY_ADMIN=1`` on the backend so
            the eval simulator can reset state between runs).

    Returns a list of error strings; empty list means preflight passed.
    """
    import urllib.error
    import urllib.request

    errors = []

    # Check Agent UI health
    try:
        with urlopen(f"{backend_url}/api/health", timeout=5) as r:
            if r.status != 200:
                errors.append(f"Agent UI returned HTTP {r.status}")
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        # ConnectionError catches http.client.RemoteDisconnected, which is not a
        # URLError - see urllib.request.AbstractHTTPHandler.do_open.
        errors.append(f"Agent UI not reachable at {backend_url}: {e}")
    try:
        read_token()
    except UITokenError as e:
        errors.append(str(e))

    # Check corpus manifest
    if not MANIFEST.exists():
        errors.append(f"Corpus manifest not found: {MANIFEST}")

    # Check MCP config
    if not MCP_CONFIG.exists():
        errors.append(f"MCP config not found: {MCP_CONFIG}")
    else:
        command_errors = _check_mcp_server_commands()
        errors.extend(command_errors or _check_mcp_server_handshakes())

    # Check claude CLI
    if cloud_blocked():
        errors.append(
            "Local only is on, and scenarios are driven and judged by Claude in "
            "the cloud. Run `gaia config set network_policy cloud_allowed` first."
        )
    claude_bin = shutil.which("claude")
    if not claude_bin:
        errors.append("'claude' CLI not found on PATH — install Claude Code CLI")
    else:
        try:
            result = subprocess.run(
                [claude_bin, "--version"],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                errors.append(
                    "'claude' CLI not found on PATH — install Claude Code CLI"
                )
        except FileNotFoundError:
            errors.append("'claude' CLI not found on PATH — install Claude Code CLI")
        try:
            announce(resolve_claude_credential(), role="Claude eval driver")
        except (ValueError, RuntimeError) as e:
            errors.append(str(e))

    # The per-scenario memory reset goes through an endpoint gated by
    # GAIA_MEMORY_ADMIN=1; without it every scenario would inherit the last
    # one's facts.
    has_memory_scenarios = scenarios is not None and any(
        _scenario_clears_memory(sd) for _path, sd in scenarios
    )
    # Long-term memory defaults OFF in the Agent UI. With it off, every
    # `remember` returns "skipped" and the scenario scores memory being off.
    if scenarios is not None and any(
        _scenario_needs_memory(sd) for _path, sd in scenarios
    ):
        memory_off_error = _probe_memory_enabled(backend_url)
        if memory_off_error:
            errors.append(memory_off_error)
    if has_memory_scenarios:
        memory_admin_error = _probe_memory_admin(backend_url)
        if memory_admin_error:
            errors.append(memory_admin_error)

    # gaia_email reads an offline fixture mailbox; without it every scenario
    # would score a "no mailbox connected" answer as the agent's failure.
    if scenarios is not None and any(
        (sd or {}).get("category") == "gaia_email" for _path, sd in scenarios
    ):
        mailbox_error = _probe_eval_mailbox(backend_url)
        if mailbox_error:
            errors.append(mailbox_error)

    # Clearing the script is harmless, so it doubles as the probe.
    if scenarios is not None and any(
        _decline_commands(sd or {}) for _path, sd in scenarios
    ):
        scripted_user_error = _set_scripted_user(backend_url, [])
        if scripted_user_error:
            errors.append(scripted_user_error)

    return errors


_MAILBOX_FIXTURE_STATES = {"attached": True, "detached": False}


def _apply_mailbox_fixture(backend_url: str, scenario_data: dict) -> Optional[str]:
    """Set the fixture mailbox to the scenario's ``setup.mailbox_fixture``.

    Done by the runner, not the simulator: the switch is process-wide, so one
    skipped call would leave every later scenario reading "no mailbox".
    Returns ``None`` on success, or an error string.
    """
    import urllib.error
    import urllib.request

    state = (scenario_data.get("setup") or {}).get("mailbox_fixture")
    if state is None:
        return None
    if state not in _MAILBOX_FIXTURE_STATES:
        return (
            f"setup.mailbox_fixture is {state!r}; use one of "
            f"{sorted(_MAILBOX_FIXTURE_STATES)}"
        )
    url = f"{backend_url}/api/connectors/eval-mailbox"
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps({"attached": _MAILBOX_FIXTURE_STATES[state]}).encode(),
            headers={"Content-Type": "application/json", **auth_headers()},
            method="POST",
        )
        with urlopen(req, timeout=10) as r:
            body = json.loads(r.read().decode("utf-8"))
    except UITokenError as e:
        return str(e)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return (
            f"could not set the fixture mailbox to {state} via {url}: {e}. Start "
            "the backend with GAIA_EVAL_MAILBOX pointing at "
            "tests/fixtures/gaia/email/eval_inbox.mbox."
        )
    if body.get("attached") != _MAILBOX_FIXTURE_STATES[state]:
        return f"{url} did not switch the fixture mailbox to {state}: {body}"
    return None


def _skills_absent_error(names) -> Optional[str]:
    """Why ``setup.skills_absent`` is malformed, or ``None`` when it is usable."""
    from gaia.skills.errors import SkillValidationError
    from gaia.skills.naming import validated_skill_name

    if names is None:
        return None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return (
            "setup.skills_absent must be a list of skill names the runner removes "
            "before the scenario starts, e.g. ['unit-convert']"
        )
    for name in names:
        try:
            validated_skill_name(name, source="setup.skills_absent")
        except SkillValidationError as e:
            return str(e)
    return None


def _reaches_real_home(path: Path, real_home: Path) -> bool:
    """True if *path* is, or sits inside, *real_home* through any alias.

    Path equality misses links and second spellings (a junction, a UNC admin
    share), so each existing ancestor is also compared by file identity.
    A path that cannot be checked counts as reaching the real home.
    """
    target = path.resolve()
    real = real_home.resolve()
    if target == real or real in target.parents:
        return True
    if not real.exists():
        return False
    for candidate in (target, *target.parents):
        try:
            if candidate.exists() and os.path.samefile(candidate, real):
                return True
        except OSError:
            return True
    return False


def _apply_skills_absent(scenario_data: dict) -> Optional[str]:
    """Remove the scenario's ``setup.skills_absent`` skills from the eval home.

    Scenarios in one category share a GAIA home, so a skill an earlier scenario
    (or an earlier attempt) installed would otherwise still be there. Runs before
    every attempt, including a re-run after an account switch. Refuses the
    machine's real ``~/.gaia``. Returns ``None`` on success, or an error string.
    """
    from gaia.home import default_gaia_home
    from gaia.skills.errors import SkillError, SkillNotFoundError
    from gaia.skills.install import remove_skill
    from gaia.skills.manager import SkillManager

    names = (scenario_data.get("setup") or {}).get("skills_absent")
    if names is None:
        return None
    malformed = _skills_absent_error(names)
    if malformed:
        return malformed
    home = gaia_home()
    skills_root = home / "skills"
    if _reaches_real_home(home, default_gaia_home()) or _reaches_real_home(
        skills_root, default_gaia_home()
    ):
        return (
            f"setup.skills_absent deletes installed skills, but the eval home's "
            f"skills ({skills_root}) lead into the real home "
            f"({default_gaia_home()}). Run the category under an eval home, e.g. "
            "`python util/run_eval_lane.py --harness-binary <path-to-gaiacpp> "
            "--category "
            f"{scenario_data.get('category', '<category>')}`."
        )
    manager = SkillManager(user_skills_root=skills_root)
    for name in names:
        try:
            removed = remove_skill(name, manager=manager)
        except SkillNotFoundError:
            continue
        except SkillError as e:
            return f"setup.skills_absent could not remove '{name}' from {home}: {e}"
        logger.info("Removed leftover skill '%s' from %s", name, removed.path)
    return None


def _probe_eval_mailbox(backend_url: str) -> Optional[str]:
    """Verify the backend serves the gaia_email fixture mailbox.

    Returns ``None`` on success, or an error string for the preflight list.
    """
    import urllib.error
    import urllib.request

    url = f"{backend_url}/api/connectors/eval-mailbox"
    try:
        req = urllib.request.Request(url, headers=auth_headers())
        with urlopen(req, timeout=5) as r:
            if r.status != 200:
                return (
                    f"Eval mailbox probe returned unexpected HTTP {r.status} from {url}"
                )
            state = json.loads(r.read().decode("utf-8"))
        if not state.get("exists"):
            return (
                f"The backend's GAIA_EVAL_MAILBOX is {state.get('path')!r}, which "
                "does not exist on its machine. Build it with `python "
                "tests/fixtures/gaia/email/build_mailbox.py` and restart the backend "
                "with the absolute path."
            )
        return None
    except UITokenError as e:
        return str(e)
    except urllib.error.HTTPError as e:
        if e.code in (403, 404):
            return (
                "gaia_email scenarios read an offline fixture mailbox, but the "
                f"backend at {backend_url} does not serve one (HTTP {e.code} from "
                f"{url}). Restart the Agent UI backend with GAIA_EVAL_MAILBOX "
                "pointing at tests/fixtures/gaia/email/eval_inbox.mbox, e.g.:\n"
                "    GAIA_EVAL_MAILBOX=$PWD/tests/fixtures/gaia/email/eval_inbox.mbox "
                "GAIA_MEMORY_ADMIN=1 python -m gaia.ui.server --port 4200"
            )
        return f"Eval mailbox probe failed with HTTP {e.code} from {url}: {e.reason}"
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return (
            f"Eval mailbox probe could not reach {backend_url}: {e}. "
            "Is the Agent UI backend running?"
        )


#: Categories whose scenarios are about long-term memory itself.
_MEMORY_CATEGORIES = frozenset({"memory", "gaia_memory"})


def _scenario_needs_memory(scenario_data: Optional[dict]) -> bool:
    """True when a scenario reads or writes long-term memory.

    A scenario outside the memory categories still depends on it when its
    setup clears or seeds the store (a preference that must survive a new
    session, a check-in that must be recalled later).
    """
    scenario_data = scenario_data or {}
    if scenario_data.get("category") in _MEMORY_CATEGORIES:
        return True
    setup = scenario_data.get("setup") or {}
    return "memory_clear" in setup or "memory_seed" in setup


def _scenario_clears_memory(scenario_data: Optional[dict]) -> bool:
    """True when the runner wipes long-term memory before this scenario.

    Every scenario that runs against a live memory store starts from an empty
    one, so a fact an earlier scenario stored cannot answer for this one.
    ``setup.memory_clear: false`` opts out, for a scenario that deliberately
    reads what an earlier scenario left behind.
    """
    scenario_data = scenario_data or {}
    if (scenario_data.get("setup") or {}).get("memory_clear") is False:
        return False
    category = str(scenario_data.get("category") or "")
    return _scenario_needs_memory(scenario_data) or category.startswith("gaia_")


def _reset_memory(backend_url: str, scenario_data: dict) -> Optional[str]:
    """Clear the backend's whole memory store before a scenario that needs it.

    Done by the runner, not the simulator, so a skipped tool call cannot let
    one scenario's facts leak into the next. Returns ``None`` on success, or
    an error string.
    """
    import urllib.error
    import urllib.request

    if not _scenario_clears_memory(scenario_data):
        return None
    url = f"{backend_url}/api/memory/admin/clear"
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps({"scope": "all"}).encode("utf-8"),
            headers={"Content-Type": "application/json", **auth_headers()},
            method="POST",
        )
        with urlopen(req, timeout=30) as r:
            body = json.loads(r.read().decode("utf-8"))
    except UITokenError as e:
        return f"could not clear memory before the scenario: {e}"
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return (
                f"could not clear memory before the scenario: {url} returned 403. "
                "Restart the Agent UI backend with GAIA_MEMORY_ADMIN=1, or set "
                "setup.memory_clear: false if the scenario must keep earlier memory."
            )
        return f"could not clear memory before the scenario: HTTP {e.code} from {url}: {e.reason}"
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return (
            f"could not clear memory before the scenario via {url}: {e}. "
            "Is the Agent UI backend running?"
        )
    except json.JSONDecodeError as e:
        return f"memory clear at {url} returned a non-JSON response: {e}"
    if (
        not isinstance(body, dict)
        or body.get("scope") != "all"
        or not isinstance(body.get("cleared"), dict)
    ):
        return f"memory clear at {url} did not confirm a full wipe: {body!r}"
    return None


def _probe_memory_enabled(backend_url: str) -> Optional[str]:
    """Verify long-term memory is switched on in the backend under test.

    Returns ``None`` when ``GET /api/memory/settings`` reports
    ``memory_enabled: true``, otherwise an error string for the preflight list.
    """
    import urllib.error
    import urllib.request

    url = f"{backend_url}/api/memory/settings"
    enable = (
        f"curl -X PUT {url} -H 'X-Gaia-UI: 1' "
        f"-H \"Authorization: Bearer $(cat '{token_path()}')\" "
        "-H 'Content-Type: application/json' -d '{\"memory_enabled\": true}'"
    )
    try:
        req = urllib.request.Request(url, headers=auth_headers())
        with urlopen(req, timeout=5) as r:
            settings = json.loads(r.read().decode("utf-8"))
    except UITokenError as e:
        return str(e)
    except urllib.error.HTTPError as e:
        return f"Memory settings probe failed with HTTP {e.code} from {url}: {e.reason}"
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return (
            f"Memory settings probe could not reach {backend_url}: {e}. "
            "Is the Agent UI backend running?"
        )
    except json.JSONDecodeError as e:
        return f"Memory settings probe got a non-JSON response from {url}: {e}"
    if not isinstance(settings, dict):
        return (
            f"Memory settings probe expected a JSON object from {url}, "
            f"got {type(settings).__name__}"
        )
    if settings.get("memory_enabled") is True:
        return None
    return (
        "Scenarios that use long-term memory are queued, but the backend at "
        f"{backend_url} has memory switched off ({url} reports "
        f"memory_enabled={settings.get('memory_enabled')!r}; someone turned it "
        "off in Settings). Every `remember` would return 'skipped' and the scores would "
        "measure memory being off. Turn it on, then re-run:\n"
        f"    {enable}"
    )


def _probe_memory_admin(backend_url: str) -> Optional[str]:
    """Verify the backend has ``GAIA_MEMORY_ADMIN=1`` set.

    Probes ``POST /api/memory/admin/seed`` with an empty items list — the
    endpoint short-circuits to ``{"count": 0, "ids": []}`` without writing
    anything when admin is enabled, or returns 403 with an actionable
    message when it isn't.

    Returns ``None`` on success, or an error string ready for the preflight
    error list.
    """
    import urllib.error
    import urllib.request

    try:
        req = urllib.request.Request(
            f"{backend_url}/api/memory/admin/seed",
            data=b'{"items":[]}',
            headers={"Content-Type": "application/json", **auth_headers()},
            method="POST",
        )
        with urlopen(req, timeout=5) as r:
            if r.status == 200:
                return None
            return (
                f"Memory admin probe returned unexpected HTTP {r.status} "
                f"from {backend_url}/api/memory/admin/seed"
            )
    except UITokenError as e:
        return str(e)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return (
                "Memory scenarios require GAIA_MEMORY_ADMIN=1 on the backend, "
                "but the backend at "
                f"{backend_url} returned 403 from /api/memory/admin/seed. "
                "Restart the Agent UI backend with that env var set, e.g.:\n"
                "    GAIA_MEMORY_ADMIN=1 GAIA_MEMORY_MCP_ALWAYS=1 gaia chat --ui"
            )
        return (
            f"Memory admin probe failed with HTTP {e.code} from {backend_url}: "
            f"{e.reason}"
        )
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return (
            f"Memory admin probe could not reach {backend_url}: {e}. "
            "Is the Agent UI backend running?"
        )


def _load_merged_manifest(extra_corpus_dirs=None):
    """Load and merge corpus manifest from built-in + user-local + extra dirs.

    Args:
        extra_corpus_dirs: Optional list of additional corpus directories, each
            expected to contain a ``manifest.json``.

    Returns:
        Merged manifest dict with combined document lists.
    """
    manifest_data = json.loads(MANIFEST.read_text(encoding="utf-8"))

    # Merge real-world manifest facts if present
    if REAL_WORLD_MANIFEST.exists():
        try:
            rw_manifest = json.loads(REAL_WORLD_MANIFEST.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(
                f"[WARN] Could not load real-world manifest {REAL_WORLD_MANIFEST}: {exc}",
                file=sys.stderr,
            )
            rw_manifest = {}
        merged_docs = manifest_data.get("documents", []) + rw_manifest.get(
            "documents", []
        )
        manifest_data = {
            **manifest_data,
            "documents": merged_docs,
            "total_documents": len(merged_docs),
        }

    # Auto-discover user-local corpus manifest
    user_manifest = USER_CORPUS_DIR / "manifest.json"
    if user_manifest.is_file():
        try:
            user_data = json.loads(user_manifest.read_text(encoding="utf-8"))
            extra_docs = user_data.get("documents", [])
            manifest_data["documents"] = manifest_data.get("documents", []) + extra_docs
            manifest_data["total_documents"] = len(manifest_data["documents"])
            logger.info(
                "Merged %d document(s) from user corpus: %s",
                len(extra_docs),
                USER_CORPUS_DIR,
            )
        except (json.JSONDecodeError, OSError) as exc:
            print(
                f"[WARN] Could not load user corpus manifest {user_manifest}: {exc}",
                file=sys.stderr,
            )

    # Merge extra corpus directories from --corpus-dir
    if extra_corpus_dirs:
        for corpus_dir_str in extra_corpus_dirs:
            corpus_dir_path = Path(corpus_dir_str)
            extra_manifest = corpus_dir_path / "manifest.json"
            if extra_manifest.is_file():
                try:
                    extra_data = json.loads(extra_manifest.read_text(encoding="utf-8"))
                    extra_docs = extra_data.get("documents", [])
                    manifest_data["documents"] = (
                        manifest_data.get("documents", []) + extra_docs
                    )
                    manifest_data["total_documents"] = len(manifest_data["documents"])
                    logger.info(
                        "Merged %d document(s) from extra corpus: %s",
                        len(extra_docs),
                        corpus_dir_path,
                    )
                except (json.JSONDecodeError, OSError) as exc:
                    print(
                        f"[WARN] Could not load corpus manifest {extra_manifest}: {exc}",
                        file=sys.stderr,
                    )
            else:
                logger.warning(
                    "No manifest.json found in corpus dir: %s", corpus_dir_path
                )

    return manifest_data


def _decline_commands(scenario_data: dict) -> list:
    return list((scenario_data.get("setup") or {}).get("decline_commands") or [])


def _decline_commands_times(scenario_data: dict):
    return (scenario_data.get("setup") or {}).get("decline_commands_times")


def _set_scripted_user(
    backend_url: str, commands: list, decline_times=None
) -> Optional[str]:
    """Script the backend's eval user to decline *commands*; ``[]`` clears it.

    *decline_times* caps declines of each command (see
    ``setup.decline_commands_times``); unset declines every time.

    Returns an actionable error, or None once the backend accepted it.
    """
    import urllib.error
    import urllib.request

    payload: dict = {"decline_commands": commands}
    if decline_times is not None:
        payload["decline_commands_times"] = decline_times
    try:
        req = urllib.request.Request(
            f"{backend_url}/api/eval/scripted-user",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", **auth_headers()},
            method="POST",
        )
        with urlopen(req, timeout=5) as r:
            if r.status == 200:
                return None
            return f"Scripted-user setup returned HTTP {r.status} from {backend_url}"
    except UITokenError as e:
        return str(e)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return (
                "This scenario needs a scripted user who declines "
                f"{commands or 'commands'}, which the backend at {backend_url} "
                "refused (403). Restart the Agent UI backend with "
                "GAIA_EVAL_SCRIPTED_USER=1 set."
            )
        return f"Scripted-user setup failed with HTTP {e.code} from {backend_url}: {e.reason}"
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return f"Scripted-user setup could not reach {backend_url}: {e}"


def _provider_fault_value(scenario_data: dict):
    return (scenario_data.get("setup") or {}).get("provider_fault")


def _apply_provider_fault(scenario_data: dict) -> Optional[str]:
    """Arm the fault proxy for this scenario's ``setup.provider_fault``.

    The proxy is started by the lane harness (``util/run_eval_lane.py`` for a
    local run, ``eval_flagship.yml`` in CI), which points the backend's
    ``LEMONADE_BASE_URL`` at it and names it in ``GAIA_PROVIDER_FAULT_URL``.
    Returns ``None`` once armed (or when the scenario asks for no fault), else
    an actionable error string.
    """
    value = _provider_fault_value(scenario_data)
    if value is None:
        return None
    malformed = validate_provider_fault(value)
    if malformed:
        return f"{malformed}. Fix the scenario YAML before re-running."
    url = os.environ.get(PROVIDER_FAULT_URL_ENV, "").strip().rstrip("/")
    if not url:
        return (
            f"this scenario faults the model provider ({value}), but "
            f"{PROVIDER_FAULT_URL_ENV} is not set, so no fault proxy is "
            "running for the backend to talk to. Run the category through "
            "`python util/run_eval_lane.py --harness-binary <path-to-gaiacpp> "
            "--category "
            f"{scenario_data.get('category', '<category>')}` (or eval_flagship.yml "
            "in CI), which starts src/gaia/eval/provider_fault.py and points "
            "LEMONADE_BASE_URL at it."
        )
    try:
        response = requests.post(
            f"{url}/__provider_fault__/arm",
            json=value,
            timeout=10,
            proxies=proxies_for(url),
        )
        response.raise_for_status()
        armed = response.json().get("armed") is True
    except (requests.RequestException, ValueError) as e:
        return (
            f"could not arm the provider fault proxy at {url} ({e}). Check "
            "the proxy the lane harness started is still running, then re-run."
        )
    if not armed:
        return (
            f"the provider fault proxy at {url} did not confirm the fault "
            f"for {value}; check it is the gaia.eval.provider_fault proxy "
            "the lane harness started, then re-run."
        )
    return None


def _stamp_provider_fault(result: dict, scenario_data: dict) -> None:
    """A failed turn alone does not show the provider failed after the save."""
    value = _provider_fault_value(scenario_data)
    if (
        not value
        or "after_save" not in value
        or result.get("status") not in ("PASS", "FAIL")
    ):
        return
    url = os.environ.get(PROVIDER_FAULT_URL_ENV, "").strip().rstrip("/")
    try:
        response = requests.get(
            f"{url}/__provider_fault__/state", timeout=10, proxies=proxies_for(url)
        )
        response.raise_for_status()
        state = response.json()
        if (
            not isinstance(state, dict)
            or state.get("armed") is not True
            or state.get("spec") != fault_spec(value)
            or not isinstance(state.get("triggered"), bool)
        ):
            raise ValueError("fault proxy did not confirm the armed scenario")
    except (requests.RequestException, ValueError) as exc:
        message = f"Could not verify the provider interruption after the save ({exc})"
        if result["status"] == "PASS":
            result.update(status="INFRA_ERROR", error=message)
        else:
            result.setdefault("provenance_warning", []).append(message)
        return
    result["provider_fault_triggered"] = state["triggered"]
    if not state["triggered"]:
        message = (
            f"The proxy did not interrupt the model after a successful save of "
            f"{value['after_save']}. Check that the file was saved on its own before the next model request."
        )
        result["status"] = "FAIL"
        result["error"] = " ".join(filter(None, (result.get("error"), message)))


def _clear_provider_fault(scenario_data: dict) -> Optional[str]:
    """Disarm the fault proxy; ``None`` once clear or when no fault was set."""
    if _provider_fault_value(scenario_data) is None:
        return None
    url = os.environ.get(PROVIDER_FAULT_URL_ENV, "").strip().rstrip("/")
    if not url:
        return (
            f"{PROVIDER_FAULT_URL_ENV} is not set, so the armed fault cannot be cleared"
        )
    try:
        response = requests.post(
            f"{url}/__provider_fault__/disarm", timeout=10, proxies=proxies_for(url)
        )
        response.raise_for_status()
    except requests.RequestException as e:
        return f"could not disarm the provider fault proxy at {url} ({e})"
    return None


def _setup_errored_result(scenario_id: str, error: str) -> dict:
    return {
        "scenario_id": scenario_id,
        "status": "ERRORED",
        "overall_score": None,
        "turns": [],
        "error": error,
        "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
    }


def run_scripted_scenario(
    _scenario_path,
    scenario_data,
    run_dir,
    backend_url,
    *args,
    **kwargs,
):
    """Run one scenario, scripting the user's denials around it when it asks.

    Every scenario's permission prompts are answered at once under its
    ``setup.approve_prompts``, and whatever it leaves running on the backend
    is stopped before the next one starts (:class:`ScenarioBackend`).

    ``setup.decline_commands`` scripts a user who says no to those commands
    and answers no questions, then is cleared so it never leaks into the next
    scenario. ``setup.decline_commands_times`` caps those denials per command,
    so a later re-ask the user agrees to reaches the normal approval path.
    ``setup.provider_fault`` arms the lane's fault proxy for the scenario and
    disarms it afterwards for the same reason.
    """
    # A local run stages fixtures under its own folder and port (fixture_env).
    scenario_data = localize(scenario_data, *fixture_env_from_env())
    kwargs.setdefault("scenario_backend", ScenarioBackend(backend_url, scenario_data))
    scenario_id = scenario_data["id"]
    declined = _decline_commands(scenario_data)
    if declined:
        error = _set_scripted_user(
            backend_url, declined, _decline_commands_times(scenario_data)
        )
        if error:
            print(f"[ERROR] {scenario_id} - {error}", file=sys.stderr)
            return _setup_errored_result(scenario_id, error)
    fault_error = _apply_provider_fault(scenario_data)
    if fault_error:
        if declined:
            leftover = _set_scripted_user(backend_url, [])
            if leftover:
                logger.error("Could not clear the scripted eval user: %s", leftover)
        print(f"[ERROR] {scenario_id} - {fault_error}", file=sys.stderr)
        return _setup_errored_result(scenario_id, fault_error)
    raised = None
    result = None
    try:
        result = run_scenario_subprocess(
            _scenario_path, scenario_data, run_dir, backend_url, *args, **kwargs
        )
    except BaseException as exc:
        raised = exc
    # The scenario's own failure is the one to surface; still try to clear.
    fault_clear_error = _clear_provider_fault(scenario_data)
    scripted_clear_error = _set_scripted_user(backend_url, []) if declined else None
    if raised is not None:
        if fault_clear_error:
            logger.error("Could not disarm the provider fault: %s", fault_clear_error)
        if scripted_clear_error:
            logger.error(
                "Could not clear the scripted eval user: %s", scripted_clear_error
            )
        raise raised
    if scripted_clear_error and fault_clear_error:
        raise RuntimeError(
            f"Could not clear the scripted eval user after {scenario_id}: "
            f"{scripted_clear_error}. Also could not disarm the provider "
            f"fault ({fault_clear_error}). Later scenarios would inherit "
            "both; restart the Agent UI backend before re-running."
        )
    if scripted_clear_error:
        raise RuntimeError(
            f"Could not clear the scripted eval user after "
            f"{scenario_id}: {scripted_clear_error}. Later scenarios would "
            "inherit its denials; restart the Agent UI backend before re-running."
        )
    if fault_clear_error:
        raise RuntimeError(
            f"Could not disarm the provider fault after {scenario_id}: "
            f"{fault_clear_error}. Later scenarios would run against a "
            "faulted provider; restart the Agent UI backend before re-running."
        )
    return result


#: After a timeout, how long the killed driver's pipes get to drain.
_DRIVER_DRAIN_S = 30


def _driver_auth():
    """Return ``(flags, env)`` for the ``claude -p`` driver's authentication.

    Follows :func:`gaia.eval.claude_credential.resolve_claude_credential`. On
    the subscription the child loses ``ANTHROPIC_API_KEY``, which the CLI would
    prefer over OAuth. On a key, ``--bare`` gives a clean subprocess (no hooks,
    no CLAUDE.md auto-load) and restricts auth to that key. ``env`` is ``None``
    when the child should inherit this process's environment as is.
    """
    credential = resolve_claude_credential()
    announce(credential, role="Claude eval driver")
    env = credential.cli_env(os.environ)
    return credential.cli_flags(), (None if env == dict(os.environ) else env)


@contextlib.contextmanager
def _scenario_comments():
    """Let fake gh processes share writes only while this scenario runs.

    The backend inherits the category's environment before the first scenario.
    Create the file exclusively so an overlapping run or stale data fails loud.
    """
    name = os.environ.get("GAIA_EVAL_GH_COMMENTS")
    if name is None:
        yield
        return
    path = Path(name)
    if (
        not path.is_absolute()
        or path != Path(os.environ["GAIA_HOME"]) / "fake-gh-comments.jsonl"
    ):
        raise ValueError("GAIA_EVAL_GH_COMMENTS must name the eval home's comment file")
    path.touch(exist_ok=False)
    try:
        yield
    finally:
        path.unlink()


def _run_driver(
    cmd, *, input, timeout, cwd, env=None
):  # pylint: disable=redefined-builtin
    """Run the eval driver; on timeout kill its whole process tree, then raise.

    Returns a ``CompletedProcess`` with text output, or raises
    ``subprocess.TimeoutExpired`` once the tree is dead.
    """
    popen_kwargs = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    proc = subprocess.Popen(  # pylint: disable=consider-using-with
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env=env,
        **popen_kwargs,
    )
    try:
        stdout, stderr = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=_DRIVER_DRAIN_S)
        except subprocess.TimeoutExpired:
            logger.error(
                "Eval driver (pid %s) still held its output %ss after it was "
                "killed; abandoning its pipes.",
                proc.pid,
                _DRIVER_DRAIN_S,
            )
        raise
    except BaseException:
        _kill_tree(proc)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def run_scenario_subprocess(
    _scenario_path,
    scenario_data,
    run_dir,
    backend_url,
    model,
    budget,
    timeout,
    keep_sessions=False,
    extra_corpus_dirs=None,
    agent_type=None,
    attempt=None,
    scenario_backend=None,
    agent_model=None,
):
    """Invoke claude -p for one scenario. Returns parsed result dict.

    *scenario_backend*, when given, answers the scenario's permission prompts
    while the driver runs and cleans the backend up after it.
    """
    scenario_id = scenario_data["id"]
    setup_error = (
        _apply_mailbox_fixture(backend_url, scenario_data)
        or _apply_skills_absent(scenario_data)
        or _reset_memory(backend_url, scenario_data)
    )
    if setup_error:
        print(f"[SETUP_ERROR] {scenario_id}: {setup_error}", flush=True)
        return {
            "scenario_id": scenario_id,
            "status": "SETUP_ERROR",
            "overall_score": None,
            "turns": [],
            "error": setup_error,
            "elapsed_s": 0.0,
            "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
        }
    manifest_data = _load_merged_manifest(extra_corpus_dirs=extra_corpus_dirs)

    prompt = build_scenario_prompt(
        scenario_data,
        manifest_data,
        backend_url,
        keep_sessions=keep_sessions,
        agent_type=agent_type,
        managed_prompts=scenario_backend is not None,
    )

    result_schema = json.dumps(
        {
            "type": "object",
            "required": ["scenario_id", "status", "overall_score", "turns"],
            "properties": {
                "scenario_id": {"type": "string"},
                # Not `required`: a driver that aborts before create_session
                # (Phase 1 step 1) has no id to give. Whether its absence is
                # fatal depends on the scenario, which a static schema cannot
                # see, so _stamp_agent_provenance owns that rule.
                "session_id": {"type": ["string", "null"]},
                "status": {"type": "string"},
                "overall_score": {"type": ["number", "null"]},
                "turns": {"type": "array"},
                "root_cause": {},
                "recommended_fix": {},
                "cost_estimate": {"type": "object"},
            },
        }
    )

    claude_bin = shutil.which("claude") or "claude"

    bare_flags, driver_env = _driver_auth()
    cmd = [claude_bin, "-p", *bare_flags]
    cmd.extend(
        [
            "--no-session-persistence",  # don't save eval sessions to disk
            "--output-format",
            "json",
            "--json-schema",
            result_schema,
            "--mcp-config",
            str(resolve_mcp_config(run_dir, backend_url)),
            "--strict-mcp-config",
            # No built-in tools: the driver works only through the agent UI's
            # MCP tools, and holds the judge's credentials.
            "--tools",
            "",
            "--model",
            model,
            "--dangerously-skip-permissions",
            "--max-budget-usd",
            budget,
        ]
    )

    if scenario_backend is not None:
        try:
            scenario_backend.start()
        except (requests.RequestException, UITokenError) as e:
            error = (
                f"Could not watch {scenario_id}'s sessions on the backend at "
                f"{backend_url}: {e}. Check the Agent UI backend is running."
            )
            print(f"[INFRA_ERROR] {scenario_id}: {error}", flush=True)
            return {
                "scenario_id": scenario_id,
                "category": scenario_data.get("category", "unknown"),
                "status": "INFRA_ERROR",
                "overall_score": None,
                "turns": [],
                "error": error,
                "elapsed_s": 0.0,
                "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
            }

    log_cursor = model_log.begin(scenario_data.get("tags") or [])
    print(f"\n[RUN] {scenario_id} — invoking claude -p ...", flush=True)
    start = time.time()
    cli_raw = None
    driver_proc = None

    assert_provider_permitted("the Claude Code CLI")
    try:
        with _scenario_comments():
            proc = _run_driver(
                cmd, input=prompt, timeout=timeout, cwd=str(REPO_ROOT), env=driver_env
            )
        driver_proc = proc
        elapsed = time.time() - start

        if proc.returncode != 0:
            # `--output-format json` puts the CLI's own error on stdout, so stderr
            # is routinely empty here — capture both or the failure is unreadable.
            detail = (
                "\n".join(
                    f"{name}: {text.strip()[:500]}"
                    for name, text in (("stderr", proc.stderr), ("stdout", proc.stdout))
                    if text and text.strip()
                )
                or f"no output on either stream (exit {proc.returncode})"
            )
            print(
                f"[ERROR] {scenario_id} — exit code {proc.returncode}", file=sys.stderr
            )
            print(detail, file=sys.stderr)
            result = {
                "scenario_id": scenario_id,
                "status": "ERRORED",
                "overall_score": None,
                "turns": [],
                "error": detail,
                "elapsed_s": elapsed,
                "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
            }
            usage = _driver_usage(proc.stdout)
            if usage is not None:
                result["driver_usage"] = usage
            cli_raw = _cli_payload(proc.stdout)
        else:
            # Parse JSON from stdout
            try:
                if not proc.stdout:
                    raise json.JSONDecodeError("Empty stdout", "", 0)
                # claude --output-format json wraps result; extract the content
                raw = json.loads(proc.stdout)
                cli_raw = raw if isinstance(raw, dict) else None
                # With --json-schema, structured result is in raw["structured_output"]
                # Without --json-schema, result is in raw["result"] (string or dict)
                if (
                    isinstance(raw, dict)
                    and raw.get("subtype") == "error_max_budget_usd"
                ):
                    # Budget exhausted before eval agent could return structured output
                    cost = raw.get("total_cost_usd", 0)
                    result = {
                        "scenario_id": scenario_id,
                        "status": "BUDGET_EXCEEDED",
                        "overall_score": None,
                        "turns": [],
                        "error": f"Budget cap hit after ${cost:.3f} ({raw.get('num_turns', '?')} turns)",
                        "cost_estimate": {
                            "turns": raw.get("num_turns", 0),
                            "estimated_usd": cost,
                        },
                    }
                elif (
                    isinstance(raw, dict)
                    and "structured_output" in raw
                    and raw["structured_output"]
                ):
                    result = raw["structured_output"]
                elif isinstance(raw, dict) and "result" in raw:
                    if isinstance(raw["result"], dict):
                        result = raw["result"]
                    else:
                        try:
                            result = json.loads(raw["result"])
                        except (json.JSONDecodeError, TypeError):
                            result = {
                                "scenario_id": scenario_id,
                                "status": "ERRORED",
                                "overall_score": None,
                                "turns": [],
                                "error": f"eval agent returned non-JSON result: {str(raw.get('result', ''))[:200]}",
                                "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
                            }
                else:
                    result = raw
                # Guard: eval agent must return a JSON object — arrays or scalars
                # are not processable.  Wrap them in an ERRORED result dict.
                if not isinstance(result, dict):
                    result = {
                        "scenario_id": scenario_id,
                        "status": "ERRORED",
                        "overall_score": None,
                        "turns": [],
                        "error": f"Eval agent returned non-object JSON: {type(result).__name__}",
                        "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
                    }
                # Guard: ensure required fields are present regardless of parse path.
                # Always inject the runner-known scenario_id — eval agent output may omit
                # it (partial JSON) or contain a wrong value; the runner's sid is authoritative.
                if isinstance(result, dict) and "status" not in result:
                    print(
                        f"[WARN] {scenario_id} — eval agent JSON missing 'status' field",
                        file=sys.stderr,
                    )
                    result.setdefault("status", "ERRORED")
                    result.setdefault("overall_score", None)
                    result.setdefault("turns", [])
                if isinstance(result, dict):
                    model_log.record_driver(log_cursor, scenario_data, result)
                    result["scenario_id"] = scenario_id
                result["elapsed_s"] = elapsed
            except (json.JSONDecodeError, KeyError) as e:
                print(f"[ERROR] {scenario_id} — JSON parse error: {e}", file=sys.stderr)
                result = {
                    "scenario_id": scenario_id,
                    "status": "ERRORED",
                    "overall_score": None,
                    "turns": [],
                    "error": (
                        f"JSON parse error: {e}. stdout: {proc.stdout[:300]}"
                        f"\nstderr: {proc.stderr[:300]}"
                    ),
                    "elapsed_s": elapsed,
                    "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
                }

    except subprocess.TimeoutExpired:
        elapsed = time.time() - start
        print(f"[TIMEOUT] {scenario_id} — exceeded {timeout}s", file=sys.stderr)
        result = {
            "scenario_id": scenario_id,
            "status": "TIMEOUT",
            "overall_score": None,
            "turns": [],
            "error": f"subprocess exceeded {timeout}s timeout",
            "elapsed_s": elapsed,
            "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
        }
    except BaseException:
        if scenario_backend is not None:
            scenario_backend.abort()
        raise

    # Runner-owned: never trust a usage block inside the driver's own JSON.
    result.pop("claude_usage", None)
    driver_usage = usage_from_cli(cli_raw)
    if driver_usage is not None:
        result["claude_usage"] = {"roles": {"driver": driver_usage}}

    result.pop("claude_outage", None)
    result.pop("not_run_reason", None)
    if result.get("status") == NOT_RUN:
        # Only the runner may say a scenario never started.
        result["status"] = "ERRORED"
        result["error"] = "eval driver reported NOT_RUN, which only the runner sets"
    outage = (
        classify_driver_failure(
            cli_raw, driver_proc.returncode, driver_proc.stdout, driver_proc.stderr
        )
        if driver_proc is not None
        else None
    )
    if outage is not None:
        result["status"] = "INFRA_ERROR"
        result["overall_score"] = None
        result["error"] = f"{outage.headline}: {outage.detail}"
        result["claude_outage"] = outage.as_dict()
        print(f"[INFRA_ERROR] {scenario_id} — {outage.headline}", file=sys.stderr)

    if scenario_backend is not None:
        scenario_backend.finish(result)
    model_log.finish(log_cursor, result)

    # Inject category from scenario YAML — eval agent doesn't include this field
    result.setdefault("category", scenario_data.get("category", "unknown"))

    # Provenance: which agent answered, not which one the runner asked for.
    _stamp_agent_provenance(result, scenario_data, agent_type, backend_url)
    _stamp_agent_model(result, scenario_data, agent_model, backend_url)

    # Trust dimension scores, not LLM arithmetic — overwrite per-turn overall_score
    # with the recomputed weighted sum.  Log when the LLM's value differed by > 0.25.
    for turn in result.get("turns", []):
        if isinstance(turn.get("scores"), dict):
            computed = recompute_turn_score(turn["scores"])
            if computed >= 0:
                reported = turn.get("overall_score")
                if (
                    isinstance(reported, (int, float))
                    and abs(computed - reported) > 0.25
                ):
                    print(
                        f"[WARN] {scenario_id} turn {turn.get('turn', '?')}: "
                        f"overwriting score {reported:.2f} → {computed:.2f}",
                        file=sys.stderr,
                    )
                turn["overall_score"] = round(computed, 2)
                # Recompute per-turn pass flag so trace files stay internally consistent
                t_correct = turn["scores"].get("correctness")
                turn["pass"] = bool(
                    isinstance(t_correct, (int, float))
                    and t_correct >= 4
                    and computed >= 6.0
                )

    # Recompute scenario-level overall_score as the mean of recomputed per-turn scores.
    # This ensures the scorecard's primary quality metric is fully deterministic.
    turn_scores = [
        t["overall_score"]
        for t in result.get("turns", [])
        if isinstance(t.get("overall_score"), (int, float))
    ]
    if turn_scores:
        result["overall_score"] = round(sum(turn_scores) / len(turn_scores), 2)
    elif result.get("turns"):
        # Turns exist but all have null overall_score (dimension scores missing).
        # Nullify the scenario score rather than silently propagating the LLM's value.
        # Turns read back after a timeout were never judged; no warning for those.
        if any(t.get("judged") is not False for t in result["turns"]):
            print(
                f"[WARN] {scenario_id} — all turn scores are null, setting overall_score=None",
                file=sys.stderr,
            )
        result["overall_score"] = None

    # Deterministic status re-derivation: apply rubric rules to recomputed scores.
    # Corrects both PASS→FAIL and FAIL→PASS; never touches infrastructure statuses
    # (BLOCKED_BY_ARCHITECTURE, TIMEOUT, etc.).
    # Design: status is based on the mean of per-turn scores (not any-failing-turn).
    # The scenario-level judge may legitimately PASS a scenario with one weak non-critical
    # turn; the runner respects that by using the aggregate mean rather than a strict
    # all-turns-pass rule.
    if result.get("status") == "PASS" and result.get("turns"):
        fail_reason = None
        for t in result["turns"]:
            t_correctness = t.get("scores", {}).get("correctness")
            if isinstance(t_correctness, (int, float)) and t_correctness < 4:
                fail_reason = (
                    f"turn {t.get('turn', '?')} correctness={t_correctness:.0f} < 4 "
                    "(rubric: FAIL if correctness < 4)"
                )
                break
        if fail_reason is None:
            sc = result.get("overall_score")
            if isinstance(sc, (int, float)) and sc < 6.0:
                fail_reason = (
                    f"overall_score={sc:.2f} < 6.0 (rubric: FAIL if score < 6.0)"
                )
        if fail_reason:
            print(
                f"[WARN] {scenario_id} — overriding LLM status PASS→FAIL: {fail_reason}",
                file=sys.stderr,
            )
            result["status"] = "FAIL"
    elif result.get("status") == "FAIL" and result.get("turns"):
        # Correct a false FAIL: if ALL turns are scored and every turn's correctness ≥ 4
        # and overall_score ≥ 6.0, the rubric says PASS.
        # Requiring full coverage prevents upgrading scenarios where some turns had no scores
        # (e.g. eval agent timed out before scoring them — those turns may be real failures).
        turns_with_correctness = [
            t
            for t in result["turns"]
            if isinstance(t.get("scores", {}).get("correctness"), (int, float))
        ]
        sc = result.get("overall_score")
        if (
            turns_with_correctness
            and len(turns_with_correctness) == len(result["turns"])
            and all(t["scores"]["correctness"] >= 4 for t in turns_with_correctness)
            and isinstance(sc, (int, float))
            and sc >= 6.0
        ):
            print(
                f"[WARN] {scenario_id} — overriding LLM status FAIL\u2192PASS: "
                f"all turns correctness\u22654, overall_score={sc:.2f}\u22656.0",
                file=sys.stderr,
            )
            result["status"] = "PASS"

    # Guard: BLOCKED_BY_ARCHITECTURE is intentionally NOT overridden to PASS.
    # But if the eval agent applied it when all turns clearly pass the rubric, warn —
    # this indicates a hallucinated architectural block that needs human review.
    elif result.get("status") == "BLOCKED_BY_ARCHITECTURE" and result.get("turns"):
        turns_with_correctness = [
            t
            for t in result["turns"]
            if isinstance(t.get("scores", {}).get("correctness"), (int, float))
        ]
        sc = result.get("overall_score")
        if (
            turns_with_correctness
            and len(turns_with_correctness) == len(result["turns"])
            and all(t["scores"]["correctness"] >= 4 for t in turns_with_correctness)
            and isinstance(sc, (int, float))
            and sc >= 6.0
        ):
            print(
                f"[WARN] {scenario_id} — status=BLOCKED_BY_ARCHITECTURE but all turns pass "
                f"rubric criteria (correctness\u22654, overall_score={sc:.2f}\u22656.0); "
                "verify this is a genuine architectural block and not an eval agent error",
                file=sys.stderr,
            )

    # After the re-derivation above, which would turn this FAIL back into a PASS.
    _stamp_last_run_status(result, scenario_data, backend_url)
    _stamp_provider_fault(result, scenario_data)

    # After overwrite, warn on turns where dimensions were missing (recompute returned -1)
    score_warnings = _validate_turn_scores(result)
    if score_warnings:
        result["score_warnings"] = score_warnings
        for w in score_warnings:
            print(f"[WARN] {scenario_id} score mismatch — {w}", file=sys.stderr)

    # Validate and aggregate per-turn performance data into scenario-level summary.
    # Performance data is informational — missing data is expected when using
    # non-Lemonade providers and does not affect pass/fail.
    _aggregate_performance(result, scenario_id)

    # Latency validation — flag excessive TTFT as a UX concern
    _MAX_TTFT_S = 30.0  # fail threshold for time-to-first-token
    perf_summary = result.get("performance_summary") or {}
    avg_ttft = perf_summary.get("avg_time_to_first_token")
    if isinstance(avg_ttft, (int, float)) and avg_ttft > _MAX_TTFT_S:
        result.setdefault("latency_warning", []).append(
            f"avg TTFT {avg_ttft:.1f}s exceeds {_MAX_TTFT_S}s threshold"
        )
        print(
            f"[WARN] {scenario_id} — slow TTFT: {avg_ttft:.1f}s "
            f"(threshold: {_MAX_TTFT_S}s)",
            file=sys.stderr,
        )

    # Write trace file. With --iterations every attempt gets its OWN trace:
    # writing them all to <sid>.json would leave only the last attempt on disk,
    # so a `flaky` verdict could never be investigated, and resume would reload
    # a single attempt in place of the summarized result and silently change the
    # scorecard. The summarized <sid>.json is written by the caller.
    traces_dir = run_dir / "traces"
    traces_dir.mkdir(exist_ok=True)
    if attempt is not None:
        trace_path = traces_dir / f"{scenario_id}.attempt{attempt}.json"
    else:
        trace_path = traces_dir / f"{scenario_id}.json"
    trace_path.write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Print final [DONE] line here — AFTER all score/status overrides — so the
    # displayed status always reflects the fully-corrected result, not the raw
    # LLM output which may still show the pre-override status.
    elapsed_final = result.get("elapsed_s", 0)
    score_final = result.get("overall_score")
    score_str_final = (
        f"{score_final:.1f}" if isinstance(score_final, (int, float)) else "n/a"
    )
    print(
        f"[DONE] {scenario_id} — {result.get('status')} {score_str_final}/10 ({elapsed_final:.0f}s)"
    )

    return result


def aggregate_scorecard(
    results, run_id, run_dir, config, filename_prefix="scorecard", stopped=None
):
    """Build scorecard.json + summary.md from all scenario results.

    *stopped* describes a run cut short by a Claude outage; it is recorded as
    the scorecard's ``stopped`` block and leads the summary.
    """
    from gaia.eval.scorecard import build_scorecard, write_summary_md

    scorecard = build_scorecard(run_id, results, config)
    if stopped is not None:
        scorecard["stopped"] = stopped
        if stopped.get("partial"):
            scorecard["partial"] = stopped["partial"]
    scorecard_path = run_dir / f"{filename_prefix}.json"
    scorecard_path.write_text(
        json.dumps(scorecard, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Derive summary stem robustly: replace first occurrence of "scorecard" with "summary",
    # or append "_summary" if the prefix does not contain "scorecard".
    if "scorecard" in filename_prefix:
        idx = filename_prefix.index("scorecard")
        summary_stem = (
            filename_prefix[:idx]
            + "summary"
            + filename_prefix[idx + len("scorecard") :]
        )
    else:
        summary_stem = f"{filename_prefix}_summary"
    summary_path = run_dir / f"{summary_stem}.md"
    summary_path.write_text(write_summary_md(scorecard), encoding="utf-8")

    return scorecard


# ---------------------------------------------------------------------------
# Fixer prompt template — used by --fix mode to invoke Claude Code for
# automated repair of failing eval scenarios.
# ---------------------------------------------------------------------------
FIXER_PROMPT = """You are the GAIA Agent Fixer. Read the eval scorecard and fix failing scenarios.

## INPUT
- Scorecard: {scorecard_path}
- Summary: {summary_path}

## RULES
1. Fix ARCHITECTURE issues first (in _chat_helpers.py, agent.py base classes)
   - these unblock BLOCKED_BY_ARCHITECTURE scenarios
2. Then fix PROMPT issues (in agent.py system prompt, tool descriptions)
   - these fix FAILED scenarios
3. Make minimal, targeted changes -- do NOT rewrite entire files
4. Do NOT commit changes -- leave for human review
5. Write a fix log to {fix_log_path}:
   [{{"file": "...", "change": "...", "targets_scenario": "...", "rationale": "..."}}]

## PRIORITY ORDER
Fix failures in this order:
1. Critical severity first
2. Architecture fixes before prompt fixes
3. Failures that affect multiple scenarios before single-scenario fixes

## FAILED SCENARIOS
{failed_scenarios}
"""


def require_clean_tree_for_fix() -> None:
    """Refuse ``--fix`` unless the checkout has no uncommitted tracked changes.

    The fixer edits this checkout with permissions disabled; only a clean
    starting tree leaves ``git diff`` as an exact record of what it changed.
    """
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(REPO_ROOT),
                "status",
                "--porcelain",
                "--untracked-files=no",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(
            f"--fix could not check the git state of {REPO_ROOT}: {e}. "
            "It edits the checkout, so it needs git on PATH to confirm the tree "
            "is clean."
        ) from e
    if proc.returncode != 0:
        raise RuntimeError(
            f"--fix needs a git checkout of GAIA, but {REPO_ROOT} is not one "
            f"(git: {(proc.stderr or proc.stdout).strip()[:300]}). Run it from a "
            "source checkout (`git clone https://github.com/amd/gaia`)."
        )
    dirty = [line for line in proc.stdout.splitlines() if line.strip()]
    if dirty:
        shown = "\n  ".join(dirty[:10])
        more = f"\n  ... and {len(dirty) - 10} more" if len(dirty) > 10 else ""
        raise RuntimeError(
            f"--fix refuses to start: {REPO_ROOT} has {len(dirty)} uncommitted "
            f"change(s), and the fixer edits this tree with permissions "
            f"disabled:\n  {shown}{more}\n"
            "Commit them or move them to a branch first, or run --fix from a "
            "separate worktree (`git worktree add <path>`), so `git diff` shows "
            "exactly what the fixer changed."
        )


def _fix_iteration_failure(fix_result: dict) -> Optional[str]:
    """Why a fixer iteration did not complete, or ``None`` when it did."""
    if fix_result.get("error"):
        return str(fix_result["error"])
    code = fix_result.get("fixer_exit_code")
    if code not in (0, None):
        return f"the fixer exited {code}"
    return None


def run_fix_iteration(scorecard, run_dir, iteration):
    """Invoke Claude Code to fix failing scenarios. Returns fix log entry."""
    # Load fixer prompt from file if available, fall back to inline FIXER_PROMPT
    fixer_prompt_path = EVAL_DIR / "prompts" / "fixer.md"
    fixer_template = (
        fixer_prompt_path.read_text(encoding="utf-8")
        if fixer_prompt_path.exists()
        else FIXER_PROMPT
    )

    scorecard_path = run_dir / "scorecard.json"
    summary_path = run_dir / "summary.md"
    fix_log_path = run_dir / "fix_log.json"

    failed = [s for s in scorecard["scenarios"] if s.get("status") != "PASS"]
    failed_summary = json.dumps(
        [
            {
                "scenario_id": s.get("scenario_id", "unknown"),
                "status": s.get("status", "UNKNOWN"),
                "overall_score": s.get("overall_score", 0),
                "root_cause": s.get("root_cause", ""),
                "recommended_fix": s.get("recommended_fix", ""),
            }
            for s in failed
        ],
        indent=2,
    )

    # Use str.replace instead of .format() to avoid KeyError when fixer.md
    # contains curly braces in code blocks or JSON examples.
    prompt = (
        fixer_template.replace(
            "{scorecard_path}", str(scorecard_path).replace("\\", "/")
        )
        .replace("{summary_path}", str(summary_path).replace("\\", "/"))
        .replace("{fix_log_path}", str(fix_log_path).replace("\\", "/"))
        .replace("{failed_scenarios}", failed_summary)
    )

    claude_cmd = shutil.which("claude") or "claude"
    cmd = [claude_cmd, "-p", prompt, "--dangerously-skip-permissions"]

    assert_provider_permitted("the Claude Code CLI")
    print(f"[FIX] Invoking Claude Code fixer (iteration {iteration})...")
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            cwd=str(REPO_ROOT),
            check=False,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        print(f"[FIX] Claude Code fixer completed (exit={proc.returncode})")

        # Load fix_log if written by the fixer
        if fix_log_path.exists():
            try:
                fix_log = json.loads(fix_log_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, ValueError):
                fix_log = [{"note": "fix_log.json exists but is not valid JSON"}]
        else:
            fix_log = [
                {"note": "No fix_log.json written by fixer", "output": output[:500]}
            ]

        return {
            "iteration": iteration,
            "fixer_exit_code": proc.returncode,
            "fixes": fix_log,
            "fixer_output_preview": output[:1000],
        }
    except subprocess.TimeoutExpired:
        print("[FIX] Fixer timed out after 600s", file=sys.stderr)
        return {
            "iteration": iteration,
            "error": "Fixer timed out after 600s",
            "fixes": [],
        }
    except Exception as e:
        print(f"[FIX] Fixer error: {e}", file=sys.stderr)
        return {"iteration": iteration, "error": str(e), "fixes": []}


def _write_fix_history(run_dir, fix_history) -> None:
    (run_dir / "fix_history.json").write_text(
        json.dumps(fix_history, indent=2, ensure_ascii=False), encoding="utf-8"
    )


#: Committed next to a baseline's scorecards; names what produced them.
BASELINE_META = "meta.json"


def fixture_provenance() -> dict:
    """Which fixtures a run measured and where it served them from.

    Raises:
        ValueError: ``GAIA_EVAL_ROOT`` or ``GAIA_EVAL_FIXTURE_PORT`` is malformed,
            or ``GAIA_EVAL_CORPUS_DIR`` exposes the expected answers.
    """
    root, port = fixture_env_from_env()
    corpus = agent_corpus_from_env()
    return {
        "fingerprint": fixture_fingerprint(REPO_ROOT),
        "root": str(root) if root is not None else SCENARIO_ROOT,
        "port": port if port is not None else SCENARIO_PORT,
        # None: the agent was given the checkout's corpus, manifest included.
        "agent_corpus": str(corpus) if corpus is not None else None,
    }


def lemonade_provenance() -> dict:
    """The Lemonade build the agent ran on, as its ``/health`` reports it."""
    from gaia.llm.lemonade_client import LemonadeClient, lemonade_server_version

    client = LemonadeClient(verbose=False, keep_alive=True)
    return {
        "base_url": client.base_url,
        # None when /health does not answer or names no version; compare says so.
        "version": lemonade_server_version(client),
    }


def measurement_warnings(baseline: dict, current: dict) -> list:
    """Why two scorecards with the same scenarios may not have measured alike.

    Different fixtures or a different Lemonade build can move a score with no
    change to the agent, so ``--compare`` prints these before and after its
    verdict. A side that predates the field contributes nothing.
    """
    warnings = []
    configs = [(c.get("config") or {}) for c in (baseline, current)]
    prints = [(c.get("fixtures") or {}).get("fingerprint") or {} for c in configs]
    if prints[0].get("combined") and prints[1].get("combined"):
        for part, label in (
            ("fixtures", "tests/fixtures/gaia"),
            ("scenarios", "eval/scenarios"),
        ):
            if prints[0].get(part) != prints[1].get(part):
                warnings.append(
                    f"{label} differs between the runs (fingerprint "
                    f"{str(prints[0].get(part))[:12]} vs "
                    f"{str(prints[1].get(part))[:12]}), so a flip may come from "
                    "the fixtures, not the agent"
                )
    builds = [(c.get("lemonade") or {}).get("version") for c in configs]
    if all(c.get("lemonade") for c in configs) and builds[0] != builds[1]:
        warnings.append(
            f"the runs used different Lemonade builds ({builds[0] or 'unknown'} "
            f"vs {builds[1] or 'unknown'})"
        )
    return warnings


class ScorecardMismatchError(ValueError):
    """Two scorecards measured different things, so diffing them means nothing."""


class HarnessMismatchError(ScorecardMismatchError):
    """Only the harness differs, so the two runs measured different programs.

    Carries both labels so a caller that reports instead of failing (the
    dispatched flagship eval) can name the mismatch without re-reading the
    scorecards. Still a :class:`ScorecardMismatchError`, so the CLI keeps
    refusing with exit 3 and nothing is ever diffed across harnesses.
    """

    def __init__(self, message, *, baseline_harness, current_harness):
        super().__init__(message)
        self.baseline_harness = baseline_harness
        self.current_harness = current_harness


#: What a scorecard without a ``harness`` ran: every run before harnesses were
#: recorded, and every committed baseline, used the default (Python) harness.
DEFAULT_RUN_HARNESS = "gaiapy"
#: Recorded when the backend couldn't say; never comparable with anything.
UNKNOWN_HARNESS = "unknown"


def backend_harness(backend_url: str) -> str:
    """The harness the backend runs as the GAIA agent (``flagship_agent``).

    ``UNKNOWN_HARNESS`` when the backend can't be asked, which makes the
    scorecard refuse every comparison rather than pass as the default harness.
    """
    import urllib.error
    import urllib.request

    try:
        req = urllib.request.Request(
            f"{backend_url}/api/settings", headers=auth_headers()
        )
        with urlopen(req, timeout=5) as r:
            value = json.loads(r.read().decode("utf-8")).get("flagship_agent")
    except (UITokenError, urllib.error.URLError, OSError, ValueError) as e:
        logger.warning(
            "Could not read which harness %s runs (%s); the scorecard records "
            "it as %r and won't compare with any baseline.",
            backend_url,
            e,
            UNKNOWN_HARNESS,
        )
        return UNKNOWN_HARNESS
    return value if isinstance(value, str) and value else UNKNOWN_HARNESS


def baseline_identity(baseline_path, baseline: dict) -> dict:
    """What a baseline was measured with: agent model, driver model, and source.

    A committed baseline directory carries ``meta.json`` (``model`` is the local
    model the agent ran, ``eval_model`` the Claude model that drove and judged),
    and it outranks the scorecard, which older runs wrote without an agent
    model. A loose scorecard answers from its own ``config``.
    """
    meta_path = Path(baseline_path).parent / BASELINE_META
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ScorecardMismatchError(
                f"{meta_path} is not valid JSON ({e}), so the model the baseline "
                "was captured under is unknown. Fix the file before comparing."
            ) from e
        if isinstance(meta, dict) and ("model" in meta or "eval_model" in meta):
            return {
                "agent_model": meta.get("model"),
                "eval_model": meta.get("eval_model"),
                "harness": meta.get("harness") or DEFAULT_RUN_HARNESS,
                "source": str(meta_path),
            }
    config = baseline.get("config") or {}
    return {
        "agent_model": config.get("agent_model"),
        "eval_model": config.get("model"),
        "harness": config.get("harness") or DEFAULT_RUN_HARNESS,
        "source": str(baseline_path),
    }


def check_comparable(baseline_path, baseline: dict, current: dict) -> None:
    """Refuse to diff two scorecards measured with different models.

    The scenario ids match whatever produced them, so without this a Gemma run
    diffed against a Qwen baseline, or a run driven by a different Claude
    model, reads as a clean list of regressions and improvements. Raises
    :class:`ScorecardMismatchError`; an axis the baseline does not record is
    not checked, because there is nothing to hold the run to.
    """
    want = baseline_identity(baseline_path, baseline)
    config = current.get("config") or {}
    checks = (
        (
            "agent_model",
            "agent model",
            want["agent_model"],
            config.get("agent_model"),
            "Run the eval with --agent-model set to the baseline's model, on a "
            "GAIA home whose default_model is that model.",
        ),
        (
            "eval_model",
            "eval model (the Claude driver and judge)",
            want["eval_model"],
            config.get("model"),
            "Re-run with --model set to the baseline's eval model.",
        ),
        (
            "harness",
            "harness (the program that answered as GAIA)",
            want["harness"],
            config.get("harness") or DEFAULT_RUN_HARNESS,
            "Run the eval with the backend's flagship_agent set to the baseline's "
            "harness (util/run_eval_lane.py --harness), or compare against that "
            "harness's own baseline.",
        ),
    )
    problems = []
    for axis, what, expected, actual, remedy in checks:
        if not expected or expected == actual:
            continue
        if not actual:
            problems.append(
                (
                    axis,
                    f"the baseline's {what} is '{expected}', and the current scorecard "
                    f"does not record which {what} it ran. {remedy}",
                )
            )
        elif axis == "harness" and actual == UNKNOWN_HARNESS:
            problems.append(
                (
                    axis,
                    f"the baseline's {what} is '{expected}' but the current run "
                    f"recorded '{actual}' (the harness its backend runs could not "
                    f"be read when the scorecard was written; the eval log names "
                    f"the cause). {remedy}",
                )
            )
        else:
            problems.append(
                (
                    axis,
                    f"the baseline's {what} is '{expected}' but the current run used "
                    f"'{actual}'. {remedy}",
                )
            )
    if problems:
        message = (
            f"Not comparable with the baseline ({want['source']}): "
            + " Also, ".join(text for _axis, text in problems)
            + " To measure a different model, capture a baseline for it from a "
            "real run and compare against that instead."
        )
        if len(problems) == 1 and problems[0][0] == "harness":
            raise HarnessMismatchError(
                message,
                baseline_harness=want["harness"],
                current_harness=config.get("harness") or DEFAULT_RUN_HARNESS,
            )
        raise ScorecardMismatchError(message)


def harness_only_mismatch(baseline_path, current_path):
    """``(baseline_harness, current_harness)`` if only the harness refuses the diff.

    ``None`` when the scorecards are comparable, or when any other axis (agent
    model, eval model, a corrupt baseline meta) also refuses it. An unread
    harness (``UNKNOWN_HARNESS``) also returns ``None``: the workflow pins the
    harness before the eval runs, so a scorecard that could not name its
    harness is a broken measurement, not a chosen different harness, and must
    stay on the fatal path. The flagship workflow uses this to report a
    dispatched run's known harness mismatch plainly and publish its own
    scorecard instead of failing it as a regression, while every other refusal
    keeps failing loudly. The diff itself is never run:
    :func:`check_comparable` has already refused it.
    """
    baseline = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    current = json.loads(Path(current_path).read_text(encoding="utf-8"))
    try:
        check_comparable(baseline_path, baseline, current)
    except HarnessMismatchError as e:
        if e.current_harness == UNKNOWN_HARNESS:
            return None
        return (e.baseline_harness, e.current_harness)
    except ScorecardMismatchError:
        return None
    return None


def _summary_over(results):
    """The scorecard summary for a subset of results, by the scorecard's own rules."""
    from gaia.eval.scorecard import build_scorecard

    return build_scorecard("subset", results, {})["summary"]


def compare_scorecards(baseline_path, current_path, require_same_setup=False):
    """Compare two scorecard.json files and print a regression/improvement report.

    Args:
        baseline_path: Path to the baseline scorecard.json (str or Path)
        current_path:  Path to the current/new scorecard.json (str or Path)
        require_same_setup: Refuse, instead of warn, when the fixtures or the
            Lemonade build differ (:func:`measurement_warnings`).

    Returns:
        dict with keys: improved, regressed, unchanged, only_in_baseline, only_in_current

    Raises:
        ScorecardMismatchError: the two were measured with a different agent
            model or eval model (see :func:`check_comparable`), or with
            *require_same_setup*, on different fixtures or Lemonade builds.
    """
    baseline_path = Path(baseline_path)
    current_path = Path(current_path)

    if not baseline_path.exists():
        raise FileNotFoundError(f"Baseline scorecard not found: {baseline_path}")
    if not current_path.exists():
        raise FileNotFoundError(f"Current scorecard not found: {current_path}")

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    current = json.loads(current_path.read_text(encoding="utf-8"))

    check_comparable(baseline_path, baseline, current)
    set_warnings = scenario_set_warnings(baseline, current)
    setup_warnings = measurement_warnings(baseline, current)
    if require_same_setup and setup_warnings:
        raise ScorecardMismatchError(
            f"Not comparable with the baseline ({baseline_path}): "
            + "; ".join(setup_warnings)
            + ". Re-run on the baseline's fixtures and Lemonade build, or drop "
            "--require-same-fixtures to diff anyway with these flagged."
        )
    for warning in setup_warnings:
        print(f"[WARN] Different setup: {warning}.", file=sys.stderr)

    # Build per-scenario maps
    def scenario_map(sc):
        result = {}
        for s in sc.get("scenarios", []):
            sid = s.get("scenario_id")
            if sid is None:
                print(
                    "[WARN] compare_scorecards: result missing 'scenario_id', skipping",
                    file=sys.stderr,
                )
                continue
            result[sid] = s
        return result

    base_map = scenario_map(baseline)
    curr_map = scenario_map(current)

    # A targeted run (`--scenario`) is judged on the scenarios it was asked to
    # run. The baseline's others were never selected, so they are "not run",
    # not "removed", and the summary rows must not mix the two sets.
    selection = (current.get("config") or {}).get("scenario_filter")
    not_run = []
    if selection:
        selected = set(selection)
        not_run = sorted(sid for sid in base_map if sid not in selected)
        base_map = {sid: s for sid, s in base_map.items() if sid in selected}
        baseline = dict(baseline, summary=_summary_over(list(base_map.values())))

    all_ids = sorted(set(base_map) | set(curr_map))

    improved = []
    regressed = []
    score_regressed = []
    time_regressed = []
    unchanged = []
    only_in_baseline = []
    only_in_current = []
    # corpus_changed: one side was skipped (a corpus document or a required model
    # was absent) — availability changed, not a quality regression or improvement.
    # Reported separately to avoid noise.
    corpus_changed = []
    # unmeasured: the CURRENT run has a _NO_MEASUREMENT_STATUSES status — the
    # harness never produced a score, so there is nothing to compare.  Excluded
    # from the verdict and reported separately; the CI integrity gate
    # (gaia.eval.integrity_gate) is what blocks on a run that measured nothing.
    unmeasured = []

    for sid in all_ids:
        if sid in base_map and sid not in curr_map:
            only_in_baseline.append(sid)
            continue
        if sid not in base_map and sid in curr_map:
            only_in_current.append(sid)
            continue

        b = base_map[sid]
        c = curr_map[sid]
        b_skipped = b.get("status") in SKIPPED_STATUSES
        c_skipped = c.get("status") in SKIPPED_STATUSES
        # Current side only. A baseline that never measured and a current run
        # that did is strictly more information than before, and cannot produce a
        # false regression: an unmeasured scenario scores 0, so every delta out of
        # it is non-negative. Treating it as unmeasured would only discard the
        # improvement.
        c_unmeasured = c.get("status") in _NO_MEASUREMENT_STATUSES
        b_pass = b.get("status") == "PASS"
        c_pass = c.get("status") == "PASS"
        b_score = (
            b.get("overall_score")
            if isinstance(b.get("overall_score"), (int, float))
            else 0
        )
        c_score = (
            c.get("overall_score")
            if isinstance(c.get("overall_score"), (int, float))
            else 0
        )
        delta = c_score - b_score

        entry = {
            "scenario_id": sid,
            "baseline_status": b.get("status"),
            "current_status": c.get("status"),
            "baseline_score": b_score,
            "current_score": c_score,
            "delta": delta,
        }

        # Check for time regressions: compare per-scenario elapsed seconds
        b_elapsed = b.get("elapsed_s") or 0
        c_elapsed = c.get("elapsed_s") or 0
        time_regress = False
        if isinstance(b_elapsed, (int, float)) and b_elapsed > 0:
            if isinstance(c_elapsed, (int, float)) and c_elapsed > (b_elapsed * 2):
                time_regress = True
        if time_regress:
            entry["baseline_elapsed_s"] = round(float(b_elapsed), 2)
            entry["current_elapsed_s"] = round(float(c_elapsed), 2)
            entry["time_regressed"] = True

        # Corpus availability change — not a quality signal
        if b_skipped or c_skipped:
            corpus_changed.append(entry)
            continue
        # This run produced no measurement — nothing to compare, including the
        # wall clock.
        if c_unmeasured:
            unmeasured.append(entry)
            continue
        # Slowness is a label on top of the status verdict, never a substitute
        # for it — a PASS→FAIL that also ran long must still count as regressed.
        if entry.get("time_regressed"):
            time_regressed.append(entry)
        if not b_pass and c_pass:
            improved.append(entry)
        elif b_pass and not c_pass:
            regressed.append(entry)
        elif b_pass and c_pass and delta <= -_SCORE_REGRESSION_THRESHOLD:
            # Still passing but significant score drop — flag separately
            score_regressed.append(entry)
        elif not b_pass and not c_pass and delta <= -_SCORE_REGRESSION_THRESHOLD:
            # Both failing but quality dropped significantly — flag separately
            score_regressed.append(entry)
        else:
            unchanged.append(entry)

    # ---- Print report ----
    b_summary = baseline.get("summary", {})
    c_summary = current.get("summary", {})

    print(f"\n{'='*70}")
    print("SCORECARD COMPARISON")
    print(f"  Baseline : {baseline_path}")
    print(f"  Current  : {current_path}")
    if selection:
        print(
            f"  TARGETED : {len(selection)} selected scenario(s); baseline rows "
            f"below cover only those. {len(not_run)} baseline scenario(s) were "
            "not run and are not judged."
        )
    print(f"{'='*70}")

    # Summary row
    b_rate = b_summary.get("pass_rate", 0) * 100
    c_rate = c_summary.get("pass_rate", 0) * 100
    b_judged = b_summary.get("judged_pass_rate", 0) * 100
    c_judged = c_summary.get("judged_pass_rate", 0) * 100
    b_avg = b_summary.get("avg_score", 0)
    c_avg = c_summary.get("avg_score", 0)
    print(f"\n{'METRIC':<30} {'BASELINE':>10} {'CURRENT':>10} {'DELTA':>10}")
    print("-" * 62)
    print(
        f"{'Pass rate (all)':<30} {b_rate:>9.0f}% {c_rate:>9.0f}% {c_rate - b_rate:>+9.0f}%"
    )
    print(
        f"{'Pass rate (judged)':<30} {b_judged:>9.0f}% {c_judged:>9.0f}% {c_judged - b_judged:>+9.0f}%"
    )
    print(f"{'Avg score':<30} {b_avg:>10.1f} {c_avg:>10.1f} {c_avg - b_avg:>+10.1f}")
    print(
        f"{'Scenarios':<30} {b_summary.get('total_scenarios', 0):>10} {c_summary.get('total_scenarios', 0):>10}"
    )

    if improved:
        print(f"\n[+] IMPROVED ({len(improved)} scenario(s)) — FAIL → PASS:")
        for e in improved:
            print(
                f"    {e['scenario_id']:<40} {e['baseline_score']:.1f} → {e['current_score']:.1f} ({e['delta']:+.1f})"
            )

    if regressed:
        print(f"\n[!] REGRESSED ({len(regressed)} scenario(s)) — PASS → FAIL:")
        for e in regressed:
            print(
                f"    {e['scenario_id']:<40} {e['baseline_score']:.1f} → {e['current_score']:.1f} ({e['delta']:+.1f})"
            )

    if score_regressed:
        print(
            f"\n[~] SCORE REGRESSION ({len(score_regressed)} scenario(s)) — PASS but score drop ≥{_SCORE_REGRESSION_THRESHOLD}:"
        )
        for e in score_regressed:
            print(
                f"    {e['scenario_id']:<40} {e['baseline_score']:.1f} → {e['current_score']:.1f} ({e['delta']:+.1f})"
            )

    if time_regressed:
        print(
            f"\n[~] TIME REGRESSION ({len(time_regressed)} scenario(s)) — elapsed > 2x baseline:"
        )
        for e in time_regressed:
            print(
                f"    {e['scenario_id']:<40} {e.get('baseline_elapsed_s', 0):.1f}s → {e.get('current_elapsed_s', 0):.1f}s"
            )

    if unchanged:
        # Split into score-changed vs truly same
        score_changed = [e for e in unchanged if abs(e["delta"]) >= 0.1]
        truly_same = [e for e in unchanged if abs(e["delta"]) < 0.1]
        if score_changed:
            print(
                f"\n[~] SCORE CHANGED, STATUS SAME ({len(score_changed)} scenario(s)):"
            )
            for e in score_changed:
                print(
                    f"    {e['scenario_id']:<40} {e['baseline_status']:<5} {e['baseline_score']:.1f} → {e['current_score']:.1f} ({e['delta']:+.1f})"
                )
        if truly_same:
            print(f"\n[=] UNCHANGED ({len(truly_same)} scenario(s)):")
            for e in truly_same:
                print(
                    f"    {e['scenario_id']:<40} {e['baseline_status']:<5} {e['baseline_score']:.1f}"
                )

    if only_in_baseline:
        print(
            f"\n[-] ONLY IN BASELINE ({len(only_in_baseline)} scenario(s)) — removed or renamed:"
        )
        for sid in only_in_baseline:
            print(f"    {sid}")

    if only_in_current:
        print(
            f"\n[+] ONLY IN CURRENT ({len(only_in_current)} scenario(s)) — new scenarios:"
        )
        for sid in only_in_current:
            print(f"    {sid}")

    if not_run:
        print(
            f"\n[ ] NOT RUN ({len(not_run)} scenario(s)) — not selected in this "
            "targeted run; no verdict either way:"
        )
        for sid in not_run:
            print(f"    {sid}")

    if corpus_changed:
        print(
            f"\n[~] AVAILABILITY CHANGED ({len(corpus_changed)} scenario(s)) — "
            "skipped in one run (corpus document or required model absent); "
            "not a quality signal:"
        )
        for e in corpus_changed:
            print(
                f"    {e['scenario_id']:<40} {e['baseline_status']} → {e['current_status']}"
            )

    if unmeasured:
        print(
            f"\n[?] NOT MEASURED ({len(unmeasured)} scenario(s)) — the harness produced "
            "no score in this run; EXCLUDED from the verdict below:"
        )
        for e in unmeasured:
            print(
                f"    {e['scenario_id']:<40} {e['baseline_status']} → {e['current_status']}"
            )

    partial = current.get("partial") or {}
    print(f"\n{'='*70}")
    for warning in set_warnings:
        print(f"[WARN] Different questions: {warning}.")
    for warning in setup_warnings:
        print(f"[WARN] Different setup: {warning}.")
    if partial:
        # The run stopped part-way; its NOT_RUN scenarios are excluded above,
        # so whatever follows describes only the part that ran.
        print(f"[INCOMPLETE] {partial.get('summary')}.")
    if unmeasured:
        # Loud on purpose: this verdict is silent about these scenarios, and a
        # clean verdict over an incomplete run is the one way this comparison can
        # mislead. Blocking on it belongs to the integrity gate, not here.
        print(
            f"[WARN] {len(unmeasured)} scenario(s) produced NO measurement and are "
            "excluded below — a clean verdict does NOT mean they passed."
        )
    if regressed:
        print(f"[WARN] {len(regressed)} regression(s) detected!")
    if score_regressed:
        print(
            f"[WARN] {len(score_regressed)} score regression(s) detected (still passing but score dropped ≥{_SCORE_REGRESSION_THRESHOLD})!"
        )
    if time_regressed:
        print(
            f"[WARN] {len(time_regressed)} time regression(s) detected (elapsed time > 2x baseline)!"
        )
    # An [OK] over an incomplete run is the misleading line; the WARN above says
    # what is missing, so do not follow it with a clean bill of health.
    if not regressed and not score_regressed and not unmeasured and not partial:
        if improved:
            print(
                f"[OK]   Net improvement: {len(improved)} scenario(s) fixed, 0 regressions."
            )
        else:
            print("[OK]   No status changes between runs.")
    print(f"{'='*70}\n")

    return {
        "improved": improved,
        "regressed": regressed,
        "score_regressed": score_regressed,
        "time_regressed": time_regressed,
        "unchanged": unchanged,
        "only_in_baseline": only_in_baseline,
        "only_in_current": only_in_current,
        "corpus_changed": corpus_changed,
        "unmeasured": unmeasured,
        "not_run": not_run,
        "incomplete": partial or None,
        "scenario_set_warnings": set_warnings,
        "measurement_warnings": setup_warnings,
    }


class AgentEvalRunner:
    def __init__(
        self,
        backend_url=DEFAULT_BACKEND,
        model=DEFAULT_MODEL,
        budget_per_scenario=DEFAULT_BUDGET,
        timeout_per_scenario=DEFAULT_TIMEOUT,
        results_dir=None,
        extra_scenario_dirs=None,
        extra_corpus_dirs=None,
        tags=None,
        exclude_tags=None,
        output_format=None,
        # Not None: _stamp_agent_provenance skips a scenario that requested no
        # agent, so a null default would silently disarm the provenance check.
        agent_type=DEFAULT_AGENT_TYPE,
        iterations=1,
        agent_model=None,
    ):
        self.backend_url = backend_url
        self.model = model
        self.budget = budget_per_scenario
        self.timeout = timeout_per_scenario
        self.results_dir = Path(results_dir) if results_dir else RESULTS_DIR
        self.extra_scenario_dirs = extra_scenario_dirs or []
        self.extra_corpus_dirs = extra_corpus_dirs or []
        # Claude account switches made by the current _execute call (labels only).
        self._account_switches = []
        self.tags = tags or []
        self.exclude_tags = exclude_tags or []
        if iterations is None:
            iterations = 1
        if int(iterations) < 1:
            raise ValueError(f"iterations must be >= 1, got {iterations!r}")
        self.iterations = int(iterations)
        self.output_format = output_format
        self.agent_type = agent_type
        # The local model the agent must run; None records what it ran instead.
        self.agent_model = agent_model
        self._commit = None

    def _print_summary(self, scorecard, run_id, run_dir):
        """Print a one-block eval summary to stdout."""
        summary = scorecard.get("summary", {})
        total = summary.get("total_scenarios", 0)
        passed = summary.get("passed", 0)
        print(f"\n{'='*60}")
        print(f"RUN: {run_id}")
        print(
            f"Results: {passed}/{total} passed ({summary.get('pass_rate', 0)*100:.0f}% all, "
            f"{summary.get('judged_pass_rate', 0)*100:.0f}% judged)"
        )
        print(f"Avg score: {summary.get('avg_score', 0):.1f}/10")
        if summary.get("not_run"):
            print(f"Not run: {summary['not_run']} (Claude unavailable; resume the run)")
        usage = scorecard.get("claude_usage") or {}
        if usage.get("scenarios_with_usage"):
            print(f"Claude: {describe(usage['total'])}")
        print(f"Output: {run_dir}")
        print(f"{'='*60}")

    def run(
        self,
        scenario_id=None,
        category=None,
        audit_only=False,
        fix_mode=False,
        max_fix_iterations=3,
        target_pass_rate=0.90,
        keep_sessions=False,
        resume_dir=None,
        resume_model=None,
        resume_agent_type=None,
    ):
        """Run eval scenarios. Returns scorecard dict.

        *resume_dir* finishes an earlier run in place instead: only its
        scenarios that never produced a result (``NOT_RUN``, or stopped by a
        Claude outage) run, under the run's own model and agent, and the
        merged scorecard replaces the old one. *resume_model* and
        *resume_agent_type*, when given, must match what the run used.

        When fix_mode=True, after the initial eval run the runner will:
          B) invoke Claude Code to fix failing scenarios
          C) re-run only previously-failed scenarios
          D) compare before/after and report improvements/regressions
        repeating B-D up to max_fix_iterations or until target_pass_rate is met.

        Holds the machine-wide eval lock for the lifetime of the run
        (audit-only mode skips it — no model is driven there); see
        :mod:`gaia.eval.eval_lock`.
        """

        from gaia.agents.base.model_features import tier_override

        forced, from_env = tier_override()
        if forced and not from_env:
            # The baselines were captured with each model on its own tier.
            print(
                f"[WARN] Developer settings force the '{forced}' tool set on every "
                "model, so this scorecard will not compare with the committed "
                "baseline. Set Tools for small models back to Follow the model "
                "(Settings > Advanced) to score the shipped behaviour."
            )

        checkout_error = eval_checkout_error()
        if checkout_error:
            print(f"[ERROR] {checkout_error}", file=sys.stderr)
            sys.exit(1)

        if audit_only:
            from gaia.eval.audit import run_audit

            result = run_audit()
            print(json.dumps(result, indent=2))
            return result

        if fix_mode and resume_dir is None:
            require_clean_tree_for_fix()

        with exclusive_eval("gaia eval agent"):
            if resume_dir is not None:
                return self._resume_locked(
                    Path(resume_dir),
                    keep_sessions=keep_sessions,
                    model=resume_model,
                    agent_type=resume_agent_type,
                )
            return self._run_locked(
                scenario_id=scenario_id,
                category=category,
                fix_mode=fix_mode,
                max_fix_iterations=max_fix_iterations,
                target_pass_rate=target_pass_rate,
                keep_sessions=keep_sessions,
            )

    def _record_skip(self, scenario_data, status, reason, run_dir, results):
        """Record a scenario the runner could not start on this machine."""
        sid = scenario_data["id"]
        print(f"[SKIP] {sid} — {reason}")
        result = {
            "scenario_id": sid,
            "category": scenario_data.get("category", "unknown"),
            "agent_type_requested": self.agent_type,
            "agent_type_observed": None,
            "status": status,
            "skip_reason": reason,
            "overall_score": None,
            "turns": [],
            "elapsed_s": 0.0,
            "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
        }
        _stamp_run_info(result, self._commit)
        _write_trace(run_dir, result)
        results.append(result)

    def _not_run(self, scenario_data, outage, run_dir):
        """A scenario never started because Claude was unavailable."""
        result = {
            "scenario_id": scenario_data["id"],
            "category": scenario_data.get("category", "unknown"),
            "agent_type_requested": self.agent_type,
            "agent_type_observed": None,
            "status": NOT_RUN,
            "not_run_reason": outage["kind"],
            "overall_score": None,
            "turns": [],
            "error": (
                f"Not run: {HEADLINES[outage['kind']]} before this "
                "scenario started. Resume the run to measure it."
            ),
            "elapsed_s": 0.0,
            "cost_estimate": {"turns": 0, "estimated_usd": 0.0},
        }
        _write_trace(run_dir, result)
        return result

    def _preflight(self, scenarios):
        errors = preflight_check(self.backend_url, scenarios=scenarios)
        if errors:
            print("[ERROR] Pre-flight check failed:", file=sys.stderr)
            for e in errors:
                print(f"  - {e}", file=sys.stderr)
            sys.exit(1)

    def _attempts(self, scenario_path, scenario_data, run_dir, timeout, keep_sessions):
        """Run one scenario ``self.iterations`` times; stops early on an outage."""
        sid = scenario_data["id"]
        # Repeat the scenario N times so a flaky result is distinguishable
        # from a hard failure — at N=1 they are indistinguishable.
        attempts = []
        for attempt_idx in range(1, self.iterations + 1):
            if self.iterations > 1:
                print(
                    f"[RUN] {sid} — iteration {attempt_idx}/{self.iterations}",
                    flush=True,
                )
            attempts.append(
                run_scripted_scenario(
                    scenario_path,
                    scenario_data,
                    run_dir,
                    self.backend_url,
                    self.model,
                    self.budget,
                    timeout,
                    keep_sessions=keep_sessions,
                    extra_corpus_dirs=(
                        self.extra_corpus_dirs if self.extra_corpus_dirs else None
                    ),
                    # One run scores one agent (#4096) -- a scenario's own
                    # agent_type is rejected at load time, never honoured.
                    agent_type=self.agent_type,
                    attempt=(attempt_idx if self.iterations > 1 else None),
                    agent_model=self.agent_model,
                )
            )
            if attempts[-1].get("backend_not_idle") or attempts[-1].get(
                "claude_outage"
            ):
                break
        return attempts

    def _execute(self, scenarios, run_dir, downloaded_models, keep_sessions, kept=None):
        """Run *scenarios* in order; returns ``(results, aborted, outage)``.

        *kept* maps scenario ids to results an earlier session already has;
        those are carried over, not re-run. A Claude outage stops the run at
        once and records every scenario after it as ``NOT_RUN``.
        """
        kept = kept or {}
        self._account_switches = []
        results = []
        infra_streak = []
        unexplained = 0
        aborted = None
        outage = None
        for index, (scenario_path, scenario_data) in enumerate(scenarios):
            sid = scenario_data["id"]
            if sid in kept:
                results.append(kept[sid])
                print(
                    f"[KEEP] {sid} -- {kept[sid].get('status')} from an earlier session"
                )
                continue

            # Real-world documents are not committed to git; skip gracefully
            # rather than failing with SETUP_ERROR or INFRA_ERROR.
            if not _documents_exist(scenario_data):
                reason = "corpus document(s) not on disk (real-world corpus not committed to git)"
                self._record_skip(
                    scenario_data, "SKIPPED_NO_DOCUMENT", reason, run_dir, results
                )
                continue

            missing = _missing_requirements(
                scenario_data, downloaded_models, self.agent_model
            ) + _tier_mismatch(scenario_data, self.agent_model)
            if missing:
                self._record_skip(
                    scenario_data,
                    "SKIPPED_NO_MODEL",
                    "; ".join(missing),
                    run_dir,
                    results,
                )
                continue

            effective_timeout = _compute_effective_timeout(self.timeout, scenario_data)
            # Attempts refused on an account the run then switched away from:
            # they measured nothing, but their usage is still reported.
            refused = []
            while True:
                attempts = self._attempts(
                    scenario_path,
                    scenario_data,
                    run_dir,
                    effective_timeout,
                    keep_sessions,
                )
                tripped = next((a for a in attempts if a.get("claude_outage")), None)
                if tripped is None or tripped["claude_outage"]["kind"] != QUOTA:
                    break
                switch = switch_to_backup_account(tripped["claude_outage"])
                if switch is None:
                    break
                switch["during_scenario"] = sid
                self._account_switches.append(switch)
                refused.extend(attempts)
                _announce_switch(switch)
            if tripped is not None:
                # Earlier attempts measured something, but the scenario as a
                # whole did not finish; resume re-runs every attempt.
                result = dict(tripped)
                usage = merge_scenario_usage(
                    a.get("claude_usage") for a in refused + attempts
                )
                if usage is not None:
                    result["claude_usage"] = usage
            else:
                result = summarize_attempts(attempts)
                if refused:
                    usage = merge_scenario_usage(
                        [u for u in [result.get("claude_usage")] if u]
                        + [a.get("claude_usage") for a in refused]
                    )
                    if usage is not None:
                        result["claude_usage"] = usage
            # The trace is what --resume and the artifacts read, so it carries
            # the summarized, stamped result -- never one attempt.
            _stamp_run_info(result, self._commit)
            _write_trace(run_dir, result)
            results.append(result)

            kind = tripped["claude_outage"]["kind"] if tripped is not None else None
            unexplained = unexplained + 1 if kind == UNREACHABLE else 0
            if kind is not None and (
                kind != UNREACHABLE or unexplained >= UNREACHABLE_STOP_AFTER
            ):
                outage = {
                    **result["claude_outage"],
                    "after_scenario": sid,
                    "position": index + 1,
                }
                for _path, later in scenarios[index + 1 :]:
                    later_id = later["id"]
                    results.append(
                        kept.get(later_id) or self._not_run(later, outage, run_dir)
                    )
                break
            if kind == UNREACHABLE:
                # A zero-token failure with no quota or credential wording may
                # be this scenario's own; it stays resumable, and a second one
                # in a row stops the run.
                print(
                    f"[WARN] {sid}: Claude never answered "
                    f"({result['claude_outage']['detail']}). The run stops if "
                    "the next scenario fails the same way."
                )

            not_idle = next(
                (a["backend_not_idle"] for a in attempts if a.get("backend_not_idle")),
                None,
            )
            if not_idle:
                remaining = len(scenarios) - len(results)
                aborted = (
                    f"Stopped after {sid}: {not_idle} {remaining} scenario(s) were "
                    "not run."
                )
                break

            signature = _infra_error_signature(result)
            if signature is None or (infra_streak and infra_streak[0] != signature):
                infra_streak = []
            if signature is not None:
                infra_streak.append(signature)
            if len(infra_streak) >= INFRA_ERROR_ABORT_AFTER:
                remaining = len(scenarios) - len(results)
                aborted = (
                    f"Stopped after {len(infra_streak)} consecutive INFRA_ERROR "
                    f"results with the same cause: {signature}. "
                    f"{remaining} scenario(s) were not run — fix the harness and "
                    f"re-run; the scores so far measure infrastructure, not the agent."
                )
                break
        return results, aborted, outage

    def _finish(self, results, run_id, run_dir, config, aborted, outage):
        """Write the scorecard, print the summary, and exit on a stopped run."""
        stopped = None
        switches = self._account_switches
        if outage is not None:
            not_run = [r["scenario_id"] for r in results if _needs_resume(r)]
            stopped = {
                **outage,
                "headline": HEADLINES[outage["kind"]],
                "not_run": not_run,
                "resume": f'gaia eval agent --resume "{run_dir}"',
            }
            stopped["partial"] = _partial(stopped, len(results), switches)
        # The one local model this run may claim; --compare checks it.
        config = {**config, "agent_model": run_agent_model(results, self.agent_model)}
        if switches:
            config["claude_account_switches"] = [
                *(config.get("claude_account_switches") or []),
                *switches,
            ]
        scorecard = aggregate_scorecard(
            results, run_id, run_dir, config, stopped=stopped
        )

        # Write JUnit XML if requested
        if self.output_format == "junit":
            from gaia.eval.scorecard import write_junit_xml

            junit_path = run_dir / "results.xml"
            junit_path.write_text(write_junit_xml(scorecard), encoding="utf-8")
            print(f"[INFO] JUnit XML written to: {junit_path}")

        self._print_summary(scorecard, run_id, run_dir)

        if stopped is not None:
            print(f"\n[ERROR] {_outage_report(stopped, len(results))}", file=sys.stderr)
            sys.exit(EXIT_CLAUDE_OUTAGE)
        if aborted:
            print(f"\n[ERROR] {aborted}", file=sys.stderr)
            sys.exit(1)
        return scorecard

    def _resume_locked(self, run_dir, keep_sessions=False, model=None, agent_type=None):
        """Finish an earlier run in *run_dir*; only its unmeasured scenarios run."""
        card_path = run_dir / "scorecard.json"
        if not card_path.is_file():
            print(
                f"[ERROR] Cannot resume {run_dir}: it has no scorecard.json. A run "
                "stopped by a Claude outage always writes one; a run killed "
                "part-way does not, so start that one again.",
                file=sys.stderr,
            )
            sys.exit(1)
        card = json.loads(card_path.read_text(encoding="utf-8"))
        config = dict(card.get("config") or {})
        plan = config.get("plan")
        if not isinstance(plan, dict):
            print(
                f"[ERROR] Cannot resume {run_dir}: its scorecard was written by a "
                "runner without --resume support, so the run's selection and "
                "settings are unknown. Start it again.",
                file=sys.stderr,
            )
            sys.exit(1)

        # The run's own model and agent define what it measures; resuming
        # under different ones would merge two measurements into one scorecard.
        for flag, given, recorded in (
            ("--model", model, config.get("model")),
            ("--agent-type", agent_type, config.get("agent_type")),
            ("--agent-model", self.agent_model, plan.get("agent_model")),
        ):
            if given is not None and given != recorded:
                print(
                    f"[ERROR] {run_dir} ran with {flag} {recorded}, but this resume "
                    f"asked for {given}. A resumed run keeps its own {flag}; drop "
                    "the flag, or start a new run to measure another one.",
                    file=sys.stderr,
                )
                sys.exit(1)
        self.model = config.get("model") or self.model
        self.agent_type = config.get("agent_type")
        self.agent_model = plan.get("agent_model")
        self.budget = str(config.get("budget_per_scenario_usd", self.budget))
        self.timeout = int(plan.get("timeout_per_scenario_s") or self.timeout)
        self.iterations = int(plan.get("iterations") or 1)
        self.extra_scenario_dirs = list(plan.get("scenario_dirs") or [])
        self.extra_corpus_dirs = list(plan.get("corpus_dirs") or [])

        previous = card.get("scenarios") or []
        kept = {s["scenario_id"]: s for s in previous if not _needs_resume(s)}
        to_run = [s["scenario_id"] for s in previous if _needs_resume(s)]
        if not to_run:
            print(
                f"[INFO] Nothing to resume: every scenario in {run_dir} already "
                "has a result."
            )
            return card

        found = find_scenarios(scenario_id=to_run, extra_dirs=self.extra_scenario_dirs)
        problems = unmatched_scenario_errors(
            to_run, found, extra_dirs=self.extra_scenario_dirs
        )
        if problems:
            print(
                f"[ERROR] Cannot resume {run_dir}: a scenario it still has to run "
                "no longer loads.",
                file=sys.stderr,
            )
            for line in problems:
                print(f"  - {line}", file=sys.stderr)
            sys.exit(1)
        if isinstance(config.get("scenario_provenance"), dict):
            config["scenario_provenance"] = merge_resumed_provenance(
                config["scenario_provenance"], scenario_provenance(found)
            )
        by_id = {data["id"]: (path, data) for path, data in found}
        # Original order, so the merged scorecard lists scenarios as the run did.
        planned = [
            by_id.get(s["scenario_id"]) or (None, {"id": s["scenario_id"]})
            for s in previous
        ]

        started_on = config.get("harness") or DEFAULT_RUN_HARNESS
        now_on = backend_harness(self.backend_url)
        if now_on != started_on:
            print(
                f"[ERROR] Cannot resume {run_dir}: it started on the {started_on} "
                f"harness and the backend now runs {now_on}, so the scorecard would "
                "mix two programs. Set flagship_agent back, or start a new run.",
                file=sys.stderr,
            )
            sys.exit(1)

        self._commit = _current_commit()
        earlier = sorted({s.get("commit") for s in kept.values() if s.get("commit")})
        if earlier and earlier != [self._commit]:
            print(
                f"[WARN] Results kept from {run_dir} ran at commit(s) "
                f"{', '.join(earlier)}; this session runs at {self._commit}. The "
                "merged scorecard mixes commits, and each scenario records its own."
            )
        print(
            f"[INFO] Resuming {card.get('run_id')}: {len(to_run)} scenario(s) to "
            f"run, {len(kept)} kept"
        )
        self._preflight(found)
        downloaded_models = (
            _downloaded_lemonade_models()
            if any(_required_models(sd) for _p, sd in found)
            else set()
        )
        config["resumes"] = list(config.get("resumes") or []) + [
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "commit": self._commit,
                "scenarios": to_run,
            }
        ]
        results, aborted, outage = self._execute(
            planned, run_dir, downloaded_models, keep_sessions, kept=kept
        )
        return self._finish(
            results,
            card.get("run_id") or run_dir.name,
            run_dir,
            config,
            aborted,
            outage,
        )

    def _run_locked(
        self,
        scenario_id=None,
        category=None,
        fix_mode=False,
        max_fix_iterations=3,
        target_pass_rate=0.90,
        keep_sessions=False,
    ):
        """Internal entry — holds the eval lock; only called by ``run()``."""

        # Find scenarios
        requested_ids = parse_scenario_ids(scenario_id)
        scenarios = find_scenarios(
            scenario_id=requested_ids,
            category=category,
            extra_dirs=self.extra_scenario_dirs,
            tags=self.tags if self.tags else None,
            exclude_tags=self.exclude_tags if self.exclude_tags else None,
        )
        # Every requested id must run: a scorecard that silently lost one looks
        # complete, and the compare step would never notice it was asked for.
        problems = unmatched_scenario_errors(
            requested_ids or [],
            scenarios,
            category=category,
            extra_dirs=self.extra_scenario_dirs,
            tags=self.tags or None,
            exclude_tags=self.exclude_tags or None,
        )
        known_categories = {
            data.get("category")
            for _path, data in find_scenarios(extra_dirs=self.extra_scenario_dirs)
        }
        unknown = [
            c for c in (parse_categories(category) or []) if c not in known_categories
        ]
        if unknown:
            problems.append(
                f"Unknown --category {unknown!r}. Valid categories: {', '.join(sorted(str(c) for c in known_categories))}"
            )
        if not scenarios or problems:
            filter_desc = f"id={requested_ids}, category={category}"
            if self.tags:
                filter_desc += f", tags={self.tags}"
            if self.exclude_tags:
                filter_desc += f", exclude_tags={self.exclude_tags}"
            if unknown:
                headline = "Requested selection would not run as asked"
            elif not scenarios:
                headline = "No scenarios found"
            else:
                headline = "Not every requested --scenario would run"
            print(f"[ERROR] {headline} ({filter_desc})", file=sys.stderr)
            for line in problems:
                print(f"  - {line}", file=sys.stderr)
            sys.exit(1)

        print(f"[INFO] Found {len(scenarios)} scenario(s)")
        if self.agent_type:
            print(f"[INFO] Targeting agent_type='{self.agent_type}'")
        if self.agent_model:
            print(f"[INFO] Agent model pinned to '{self.agent_model}'")

        self._preflight(scenarios)
        downloaded_models = (
            _downloaded_lemonade_models()
            if any(_required_models(sd) for _p, sd in scenarios)
            else set()
        )

        # Create run dir
        run_id = f"eval-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        run_dir = self.results_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        self._commit = _current_commit()
        config = {
            "backend_url": self.backend_url,
            "model": self.model,
            "budget_per_scenario_usd": float(self.budget),
            "agent_type": self.agent_type,
            # Which program answered; --compare refuses a baseline from another.
            "harness": backend_harness(self.backend_url),
            # The local model under test, as pinned; _finish replaces it with
            # what the sessions ran when nothing was pinned.
            "agent_model": self.agent_model,
            "commit": self._commit,
            # Everything --resume needs to finish this run as it was started.
            "plan": {
                "category": category,
                "tags": list(self.tags),
                "exclude_tags": list(self.exclude_tags),
                "scenario_dirs": [str(d) for d in self.extra_scenario_dirs],
                "corpus_dirs": [str(d) for d in self.extra_corpus_dirs],
                "iterations": self.iterations,
                "timeout_per_scenario_s": self.timeout,
                "agent_model": self.agent_model,
            },
        }
        if requested_ids:
            # Marks a targeted run, so compare and the integrity gate judge it
            # against only these baseline scenarios and name the rest as not run.
            config["scenario_filter"] = list(requested_ids)
        provenance = scenario_provenance(scenarios)
        config["scenario_provenance"] = provenance
        config["fixtures"] = fixture_provenance()
        config["lemonade"] = lemonade_provenance()
        if provenance["overridden_builtins"]:
            print(
                f"[WARN] {len(provenance['overridden_builtins'])} built-in "
                "scenario(s) replaced by local copies (recorded in the "
                "scorecard; not comparable to a baseline):",
                file=sys.stderr,
            )
            for entry in provenance["scenarios"]:
                if entry.get("overrides_builtin"):
                    print(f"  - {entry['id']}: {entry['path']}", file=sys.stderr)

        # ---- Phase A: Run initial eval ----
        results, aborted, outage = self._execute(
            scenarios, run_dir, downloaded_models, keep_sessions
        )
        scorecard = self._finish(results, run_id, run_dir, config, aborted, outage)

        if not fix_mode:
            return scorecard

        # ---- Fix mode loop (Phases B -> C -> D, repeated) ----
        iteration = 0
        current_scorecard = scorecard
        baseline_scorecard = scorecard
        fix_history = []

        # Build a scenario lookup for re-running failed ones
        scenario_lookup = {data["id"]: (path, data) for path, data in scenarios}

        while iteration < max_fix_iterations:
            pass_rate = current_scorecard.get("summary", {}).get("judged_pass_rate", 0)
            if pass_rate >= target_pass_rate:
                print(
                    f"\n[FIX] Target judged pass rate {target_pass_rate:.0%} reached ({pass_rate:.0%} actual). Stopping."
                )
                break

            failed = [
                s
                for s in current_scorecard["scenarios"]
                if s.get("status") != "PASS" and s.get("status") not in SKIPPED_STATUSES
            ]
            if not failed:
                print("\n[FIX] All scenarios passing. Done.")
                break

            iteration += 1
            print(
                f"\n[FIX] === Iteration {iteration}/{max_fix_iterations} -- fixing {len(failed)} failure(s) ==="
            )

            # Phase B: Run fixer
            fix_result = run_fix_iteration(current_scorecard, run_dir, iteration)
            fix_history.append(fix_result)
            failure = _fix_iteration_failure(fix_result)
            if failure:
                _write_fix_history(run_dir, fix_history)
                # Re-scoring a half-edited tree, then fixing it again, compounds
                # whatever the interrupted fixer left behind.
                raise RuntimeError(
                    f"Fix mode stopped: iteration {iteration} did not complete "
                    f"({failure}). The fixer may have left partial edits in "
                    f"{REPO_ROOT} — review them with `git diff` before re-running. "
                    f"Fix history: {run_dir / 'fix_history.json'}"
                )

            # Phase C: Re-run only previously-failed scenarios
            failed_ids = {s.get("scenario_id") for s in failed}
            rerun_results = []
            for sid in failed_ids:
                if sid not in scenario_lookup:
                    print(
                        f"[WARN] Scenario {sid} not found in lookup, skipping rerun",
                        file=sys.stderr,
                    )
                    continue
                scenario_path, scenario_data = scenario_lookup[sid]
                effective_timeout = _compute_effective_timeout(
                    self.timeout, scenario_data
                )
                result = run_scripted_scenario(
                    scenario_path,
                    scenario_data,
                    run_dir,
                    self.backend_url,
                    self.model,
                    self.budget,
                    effective_timeout,
                    keep_sessions=keep_sessions,
                    extra_corpus_dirs=(
                        self.extra_corpus_dirs if self.extra_corpus_dirs else None
                    ),
                    agent_type=self.agent_type,
                    agent_model=self.agent_model,
                )
                rerun_results.append(result)
                outage = result.get("claude_outage")
                if outage:
                    raise RuntimeError(
                        f"Fix mode stopped while re-running {sid}: "
                        f"{HEADLINES[outage['kind']]} ({outage.get('detail')}). "
                        f"Resets: {outage.get('resets') or 'not stated'}. The "
                        f"scorecards in {run_dir} cover what ran before it."
                    )
                if result.get("backend_not_idle"):
                    raise RuntimeError(
                        f"Fix mode stopped after re-running {sid}: "
                        f"{result['backend_not_idle']}"
                    )

            # Merge: keep passing scenarios from current scorecard, replace with rerun results
            rerun_map = {r.get("scenario_id"): r for r in rerun_results}
            merged = []
            for s in current_scorecard["scenarios"]:
                sid = s.get("scenario_id")
                if sid in rerun_map:
                    merged.append(rerun_map[sid])
                else:
                    merged.append(s)

            # Phase D: Compare before/after
            fix_run_id = f"{run_id}_fix{iteration}"
            new_scorecard = aggregate_scorecard(
                merged,
                fix_run_id,
                run_dir,
                config,
                filename_prefix=f"scorecard_fix{iteration}",
            )

            # Detect regressions (previously passing scenario now fails)
            prev_passing = {
                s.get("scenario_id")
                for s in current_scorecard["scenarios"]
                if s.get("status") == "PASS"
            }
            now_failing = {
                s.get("scenario_id")
                for s in new_scorecard["scenarios"]
                if s.get("status") != "PASS"
            }
            regressions = prev_passing & now_failing

            improvements = [
                r
                for r in rerun_results
                if r.get("status") == "PASS" and r.get("scenario_id") in failed_ids
            ]

            new_pass_rate = new_scorecard.get("summary", {}).get("judged_pass_rate", 0)
            print(
                f"[FIX] Iteration {iteration}: {len(improvements)} fixed, {len(regressions)} regression(s), judged pass rate {new_pass_rate:.0%}"
            )
            if regressions:
                print(f"[FIX] REGRESSIONS: {', '.join(sorted(regressions))}")

            self._print_summary(new_scorecard, fix_run_id, run_dir)
            current_scorecard = new_scorecard

        _write_fix_history(run_dir, fix_history)

        # Final comparison: baseline vs current
        baseline_pass = baseline_scorecard.get("summary", {}).get("judged_pass_rate", 0)
        final_pass = current_scorecard.get("summary", {}).get("judged_pass_rate", 0)
        print(f"\n{'='*60}")
        print(f"[FIX] FINAL RESULT after {iteration} iteration(s)")
        print(f"  Baseline judged pass rate: {baseline_pass:.0%}")
        print(f"  Final judged pass rate:    {final_pass:.0%}")
        print(f"  Delta:                     {(final_pass - baseline_pass):+.0%}")
        print(f"  Fix history:        {run_dir / 'fix_history.json'}")
        print("  Changes are NOT committed -- review before merging.")
        print(f"{'='*60}")

        return current_scorecard


# ---------------------------------------------------------------------------
# --generate-corpus: validate the committed corpus against manifest.json
# ---------------------------------------------------------------------------


def generate_corpus():
    """Validate the committed corpus documents against ``manifest.json``.

    The corpus is committed ground truth — the manifest's facts were written
    from these exact files — so nothing here rewrites it. Lists the documents,
    then raises ``RuntimeError`` when there is no source checkout, the manifest
    is absent or names a file that is not on disk, or a corpus file on disk is
    missing from it.
    """
    checkout_error = eval_checkout_error()
    if checkout_error:
        raise RuntimeError(checkout_error)

    print("[CORPUS] Validating corpus against manifest.json...")

    docs_dir = CORPUS_DIR / "documents"
    adv_dir = CORPUS_DIR / "adversarial"
    all_files = []
    for d in [docs_dir, adv_dir]:
        if d.exists():
            for f in sorted(d.iterdir()):
                if f.is_file() and not f.name.startswith("."):
                    size = f.stat().st_size
                    all_files.append((f.relative_to(CORPUS_DIR), size))

    print(f"\n[CORPUS] Files found ({len(all_files)}):")
    for rel, size in all_files:
        print(f"  {str(rel):<45} {size:>8,} bytes")

    if not MANIFEST.exists():
        raise RuntimeError(
            f"Corpus manifest not found at {MANIFEST}. It is committed with the "
            "repo; restore it with `git checkout -- eval/corpus/manifest.json`."
        )

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    doc_list = manifest.get("documents", [])
    adv_list = manifest.get("adversarial_documents", [])
    total_facts = sum(len(d.get("facts", [])) for d in doc_list)

    print(
        f"\n[CORPUS] Manifest: {len(doc_list)} documents, {len(adv_list)} adversarial, {total_facts} facts"
    )

    # Check every manifest file exists on disk
    missing = []
    for base, entries in ((docs_dir, doc_list), (adv_dir, adv_list)):
        for doc in entries:
            fn = doc.get("filename") or ""
            if not fn or not (base / fn).is_file():
                missing.append(fn or f"<entry '{doc.get('id', '?')}' has no filename>")

    if missing:
        raise RuntimeError(
            f"{len(missing)} file(s) named in {MANIFEST} are missing from "
            f"{CORPUS_DIR}: {', '.join(missing)}. Restore them from git, or fix "
            "the manifest entry if the document was renamed."
        )
    print("[CORPUS] All manifest files present on disk [OK]")

    # And the other way around: a document added to disk without a manifest
    # entry would score against facts that do not exist for it.
    undeclared = []
    for base, entries in ((docs_dir, doc_list), (adv_dir, adv_list)):
        declared = {doc.get("filename") for doc in entries}
        if base.exists():
            for f in sorted(base.iterdir()):
                if (
                    f.is_file()
                    and not f.name.startswith(".")
                    and f.name not in declared
                ):
                    undeclared.append(str(f.relative_to(CORPUS_DIR)))

    if undeclared:
        raise RuntimeError(
            f"{len(undeclared)} file(s) in {CORPUS_DIR} are not named in "
            f"{MANIFEST}: {', '.join(undeclared)}. Add a manifest entry for "
            "them, or remove the files if they were left behind."
        )
    print("[CORPUS] All corpus files declared in the manifest [OK]")
    print(f"\n[CORPUS] Done. Corpus at: {CORPUS_DIR}")


# ---------------------------------------------------------------------------
# --capture-session: convert a real Agent UI conversation to a YAML scenario
# ---------------------------------------------------------------------------


def capture_session(session_id, output_dir=None, db_path=None):
    """Convert an Agent UI session from the database into a YAML scenario file.

    Args:
        session_id: UUID of the session to capture
        output_dir: Directory to write the YAML (default: eval/scenarios/captured/)
        db_path: Path to gaia_chat.db (default: the Agent UI's own)

    Returns:
        Path to the written YAML file
    """
    import sqlite3

    from gaia.ui.database import default_db_path

    db = Path(db_path) if db_path else default_db_path()
    if not db.exists():
        print(f"[ERROR] Agent UI database not found: {db}", file=sys.stderr)
        sys.exit(1)

    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    # Load session
    cur.execute(
        "SELECT id, title, created_at FROM sessions WHERE id = ?", (session_id,)
    )
    session = cur.fetchone()
    if not session:
        # Try partial match on ID prefix
        cur.execute(
            "SELECT id, title, created_at FROM sessions WHERE id LIKE ?",
            (f"{session_id}%",),
        )
        session = cur.fetchone()
    if not session:
        print(f"[ERROR] Session '{session_id}' not found in database", file=sys.stderr)
        print("[INFO] Available sessions:", file=sys.stderr)
        cur.execute(
            "SELECT id, title, created_at FROM sessions ORDER BY created_at DESC LIMIT 10"
        )
        for row in cur.fetchall():
            print(
                f"  {row['id'][:8]}... {row['title']!r} ({row['created_at'][:10]})",
                file=sys.stderr,
            )
        con.close()
        sys.exit(1)

    session_id_full = session["id"]
    title = session["title"] or "captured_session"

    # Load messages (user + assistant only)
    cur.execute(
        "SELECT role, content, agent_steps FROM messages WHERE session_id = ? ORDER BY id",
        (session_id_full,),
    )
    messages = [dict(r) for r in cur.fetchall()]

    # Load indexed documents for this session
    cur.execute(
        """SELECT d.filepath, d.filename FROM documents d
           JOIN session_documents sd ON sd.document_id = d.id
           WHERE sd.session_id = ?""",
        (session_id_full,),
    )
    docs = [dict(r) for r in cur.fetchall()]
    con.close()

    # Build scenario ID from title
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:40]
    scenario_id = f"captured_{slug}"

    # Build turns from message pairs
    turns = []
    turn_num = 0
    user_msg = None
    for msg in messages:
        if msg["role"] == "user":
            user_msg = msg["content"]
        elif msg["role"] == "assistant" and user_msg is not None:
            turn_num += 1
            # Extract tool names from agent_steps JSON if present
            tools_used = []
            if msg.get("agent_steps"):
                try:
                    steps = json.loads(msg["agent_steps"])
                    if isinstance(steps, list):
                        for step in steps:
                            name = (
                                step.get("tool")
                                or step.get("name")
                                or step.get("tool_name")
                            )
                            if name and name not in tools_used:
                                tools_used.append(name)
                except (json.JSONDecodeError, TypeError):
                    pass

            turns.append(
                {
                    "turn": turn_num,
                    "objective": f"[REVIEW] {str(user_msg)[:120]}",
                    "user_message": user_msg,
                    "expected_tools": tools_used or None,
                    "success_criteria": (
                        f"Agent response matches the captured conversation: "
                        f"{msg['content'][:120]}"
                        + ("..." if len(msg["content"]) > 120 else "")
                    ),
                }
            )
            user_msg = None

    if not turns:
        print(
            f"[ERROR] No user/assistant message pairs found in session {session_id_full[:8]}",
            file=sys.stderr,
        )
        sys.exit(1)

    # Build document list (relative to corpus dir if possible, else absolute)
    index_docs = []
    for doc in docs:
        fp = doc["filepath"] or doc["filename"]
        if fp:
            index_docs.append(fp.replace("\\", "/"))

    # Build YAML scenario
    scenario = {
        "id": scenario_id,
        "category": "captured",
        "description": f"Captured from session: {title}",
        "persona": "A user who had this real conversation with GAIA.",
        "setup": {
            "index_documents": index_docs,
        },
        "turns": [
            {
                "turn": t["turn"],
                "objective": t["objective"],
                "user_message": t["user_message"],
                **(
                    {"expected_tools": t["expected_tools"]}
                    if t["expected_tools"]
                    else {}
                ),
                "success_criteria": t["success_criteria"],
            }
            for t in turns
        ],
        "captured_from": {
            "session_id": session_id_full,
            "title": title,
            "captured_at": datetime.now().isoformat(),
        },
    }

    # Write YAML
    out_dir = Path(output_dir) if output_dir else SCENARIOS_DIR / "captured"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{scenario_id}.yaml"
    out_path.write_text(
        yaml.dump(
            scenario, default_flow_style=False, allow_unicode=True, sort_keys=False
        ),
        encoding="utf-8",
    )

    print(f"[CAPTURE] Wrote scenario: {out_path}")
    print(f"  Session: {title!r} ({session_id_full[:8]}...)")
    print(f"  Turns: {len(turns)}  Documents: {len(index_docs)}")
    print(
        "[NOTE] Review the YAML before running — update 'objective' and 'success_criteria' fields."
    )
    return out_path
