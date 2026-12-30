# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Usage panel: what this PC and the cloud answered, by day and by model.

Built from the usage log (:meth:`ChatDatabase.usage_turns_since`), one row per
measured answer. Every figure is a sum or median of what was measured; an
answer missing a value is left out of that figure and counted apart, never
filled with a guess. Savings are not computed here: the panel prices local
tokens at a rate card the viewer picks, from the cards returned with the report.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .turn_insights import long_enough_to_time

#: Windows the panel offers, in days.
WINDOWS = (7, 30, 90)
#: Prompt sizes speed is compared within: writing slows as a prompt grows.
PROMPT_BANDS: Tuple[Tuple[str, int, Optional[int]], ...] = (
    ("short", 0, 8192),
    ("medium", 8192, 32768),
    ("long", 32768, None),
)
#: A day this far below its model's usual speed is marked slower.
SLOWER_BELOW = 0.85
#: Days of earlier answers a day's speed is compared with, and how many it needs.
BASELINE_DAYS = 14
BASELINE_MIN_ANSWERS = 3


def _local_day(created_at: str) -> date:
    return datetime.fromisoformat(created_at).astimezone().date()


def _band(prompt_tokens: Optional[int]) -> Optional[str]:
    if prompt_tokens is None:
        return None
    for name, low, high in PROMPT_BANDS:
        if prompt_tokens >= low and (high is None or prompt_tokens < high):
            return name
    return None


def _weighted_rate(turns: Iterable[Dict[str, Any]]) -> Optional[float]:
    """Tokens written over the seconds spent writing them, across answers."""
    pairs = [
        (t["tokens_out"], t["generation_tps"])
        for t in turns
        if long_enough_to_time(t.get("tokens_out"), t.get("generation_tps"))
    ]
    if not pairs:
        return None
    return round(sum(n for n, _ in pairs) / sum(n / r for n, r in pairs), 1)


def _median(values: Iterable[Optional[float]]) -> Optional[float]:
    known = [v for v in values if v is not None]
    return round(statistics.median(known), 3) if known else None


def _tokens(turns: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Token totals over answers that reported what they read and wrote."""
    counted = [
        t
        for t in turns
        if t.get("tokens_in") is not None and t.get("tokens_out") is not None
    ]
    return {
        "answers": len(turns),
        "tokens_in": sum(t["tokens_in"] for t in counted),
        "tokens_cached": sum(
            t["tokens_cached"] for t in counted if t.get("tokens_cached") is not None
        ),
        # Read by answers whose server didn't say how much it reused.
        "tokens_reuse_unknown": sum(
            t["tokens_in"] for t in counted if t.get("tokens_cached") is None
        ),
        "tokens_out": sum(t["tokens_out"] for t in counted),
        # Include the measured part of a partial turn, but never call it complete.
        "uncounted": len(turns) - sum(not t.get("partial_tokens") for t in counted),
    }


def _speed_by_day(
    turns: List[Dict[str, Any]], days: List[date]
) -> List[Dict[str, Any]]:
    """Each local model's median writing speed per day, at its usual prompt size."""
    out = []
    by_model: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for t in turns:
        timed = long_enough_to_time(t.get("tokens_out"), t.get("generation_tps"))
        if t["local"] and timed and t.get("model"):
            by_model[t["model"]].append(t)
    for model, model_turns in sorted(by_model.items()):
        banded = [(t, _band(t.get("prompt_tokens"))) for t in model_turns]
        counts: Dict[str, int] = defaultdict(int)
        for _, band in banded:
            if band:
                counts[band] += 1
        if not counts:
            continue
        band = max(counts, key=lambda b, c=counts: (c[b], b == "medium"))
        same = [t for t, b in banded if b == band]
        points = []
        for day in days:
            today = [
                t["generation_tps"] for t in same if _local_day(t["created_at"]) == day
            ]
            if not today:
                continue
            earlier = [
                t["generation_tps"]
                for t in same
                if day - timedelta(days=BASELINE_DAYS)
                <= _local_day(t["created_at"])
                < day
            ]
            median = round(statistics.median(today), 1)
            usual = (
                statistics.median(earlier)
                if len(earlier) >= BASELINE_MIN_ANSWERS
                else None
            )
            points.append(
                {
                    "date": day.isoformat(),
                    "tokens_per_second": median,
                    "answers": len(today),
                    "slower": usual is not None and median < usual * SLOWER_BELOW,
                }
            )
        if points:
            out.append({"model": model, "prompt_band": band, "days": points})
    return out


def _time_split(turns: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """Average seconds per answer: loading, the model's own work, tools, and GAIA.

    Time spent waiting for the user's approval is in none of them.
    """
    timed = [
        t
        for t in turns
        if t.get("model_seconds") is not None and t.get("own_seconds") is not None
    ]
    if not timed:
        return {
            "answers": 0,
            "loading": None,
            "model": None,
            "tools": None,
            "other": None,
        }
    n = len(timed)
    load = sum(t.get("load_seconds") or 0.0 for t in timed) / n
    model = sum(t["model_seconds"] for t in timed) / n
    tools = sum(t.get("tool_seconds") or 0.0 for t in timed) / n
    own = sum(t["own_seconds"] for t in timed) / n
    return {
        "answers": n,
        "loading": round(min(load, model), 2),
        "model": round(max(0.0, model - load), 2),
        "tools": round(tools, 2),
        "other": round(max(0.0, own), 2),
    }


def _cloud_costs(turns: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A partial turn adds its measured subtotal and still counts as incomplete."""
    total = 0.0
    incomplete = 0
    for turn in turns:
        kind, amount = turn.get("cost_kind"), turn.get("usd")
        if amount is not None and kind in ("estimate", "partial"):
            total += amount
        if amount is None or kind != "estimate":
            incomplete += 1
    return {"usd": round(total, 6), "unpriced": incomplete}


def _models(turns: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, bool], List[Dict[str, Any]]] = defaultdict(list)
    for t in turns:
        groups[(t.get("model") or "", bool(t["local"]))].append(t)
    out = []
    for (model, local), group in groups.items():
        costs = {"usd": None, "unpriced": 0} if local else _cloud_costs(group)
        out.append(
            {
                "model": model or None,
                "local": local,
                "place": next(
                    (t["place"] for t in reversed(group) if t.get("place")), None
                ),
                **_tokens(group),
                "tokens_per_second": _weighted_rate(group),
                "first_token_seconds": _median(
                    t.get("first_token_seconds") for t in group
                ),
                **costs,
                "time": _time_split(group),
            }
        )
    out.sort(key=lambda m: (-m["answers"], m["model"] or ""))
    return out


def rate_cards() -> List[Dict[str, Any]]:
    """The cloud list prices local work can be priced at, cheapest input first."""
    from gaia.eval.bench.metering import RATES

    cards = [
        {"model": model, "input": card[0], "cached": card[1], "output": card[2]}
        for model, card in RATES.items()
    ]
    return sorted(cards, key=lambda c: (c["input"], c["output"], c["model"]))


def usage_report(db, days: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The last *days* days of answers, in local days ending today."""
    if days not in WINDOWS:
        raise ValueError(f"days must be one of {WINDOWS}, not {days}")
    from .spending import PRICE_SOURCE

    today = (now or datetime.now(timezone.utc)).astimezone().date()
    first = today - timedelta(days=days - 1)
    # Midnight at the first day's own UTC offset, which differs from today's across DST.
    start = datetime.combine(first, time.min).astimezone()
    turns = db.usage_turns_since(start.astimezone(timezone.utc).isoformat())
    day_list = [first + timedelta(days=i) for i in range(days)]
    by_day: Dict[date, Dict[bool, List[Dict[str, Any]]]] = {
        d: {True: [], False: []} for d in day_list
    }
    for t in turns:
        day = _local_day(t["created_at"])
        if day in by_day:
            by_day[day][bool(t["local"])].append(t)
    local = [t for t in turns if t["local"]]
    cloud = [t for t in turns if not t["local"]]
    return {
        "days": days,
        "since": start.date().isoformat(),
        "by_day": [
            {
                "date": d.isoformat(),
                "local": _tokens(by_day[d][True]),
                "cloud": _tokens(by_day[d][False]),
            }
            for d in day_list
        ],
        "totals": {
            "local": _tokens(local),
            "cloud": {**_tokens(cloud), **_cloud_costs(cloud)},
        },
        "models": _models(turns),
        "speed_by_day": _speed_by_day(turns, day_list),
        "rate_cards": rate_cards(),
        "price_source": PRICE_SOURCE,
    }
