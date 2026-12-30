# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What fills a chat's context window, and where a turn's time went.

Feeds the Agent UI's Context & performance panel. Every number is measured or
absent: a value nobody reported is ``None``, which the panel shows as
"unknown", never as a zero or a guess.

Turn timing comes from what the agent already records on every turn — the
step timer's model / tool split and each model call's own backend stats — so
there is no second recorder. :func:`summarize_turn` is the one place that reads
them; pointing it at the per-turn span recorder (``turn_metrics``) once that is
always on changes nothing downstream.
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from gaia.this_pc import direct_mounts, follows_proxy

logger = logging.getLogger(__name__)

_ROUND = 3

# Under either, a rate times how the network delivered the reply, not the model:
# recorded cloud calls under 0.1 s read 470-1500 tok/s where long ones read 140.
MIN_SPEED_TOKENS = 16
MIN_SPEED_SECONDS = 0.25
#: Below this, time to first token is mostly fixed cost, not reading speed.
MIN_READING_TOKENS = 256

# The Agent UI localizes these exact texts (liveStatus.ts).
TOO_SHORT_TO_TIME = "The reply was too short to time how fast it was written."
TOO_FEW_TO_READ = (
    "Too few new tokens to give a reading speed; the rest came from the cache."
)


def long_enough_to_time(tokens: Optional[float], rate: Optional[float]) -> bool:
    """Whether *tokens* written at *rate* per second make a speed worth showing."""
    if not tokens or not rate:
        return False
    return tokens >= MIN_SPEED_TOKENS and tokens / rate >= MIN_SPEED_SECONDS


def with_timed_speeds(stats: Dict[str, Any]) -> Dict[str, Any]:
    """Saved answer *stats* without the speeds its reply was too short to give.

    Answers saved before the minimum existed still hold them.
    """
    stats = dict(stats)
    written, rate = _num(stats.get("output_tokens")), stats.get("tokens_per_second")
    if written and _num(rate) and not long_enough_to_time(written, rate):
        del stats["tokens_per_second"]
    if isinstance(stats.get("performance"), dict):
        stats["performance"] = timed_performance(stats["performance"])
    return stats


def timed_performance(perf: Dict[str, Any]) -> Dict[str, Any]:
    """:func:`with_timed_speeds` for a turn's performance record alone."""
    reasons = {}
    written, rate = _num(perf.get("tokens_out")), perf.get(
        "generation_tokens_per_second"
    )
    if written and _num(rate) and not long_enough_to_time(written, rate):
        reasons["generation"] = TOO_SHORT_TO_TIME
    new = _num(perf.get("tokens_new"))
    if (
        new is not None
        and new < MIN_READING_TOKENS
        and perf.get("prefill_tokens_per_second") is not None
    ):
        reasons["prefill"] = TOO_FEW_TO_READ
    if not reasons:
        return perf
    perf = {**perf, "unknown": dict(perf.get("unknown") or {})}
    for which, why in reasons.items():
        perf[f"{which}_tokens_per_second"] = None
        perf[f"{which}_source"] = None
        perf["unknown"][f"{which}_tokens_per_second"] = why
    return perf


# ── Context ────────────────────────────────────────────────────────────────


def _lemonade() -> Tuple[str, Dict[str, str]]:
    from gaia.llm.lemonade_client import (
        lemonade_auth_headers,
        resolve_lemonade_api_key,
        resolve_lemonade_base_url,
    )
    from gaia.llm.lemonade_manager import LemonadeManager

    base_url = LemonadeManager.get_base_url() or resolve_lemonade_base_url()
    return base_url, lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))


def _loaded_chat_model(base_url: str, headers: Dict[str, str]) -> Optional[str]:
    import httpx

    from gaia.llm.model_server_info import is_chat_model_entry
    from gaia.tls import blocking_verify

    resp = httpx.get(
        f"{base_url}/health",
        timeout=5.0,
        headers=headers,
        verify=blocking_verify(base_url),
        trust_env=follows_proxy(base_url),
    )
    resp.raise_for_status()
    for entry in resp.json().get("all_models_loaded") or []:
        if is_chat_model_entry(entry) and entry.get("recipe") != "cloud":
            return entry.get("model_name")
    return None


def where_model_runs(model_id: Optional[str]) -> Optional[str]:
    """``local``, a cloud provider name, or None when GAIA cannot tell yet.

    A dotted id that is neither a known local model nor in the cloud catalog
    stays unknown rather than being guessed local (and priced at $0).
    """
    from gaia.llm.lemonade_client import (
        cloud_model_provider,
        is_cloud_model,
        may_be_cloud_model,
    )

    if not model_id:
        return None
    metadata = {"recipe": "cloud"} if is_cloud_model(model_id) else None
    provider = cloud_model_provider(model_id, metadata)
    if provider:
        return provider
    return None if may_be_cloud_model(model_id) else "local"


def cloud_model_window(model_id: Optional[str]) -> Optional[int]:
    """The cloud model's own context window from Lemonade's catalog, if listed."""
    from gaia.llm.lemonade_client import cloud_model_info

    info = cloud_model_info(model_id) or {}
    value = info.get("ctx_size")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _same_model(a: Optional[str], b: Optional[str]) -> bool:
    def bare(name: Optional[str]) -> str:
        name = (name or "").lower()
        return name[5:] if name.startswith("user.") else name

    return bool(a and b) and bare(a) == bare(b)


class TokenizerUnsupported(RuntimeError):
    """Lemonade's backend for the loaded model has no tokenizer (FastFlowLM on the NPU)."""


#: ``(base_url, model)`` pairs whose ``/tokenize`` said ``unsupported_operation``.
_NO_TOKENIZER: set = set()


def _model_key(base_url: str, model: Optional[str]) -> Tuple[str, str]:
    name = (model or "").lower()
    return base_url, name[5:] if name.startswith("user.") else name


class ModelTokenCounter:
    """Counts tokens with the loaded model's own tokenizer, via Lemonade.

    Only used when *model_id* is the chat model Lemonade has loaded: asking
    ``/tokenize`` never loads or swaps a model, and another model's tokenizer
    would be measuring the wrong thing.
    """

    def __init__(
        self,
        base_url: str,
        headers: Dict[str, str],
        deadline: Optional[float] = None,
    ) -> None:
        import httpx

        from gaia.tls import blocking_verify

        self._client = httpx.Client(
            timeout=10.0,
            headers=headers,
            verify=blocking_verify(base_url),
            mounts=direct_mounts(),
        )
        self._url = f"{base_url}/tokenize"
        #: ``time.monotonic()`` past which no further request is sent.
        self._deadline = deadline

    def __call__(self, text: str) -> int:
        if not text:
            return 0
        extra: Dict[str, Any] = {}
        if self._deadline is not None:
            import time

            left = self._deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("the time to count tokens ran out")
            extra["timeout"] = min(10.0, left)
        resp = self._client.post(self._url, json={"content": text}, **extra)
        if resp.status_code == 400 and _error_type(resp) == "unsupported_operation":
            raise TokenizerUnsupported(_error_message(resp))
        resp.raise_for_status()
        tokens = resp.json().get("tokens")
        if not isinstance(tokens, list):
            raise ValueError(
                f"Lemonade /tokenize returned no token list: {resp.text[:200]}"
            )
        return len(tokens)

    def close(self) -> None:
        self._client.close()


def _error_body(resp: Any) -> Dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _error_type(resp: Any) -> Optional[str]:
    return _error_body(resp).get("type")


def _error_message(resp: Any) -> str:
    return str(_error_body(resp).get("message") or "Tokenization not supported")


def measure_context(
    agent: Any,
    turns: list,
    model_id: Optional[str],
    estimate_reason: Optional[str] = None,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """``context_usage`` measured with the model's tokenizer where it can be.

    ``tokenizer.exact`` is False, with the reason, whenever the counts are the
    shared estimate instead — a cloud model, another model loaded, a Lemonade
    that does not answer ``/tokenize``, or *estimate_reason* when the caller
    has no time to ask it.
    """
    from gaia.agents.base.history import context_usage

    def estimate(reason: str) -> Dict[str, Any]:
        usage = context_usage(agent, turns)
        usage["tokenizer"] = {"exact": False, "reason": reason}
        return usage

    if estimate_reason is not None:
        return estimate(estimate_reason)

    if where_model_runs(model_id) not in ("local", None):
        usage = estimate("The cloud model's tokenizer is not available here.")
        usage["model_window"] = cloud_model_window(model_id)
        return usage
    base_url, headers = _lemonade()
    try:
        loaded = _loaded_chat_model(base_url, headers)
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(
            "context: could not read Lemonade /health at %s: %s", base_url, exc
        )
        return estimate(f"The model server did not answer at {base_url}.")
    if not _same_model(loaded, model_id):
        return estimate(
            f"{model_id} is not loaded now, so its tokenizer cannot be asked."
        )
    no_tokenizer = (
        f"{loaded}'s backend has no tokenizer, so its context is an estimate."
    )
    if _model_key(base_url, loaded) in _NO_TOKENIZER:
        return estimate(no_tokenizer)
    counter = ModelTokenCounter(base_url, headers, deadline)
    try:
        usage = context_usage(agent, turns, count=counter)
    except TokenizerUnsupported as exc:
        logger.info(
            "context: %s at %s: %s; estimating from now on", loaded, base_url, exc
        )
        _NO_TOKENIZER.add(_model_key(base_url, loaded))
        return estimate(no_tokenizer)
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("context: Lemonade /tokenize failed at %s: %s", base_url, exc)
        return estimate(f"The model server could not tokenize: {exc}")
    finally:
        counter.close()
    try:
        still = _loaded_chat_model(base_url, headers)
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("context: could not re-read Lemonade /health: %s", exc)
        still = None
    if not _same_model(still, model_id):
        # The model changed under the count: the numbers are another tokenizer's.
        return estimate("The loaded model changed while measuring.")
    usage["tokenizer"] = {"exact": True, "model": loaded}
    return usage


def context_categories(usage: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The panel's categories, in order. Their tokens add up to ``usage['used']``."""
    system = usage["system"]
    skills = min(usage.get("skills", 0), system)
    memory = min(usage.get("memory", 0), system - skills)
    definitions = usage.get("tool_definitions", usage["tools"])
    rows = [
        ("system", "System prompt", system - skills - memory),
        ("tools", "Tool definitions", definitions),
        ("skills", "Skills", skills),
        ("memory", "Memory", memory),
        ("documents", "Documents", usage["documents"]),
        ("messages", "Messages", usage["history"] + usage["tools"] - definitions),
    ]
    if usage.get("query"):
        rows.append(("query", "Your message", usage["query"]))
    if usage.get("thinking"):
        rows.append(("thinking", "Thinking", usage["thinking"]))
    if usage.get("other"):
        # Counted by the server, not itemized by GAIA: chat formatting and the like.
        rows.append(("other", "Chat formatting and other", usage["other"]))
    return [
        {"key": key, "label": label, "tokens": tokens} for key, label, tokens in rows
    ]


def with_categories(usage: Dict[str, Any]) -> Dict[str, Any]:
    """*usage* with the panel's ``categories``, when it has the parts for them.

    A report streamed during a turn then fills the panel's rows as the fetched
    one does.
    """
    if "categories" in usage:
        return usage
    try:
        return {**usage, "categories": context_categories(usage)}
    except (KeyError, TypeError):
        return usage


def tools_by_load(agent: Any) -> Dict[str, List[str]]:
    """Tools sent with every request, and the ones loaded only when needed."""
    registry = sorted(getattr(agent, "_tools_registry", None) or {})
    active = getattr(agent, "_active_tool_filter", None)
    if active is None:
        return {"loaded": registry, "on_demand": []}
    loaded = [t for t in active if t in registry]
    return {
        "loaded": loaded,
        "on_demand": [t for t in registry if t not in set(loaded)],
    }


#: ``context_state()`` keys and the integer fields each must carry.
CONTEXT_STATE_FIELDS = {
    "put_away": ("results", "tokens"),
    "summarized": ("turns", "tokens", "summary_tokens"),
}


def context_state(agent: Any) -> Optional[Dict[str, Any]]:
    """What the agent moved out of the window to keep going, or None if it can't say.

    The agent reports it through an optional ``context_state()`` method:
    ``put_away`` counts tool results already used and swapped for a re-read
    handle; ``summarized`` counts older turns folded into the chat summary
    (``tokens`` before, ``summary_tokens`` after). Either may be None.
    """
    report = getattr(agent, "context_state", None)
    if not callable(report):
        return None
    state = report()
    if not isinstance(state, dict):
        raise TypeError(
            f"{type(agent).__name__}.context_state() returned {state!r}, not a dict"
        )
    out: Dict[str, Any] = {}
    for key, fields in CONTEXT_STATE_FIELDS.items():
        part = state.get(key)
        if part is None:
            out[key] = None
            continue
        bad = [f for f in fields if not isinstance(part.get(f), int) or part[f] < 0]
        if bad:
            raise ValueError(
                f"{type(agent).__name__}.context_state()['{key}'] needs non-negative "
                f"integers for {', '.join(bad)}; got {part!r}"
            )
        out[key] = {f: part[f] for f in fields}
    return out


def panel_context(
    agent: Any,
    turns: list,
    model_id: Optional[str],
    estimate_reason: Optional[str] = None,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Everything the Context panel and the composer's meter show, in one payload.

    Shared by the Agent UI's in-process path and the sidecar, which measures
    its own agent and sends the result on ``/query``'s ``final`` event.
    """
    usage = measure_context(agent, turns, model_id, estimate_reason, deadline)
    usage["categories"] = context_categories(usage)
    usage["tool_loading"] = tools_by_load(agent)
    usage["model"] = model_id
    usage["context_state"] = context_state(agent)
    return usage


# ── Turn timing ────────────────────────────────────────────────────────────


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _step_stats(conversation: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for entry in conversation or []:
        if not isinstance(entry, dict):
            continue
        content = entry.get("content")
        if (
            entry.get("role") == "system"
            and isinstance(content, dict)
            and content.get("type") == "stats"
        ):
            out.append(content)
    return out


def _sum(values: Iterable[Optional[float]], *, what: str) -> Optional[float]:
    """The total, or None unless every call reported it or the total stays finite."""
    values = list(values)
    if not values or any(v is None for v in values):
        return None
    total = sum(values)
    if not math.isfinite(total):
        logger.warning("%s overflowed; reporting it as not measured", what)
        return None
    return total


def _call(stats: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """One model call's numbers, from either ``/stats`` or a response's usage."""
    prompt = _num(stats.get("prompt_tokens"))
    cached = _num(stats.get("cache_tokens"))
    if cached is None:
        cached = _num(stats.get("cached_tokens"))
    # /stats reports the uncached part as input_tokens; usage does not.
    new = _num(stats.get("input_tokens")) if "cache_tokens" in stats else None
    if new is None and prompt is not None and cached is not None:
        new = max(0.0, prompt - cached)
    if prompt is None and new is not None and cached is not None:
        prompt = new + cached
    out = _num(stats.get("completion_tokens"))
    if out is None:
        out = _num(stats.get("output_tokens"))
    return {
        "prompt": prompt,
        "cached": cached,
        "new": new,
        "output": out,
        "ttft": _num(stats.get("time_to_first_token")),
        "rate": _num(stats.get("tokens_per_second")) or None,
        "load": _num(stats.get("model_load_seconds")),
    }


def _cost(
    model_id: Optional[str],
    tokens_in,
    cached,
    tokens_out,
    *,
    failed: bool = False,
    stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    where = where_model_runs(model_id)
    if where == "local":
        return {"kind": "local", "usd": 0.0}
    from gaia.ui import spending

    if spending.never_answered(failed, stats):
        return {"kind": spending.NO_REPLY_COST_KIND, "usd": None}
    if where is None:
        return {"kind": "unknown", "usd": None}
    from gaia.eval.bench.metering import price, rate_card

    if stats and stats.get("estimated"):
        usd = spending.minimum_cost(model_id, stats)
        if usd is None:
            kind = "unreported" if rate_card(model_id) else "unknown"
            return {"kind": kind, "usd": None}
        return {"kind": "partial", "usd": round(usd, 6)}

    if tokens_in is None or tokens_out is None:
        # A stopped stream ends before the provider reports its usage.
        kind = "unreported" if rate_card(model_id) else "unknown"
        return {"kind": kind, "usd": None}

    usd = price(model_id, int(tokens_in), int(cached or 0), int(tokens_out))
    if usd is None:
        return {"kind": "unknown", "usd": None}
    return {"kind": "estimate", "usd": round(usd, 6)}


def turn_record(result: Any) -> Optional[Dict[str, Any]]:
    """The part of an agent's result :func:`summarize_turn` reads, or None if it timed nothing.

    Small enough for the sidecar to send on ``/query``'s ``final`` event, so a
    relayed turn is measured the same way as an in-process one.
    """
    if not isinstance(result, dict):
        return None
    timing = result.get("timing_summary") or {}
    steps = _step_stats(result.get("conversation"))
    if not (timing or steps):
        return None
    return {
        "timing_summary": timing,
        "conversation": [{"role": "system", "content": stats} for stats in steps],
    }


#: A relayed record above this is refused; a long real turn is a few hundred KB.
MAX_TURN_RECORD_BYTES = 1_000_000


def turn_record_problem(value: Any) -> Optional[str]:
    """Why ``value`` can't be summarized as a :func:`turn_record`, or ``None`` if it can."""
    if not isinstance(value, dict) or not isinstance(value.get("timing_summary"), dict):
        return "it is not a record with a timing_summary"
    try:
        # Refuses NaN/Infinity, which json.loads accepts and int() can't take.
        size = len(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as exc:
        return f"it holds a value JSON can't carry ({exc})"
    if size > MAX_TURN_RECORD_BYTES:
        return f"it is {size:,} bytes, over the {MAX_TURN_RECORD_BYTES:,}-byte limit"
    conversation = value.get("conversation")
    if not isinstance(conversation, list):
        return "its conversation is not a list"
    for entry in conversation:
        content = entry.get("content") if isinstance(entry, dict) else None
        if not isinstance(content, dict):
            return "a conversation entry has no stats object"
        tools = content.get("tools") or []
        if not isinstance(content.get("performance_stats") or {}, dict):
            return "a step's performance_stats is not an object"
        if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
            return "a step's tools is not a list of objects"
    return None


def summarize_turn(
    result: Dict[str, Any],
    *,
    wall_seconds: float,
    model_id: Optional[str],
    loads: Iterable[Dict[str, Any]] = (),
    failed: bool = False,
    stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """One turn's performance, from the agent's result and the turn's wall time.

    ``model_seconds + gaia_seconds == wall_seconds`` exactly: model time is
    measured (each request's wall time, plus any model load before the turn),
    and GAIA's time is the rest of the measured wall time, split into tools,
    waiting on the user, and GAIA's own work.

    A *failed* turn with no reported usage in *stats* never answered, so its
    cost says that too: the same rule :func:`spending.never_answered` gives the
    side rail, and the same turn is left out of ``unpriced_turns``.
    """
    timing = result.get("timing_summary") or {}
    steps = _step_stats(result.get("conversation") or [])
    calls = [_call(s.get("performance_stats") or {}) for s in steps]
    loads = [dict(entry) for entry in loads]
    for call in calls:
        if call["load"]:
            loads.append(
                {"model": model_id, "seconds": call["load"], "during": "request"}
            )
    preload = sum(e["seconds"] for e in loads if e.get("during") != "request")

    tools = [t for s in steps for t in s.get("tools") or []]
    waited = sum(_num(t.get("approval_wait_seconds")) or 0.0 for t in tools)
    tool_s = _num(timing.get("tool_seconds")) or 0.0
    llm_s = _num(timing.get("llm_seconds"))

    wall = round(wall_seconds, _ROUND)
    model = round(llm_s + preload, _ROUND) if llm_s is not None else None
    split: Dict[str, Any] = {
        "wall_seconds": wall,
        "model_seconds": model,
        "gaia_seconds": None,
        "tool_seconds": round(tool_s - waited, _ROUND),
        "waiting_seconds": round(waited, _ROUND),
        "own_seconds": None,
    }
    if model is not None:
        model = min(model, wall)
        split["model_seconds"] = model
        split["gaia_seconds"] = round(wall - model, _ROUND)
        split["own_seconds"] = round(
            split["gaia_seconds"] - split["tool_seconds"] - split["waiting_seconds"],
            _ROUND,
        )

    speeds = _speeds(steps, calls)
    tokens_in = _sum((c["prompt"] for c in calls), what="turn input tokens")
    cached = _sum((c["cached"] for c in calls), what="turn cached tokens")
    tokens_out = _sum((c["output"] for c in calls), what="turn output tokens")
    listed = [{"name": t.get("name"), "seconds": _num(t.get("seconds"))} for t in tools]
    # Tool time the step timer measured outside any recorded step: shown, never dropped.
    unlisted = round(tool_s - sum(t["seconds"] or 0.0 for t in listed), _ROUND)
    if unlisted >= 0.05:
        listed.append({"name": None, "seconds": unlisted})
    unknown: Dict[str, str] = dict(speeds.pop("unknown"))
    if cached is None:
        unknown["tokens_cached"] = (
            "The model server didn't report reused prompt tokens."
        )
    if tokens_in is None or tokens_out is None:
        unknown["tokens"] = "Not every model call reported its token counts."
    summary = {
        "model": model_id,
        "time": split,
        **speeds,
        "model_calls": int(timing.get("llm_calls") or len(calls)),
        "tokens_in": tokens_in,
        "tokens_new": _sum((c["new"] for c in calls), what="turn new tokens"),
        "tokens_cached": cached,
        "tokens_out": tokens_out,
        # The whole templated prompt of the turn's last request, as the server counted it.
        "last_prompt_tokens": calls[-1]["prompt"] if calls else None,
        "tool_calls": len(tools),
        "tool_seconds_total": round(tool_s, _ROUND),
        "tools": listed,
        "loads": loads,
        "cost": _cost(
            model_id,
            tokens_in,
            cached,
            tokens_out,
            failed=failed,
            stats=stats,
        ),
        "unknown": unknown,
    }
    # Derived speeds or prompt size can still overflow: reject the record, not the panel.
    json.dumps(summary, allow_nan=False)
    return summary


def _weighted_rate(pairs: List[Tuple[float, float]]) -> Optional[float]:
    """Tokens over seconds summed across calls, from ``(tokens, rate)`` pairs.

    Calls too short to time are left out, so a burst can't skew the others.
    """
    pairs = [(n, r) for n, r in pairs if long_enough_to_time(n, r)]
    if not pairs:
        return None
    return round(sum(n for n, _ in pairs) / sum(n / r for n, r in pairs), 1)


def _speeds(steps: List[Dict[str, Any]], calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    """First word, prompt reading and writing speed, each with where it came from.

    ``server``: the model server's own per-request timings (local llama.cpp).
    ``client``: measured by GAIA on the stream, for any provider. A client
    first-token time includes network and queueing, so a prompt-reading speed
    derived from it is ``approx``; generation measured after the first token
    is not affected by either.
    """
    unknown: Dict[str, str] = {}
    first = calls[0]["ttft"] if calls else None
    first_source = "server" if first else None
    client_first = _num(steps[0].get("ttft_seconds")) if steps else None
    if not first and client_first:
        first, first_source = client_first, "client"
    if not first:
        unknown["first_token_seconds"] = (
            "The reply wasn't streamed, so there was no first word to time."
        )

    readable = [(c["new"] or 0) >= MIN_READING_TOKENS for c in calls]
    prefill_pairs = [
        (c["new"], c["ttft"]) for c, ok in zip(calls, readable) if ok and c["ttft"]
    ]
    prefill_source = "server" if prefill_pairs else None
    if not prefill_pairs:
        # Only steps with one model call: their first-token time is that call's.
        prefill_pairs = [
            (c["new"], _num(s.get("ttft_seconds")))
            for s, c, ok in zip(steps, calls, readable)
            if ok and s.get("llm_calls") == 1 and _num(s.get("ttft_seconds"))
        ]
        prefill_source = "client" if prefill_pairs else None
    prefill = (
        round(sum(n for n, _ in prefill_pairs) / sum(t for _, t in prefill_pairs), 1)
        if prefill_pairs
        else None
    )
    if prefill is None:
        unknown["prefill_tokens_per_second"] = (
            "The model server didn't report how many prompt tokens were new."
            if all(c["new"] is None for c in calls)
            else (
                "No first-word time was measured to divide by."
                if any(readable)
                else TOO_FEW_TO_READ
            )
        )

    server_pairs = [(c["output"], c["rate"]) for c in calls]
    client_pairs = [
        (c["output"], _num(s.get("output_tok_per_s"))) for s, c in zip(steps, calls)
    ]
    generation = _weighted_rate(server_pairs)
    generation_source = "server" if generation else None
    if generation is None:
        generation = _weighted_rate(client_pairs)
        generation_source = "client" if generation else None
    if generation is None:
        # One token has no time after the first, so its call reports no rate at all.
        written = [c["output"] for c in calls if c["output"]]
        one_token = bool(written) and max(written) < 2
        unknown["generation_tokens_per_second"] = (
            TOO_SHORT_TO_TIME
            if one_token or any(n and r for n, r in server_pairs + client_pairs)
            else "No output token count and timing were reported together."
        )
    return {
        "first_token_seconds": first,
        "first_token_source": first_source,
        "prefill_tokens_per_second": prefill,
        "prefill_source": prefill_source,
        "generation_tokens_per_second": generation,
        "generation_source": generation_source,
        "unknown": unknown,
    }


def _finite_sum(values: Iterable[float], *, what: str) -> Optional[float]:
    """The sum, or None with a warning when many huge values overflow it."""
    total = sum(values)
    if not math.isfinite(total):
        logger.warning("%s overflowed; reporting it as not measured", what)
        return None
    return total


def chat_totals(turns: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Sums over a chat's measured turns; a total of nothing measured is None."""

    def total(get: Callable[[Dict[str, Any]], Any], *, what: str) -> Optional[float]:
        values = [_num(get(t)) for t in turns]
        known = [v for v in values if v is not None]
        if not known:
            return None
        total = sum(known)
        if not math.isfinite(total):
            logger.warning("%s overflowed; reporting it as not measured", what)
            return None
        return round(total, _ROUND)

    costs = [t.get("cost") or {} for t in turns]
    usd = _finite_sum((c.get("usd") or 0.0 for c in costs), what="chat cost")
    return {
        "turns": len(turns),
        "wall_seconds": total(
            lambda t: t["time"]["wall_seconds"], what="chat wall time"
        ),
        "model_seconds": total(
            lambda t: t["time"]["model_seconds"], what="chat model time"
        ),
        "gaia_seconds": total(
            lambda t: t["time"]["gaia_seconds"], what="chat GAIA time"
        ),
        "tokens_in": total(lambda t: t.get("tokens_in"), what="chat input tokens"),
        "tokens_cached": total(
            lambda t: t.get("tokens_cached"), what="chat cached tokens"
        ),
        "tokens_out": total(lambda t: t.get("tokens_out"), what="chat output tokens"),
        "tool_calls": _finite_sum(
            (t.get("tool_calls") or 0 for t in turns), what="chat tool calls"
        ),
        "loads": sum(len(t.get("loads") or []) for t in turns),
        "load_seconds": total(
            lambda t: sum(e["seconds"] for e in t.get("loads") or []) or None,
            what="chat model-load time",
        ),
        "usd": None if usd is None else round(usd, 6),
        "unpriced_turns": sum(
            1 for c in costs if c.get("kind") in ("partial", "unknown", "unreported")
        ),
    }


# ── The machine, now ───────────────────────────────────────────────────────


def model_now(model_id: Optional[str]) -> Dict[str, Any]:
    """Where *model_id* runs and the memory it holds, read from Lemonade now."""
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        find_model_requirement,
    )
    from gaia.llm.model_server_info import describe_loaded_model

    where = where_model_runs(model_id)
    out: Dict[str, Any] = {
        "model": model_id,
        "provider": where or "unknown",
        "loaded": None,
        "device": None,
        "backend": None,
        "ctx_size": None,
        "weights_gb": None,
        "kv_cache_gb": None,
        "free_gb": None,
        "error": None,
    }
    if model_id is None or where not in ("local", None):
        return out
    client = LemonadeClient(verbose=False)
    try:
        health = client.health_check(timeout=5)
        system_info = client.get_hardware_info(first_wait=5)
    except LemonadeClientError as exc:
        out["error"] = f"The model server did not answer at {client.base_url}: {exc}"
        return out
    entry = next(
        (
            m
            for m in health.get("all_models_loaded") or []
            if _same_model(m.get("model_name"), model_id)
        ),
        None,
    )
    out["loaded"] = entry is not None
    if entry is not None and where is None:
        out["provider"] = "cloud" if entry.get("recipe") == "cloud" else "local"
    if entry is not None:
        loaded = describe_loaded_model(entry, system_info)
        out.update(
            device=loaded.get("device"),
            backend=loaded.get("backend"),
            ctx_size=loaded.get("ctx_size"),
        )
    requirement = find_model_requirement(model_id)
    if requirement is not None and requirement.loaded_gb:
        out["weights_gb"] = requirement.loaded_gb
        if requirement.kv_bytes_per_token and out["ctx_size"]:
            from gaia.llm.model_fit import kv_cache_gb

            out["kv_cache_gb"] = round(
                kv_cache_gb(requirement.kv_bytes_per_token, out["ctx_size"]), 2
            )
    from gaia.llm.model_fit import ModelFitError, free_memory, read_os_memory

    try:
        free = free_memory(system_info, read_os_memory())
    except ModelFitError as exc:
        logger.warning("context: free memory unknown: %s", exc)
        free = None
    if free is not None:
        out["free_gb"] = round(free.total_free_gb, 1)
    return out
