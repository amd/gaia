# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What cloud models cost, what this month's cloud chats spent, and the limit.

Prices are list prices from the one rate card GAIA keeps
(:mod:`gaia.eval.bench.metering`), cached input at its cached rate, so the price
shown before a model is picked, the cost recorded after a turn, and the turn's
own estimate all agree. A model
with no card has an unknown price: it is shown as unknown and counted apart,
never as $0. When some calls have no count, the limit includes the priced
part and the total is a minimum. A turn with no counts has an unknown cost.

The limit applies to Agent UI chats. Once this month's known spending reaches
it, a cloud turn is refused with how to go on, until the user raises the limit
or allows more for the month.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

from gaia.llm.pricing import PRICES_AS_OF
from gaia.logger import get_logger

log = get_logger(__name__)

#: Settings keys in the Agent UI database.
LIMIT_SETTING = "cloud_spend_limit_usd"
ALLOWED_MONTH_SETTING = "cloud_spend_allowed_month"
#: Share of the limit at which the UI warns.
WARN_FRACTION = 0.8
#: Where the prices come from, shown next to them.
PRICE_SOURCE = f"Fireworks AI list price, checked {PRICES_AS_OF}"


def current_month(now: Optional[dt.datetime] = None) -> str:
    """``YYYY-MM`` in local time: the month a user's limit covers."""
    return (now or dt.datetime.now()).strftime("%Y-%m")


def cloud_provider(model_id: Optional[str]) -> Optional[str]:
    """``fireworks`` / ``amd`` for a cloud model, None for a local one."""
    if not model_id:
        return None
    from ._chat_helpers import _ui_cloud_provider

    return _ui_cloud_provider(model_id)


def price_card(model_id: str) -> Optional[Dict[str, Any]]:
    """List price per million tokens for *model_id*, or None when unknown."""
    if cloud_provider(model_id) != "fireworks":
        # The gateway's prices are set by the organization that runs it.
        return None
    from gaia.eval.bench.metering import rate_card

    card = rate_card(model_id)
    if card is None:
        return None
    uncached, cached, output = card
    return {
        "input_per_million": uncached,
        "cached_input_per_million": cached,
        "output_per_million": output,
        "source": PRICE_SOURCE,
    }


def turn_cost(
    model_id: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0
) -> Optional[float]:
    """List-price dollars for one turn, cached input at the cached rate; None if unknown."""
    if price_card(model_id) is None:
        return None
    from gaia.eval.bench.metering import price

    return price(model_id, input_tokens, cached_tokens, output_tokens)


#: The saved cost of a cloud turn no reply came from: not a stopped answer.
NO_REPLY_COST_KIND = "no_reply"


def token_count(n: Any) -> bool:
    """A nonnegative count in the native agent's integer range."""
    return isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 2**31 - 1


def reported_counts(stats: Dict[str, Any]) -> Dict[str, int]:
    """Only the measured subset of a partial bill, never the outer estimates."""
    known = stats.get("reported")
    if not isinstance(known, dict):
        return {}
    keys = ("input_tokens", "output_tokens", "cached_tokens")
    counts = {k: known.get(k) for k in keys}
    for n in counts.values():
        if not token_count(n):
            return {}
    if not counts["input_tokens"] or counts["cached_tokens"] > counts["input_tokens"]:
        return {}
    return counts


def minimum_cost(model: str, stats: Dict[str, Any]) -> Optional[float]:
    """Price only the complete provider reports in a partial turn."""
    counts = reported_counts(stats)
    return turn_cost(model, **counts) if counts else None


def never_answered(failed: bool, stats: Optional[Dict[str, Any]]) -> bool:
    """Whether a turn failed with no tokens reported: no reply, so nothing billed.

    The one rule for a turn left out of spending, in Settings and the composer.
    """
    stats = stats or {}
    if stats.get("estimated"):
        # A sent request can cost money even if it failed before the last count.
        return False
    inp, out = stats.get("input_tokens"), stats.get("output_tokens")
    return failed and not (isinstance(inp, int) and isinstance(out, int) and inp + out)


def mark_no_reply(summary: Dict[str, Any]) -> None:
    """Save a cloud turn's cost as none: no reply came from it."""
    cost = summary.get("cost")
    if isinstance(cost, dict) and cost.get("kind") in ("unreported", "unknown"):
        summary["cost"] = {"kind": NO_REPLY_COST_KIND}


def record_turn(
    db,
    model_id: Optional[str],
    stats: Optional[Dict[str, Any]],
    failed: bool = False,
) -> None:
    """Add a finished cloud turn to this month's spending.

    A *failed* turn that reported no tokens never got a reply, so it is left out.
    """
    provider = cloud_provider(model_id)
    if provider is None:
        return
    stats = stats or {}
    inp, out = stats.get("input_tokens"), stats.get("output_tokens")
    if never_answered(failed, stats):
        return
    partial = bool(stats.get("estimated"))
    usd = None
    if partial:
        known = reported_counts(stats)
        inp, out = known.get("input_tokens"), known.get("output_tokens")
        usd = minimum_cost(model_id, stats)
    elif isinstance(inp, int) and isinstance(out, int):
        cached = stats.get("cached_tokens")
        # A count that can't be part of this input is priced as uncached.
        if isinstance(cached, bool) or not isinstance(cached, int):
            cached = 0
        cached = cached if 0 <= cached <= inp else 0
        # Priced as each answer's own estimate is, so the month and "today" agree.
        usd = turn_cost(model_id, inp, out, cached)
    else:
        # Counted as a turn of unknown cost, so the total never looks smaller.
        log.warning(
            "Cloud turn on %s reported no token counts; its cost is unknown.", model_id
        )
    db.add_cloud_spend(
        current_month(),
        model_id,
        provider,
        inp if isinstance(inp, int) else None,
        out if isinstance(out, int) else None,
        usd,
        partial=partial,
    )


def get_limit(db) -> Optional[float]:
    raw = db.get_setting(LIMIT_SETTING)
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError as e:
        raise ValueError(
            f"The saved monthly spending limit {raw!r} is not a number. Set it "
            "again in Settings › Models › Model provider."
        ) from e
    return value


def set_limit(db, usd: Optional[float]) -> None:
    if usd is not None and usd <= 0:
        raise ValueError(
            "A spending limit must be more than $0. Leave it empty for none."
        )
    db.set_setting(LIMIT_SETTING, None if usd is None else f"{usd:.2f}")


def lowers_limit(current: Optional[float], usd: Optional[float]) -> bool:
    """Whether setting the limit to *usd* keeps spending at or under *current*."""
    if usd is None:
        return current is None
    return current is None or usd <= current


def allow_this_month(db) -> None:
    db.set_setting(ALLOWED_MONTH_SETTING, current_month())


def month_report(db, month: Optional[str] = None) -> Dict[str, Any]:
    """This month's cloud spending, the limit, and where it stands."""
    month = month or current_month()
    rows = db.cloud_spend_for_month(month)
    by_model: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        entry = by_model.setdefault(
            r["model"],
            {
                "model": r["model"],
                "provider": r["provider"],
                "turns": 0,
                "usd": 0.0,
                "unpriced_turns": 0,
                "unreported_turns": 0,
            },
        )
        entry["turns"] += 1
        if r["usd"] is not None:
            entry["usd"] += r["usd"]
            if r.get("partial"):
                entry["unreported_turns"] += 1
        elif price_card(r["model"]) is None:
            entry["unpriced_turns"] += 1
        else:
            entry["unreported_turns"] += 1
    total = sum(e["usd"] for e in by_model.values())
    unpriced = sum(e["unpriced_turns"] for e in by_model.values())
    unreported = sum(e["unreported_turns"] for e in by_model.values())
    limit = get_limit(db)
    allowed = db.get_setting(ALLOWED_MONTH_SETTING) == month
    if limit is None:
        state = "no_limit"
    elif total >= limit:
        state = "allowed_over" if allowed else "reached"
    elif total >= limit * WARN_FRACTION:
        state = "near"
    else:
        state = "ok"
    return {
        "month": month,
        # Keep a minimum at the same precision as the chat and daily totals.
        # Early rounding can otherwise put it above the measured charge.
        "total_usd": round(total, 6 if unreported or unpriced else 4),
        "turns": len(rows),
        "unpriced_turns": unpriced,
        "unreported_turns": unreported,
        "limit_usd": limit,
        "state": state,
        "by_model": sorted(by_model.values(), key=lambda e: -e["usd"]),
        "price_source": PRICE_SOURCE,
    }


def _parse_instant(text: str) -> dt.datetime:
    """An ISO timestamp as an aware datetime; a naive one is UTC, as SQLite writes it."""
    value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def _answered_at(answer: Dict[str, Any]) -> dt.datetime:
    try:
        return _parse_instant(answer["created_at"])
    except (TypeError, ValueError) as e:
        raise RuntimeError(
            f"Message {answer['message_id']} in chat {answer['session_id']} has an "
            f"unreadable time {answer['created_at']!r}; inspect the messages table "
            "in the chat database."
        ) from e


def _cloud_answers(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The answers a cloud model gave; a local answer cost nothing and is left out.

    So is a turn no reply came from, as the month leaves it out.
    """
    return [
        r
        for r in rows
        if r["cost"].get("kind") in ("estimate", "partial")
        or (r["remote"] is True and r["cost"].get("kind") != NO_REPLY_COST_KIND)
    ]


def _totals(answers: List[Dict[str, Any]]) -> Dict[str, Any]:
    priced = [
        a["cost"]["usd"]
        for a in answers
        if a["cost"].get("kind") in ("estimate", "partial")
        and a["cost"].get("usd") is not None
    ]
    return {
        "usd": round(sum(priced), 6),
        "answers": len(answers),
        "unpriced_answers": sum(a["cost"].get("kind") != "estimate" for a in answers),
    }


def chat_spend(
    db, session_id: str, model_id: Optional[str], since: str
) -> Dict[str, Any]:
    """What this chat's cloud answers cost, and every chat's since *since*.

    *since* is the start of the viewer's local day as an ISO instant, so "today"
    follows the user's clock. This chat's costs are the ones each answer's
    details show; today's are every turn billed since *since*, the record the
    month total reads, so an answer edited away or retried still counts.
    ``paid`` says whether *model_id* is a priced cloud model, the only time the
    composer shows spending.
    """
    try:
        start = _parse_instant(since)
    except ValueError as e:
        raise ValueError(
            f"'since' must be an ISO timestamp such as 2026-11-05T08:00:00Z, got {since!r}."
        ) from e
    start_utc = start.astimezone(dt.timezone.utc)
    # Sorted by instant: old and new timestamp formats don't sort together as text.
    chat = sorted(
        _cloud_answers(db.answer_costs(session_id=session_id)), key=_answered_at
    )
    # Billed turns, as the month total counts them: an answer edited away,
    # retried or deleted was still billed.
    billed = db.cloud_spend_since(start_utc)
    priced = [r["usd"] for r in billed if r["usd"] is not None]
    answered_today = [
        a
        for a in _cloud_answers(db.answer_costs(since_day=start_utc.date().isoformat()))
        if _answered_at(a) >= start_utc
    ]
    return {
        "paid": bool(model_id) and price_card(model_id) is not None,
        "model": model_id,
        "chat": {
            **_totals(chat),
            "items": [
                {
                    "message_id": a["message_id"],
                    "created_at": a["created_at"],
                    "model": a["model"],
                    "kind": a["cost"].get("kind"),
                    "usd": a["cost"].get("usd"),
                }
                for a in chat
            ],
        },
        "today": {
            "usd": round(sum(priced), 6),
            "answers": len(billed),
            "unpriced_answers": sum(
                r["usd"] is None or bool(r.get("partial")) for r in billed
            ),
            "chats": len({a["session_id"] for a in answered_today}),
            "since": start_utc.isoformat(),
        },
        "price_source": PRICE_SOURCE,
    }


def limit_refusal(db, model_id: Optional[str]) -> Optional[str]:
    """Why a turn on *model_id* must not start, or None when it may."""
    from gaia.llm.hybrid import candidate_models

    provider = next(
        filter(None, (cloud_provider(m) for m in candidate_models(model_id))), None
    )
    if provider is None:
        return None
    report = month_report(db)
    if report["state"] != "reached":
        return None
    from gaia.llm.inference_location import provider_phrase

    name = provider_phrase(provider)
    return (
        f"This month's cloud chats have cost about ${report['total_usd']:.2f} at "
        f"list price, which reaches your ${report['limit_usd']:.2f} monthly limit, "
        f"so GAIA stopped before sending this to {name}. To go on, raise the "
        "limit or allow more this month in Settings › Models › Model provider, or pick a model "
        "that runs on this PC."
    )


def price_list(provider: str) -> List[Dict[str, Any]]:
    """Every priced model a provider offers, recommended first, before connecting."""
    from gaia.llm.fireworks_known_models import offered_models
    from gaia.llm.recommended_models import rank

    if provider != "fireworks":
        return []
    out = []
    for name in offered_models():
        model_id = f"fireworks.{name}"
        ranked = rank(model_id)
        out.append(
            {
                "model": model_id,
                "name": name,
                "rank": ranked[0] if ranked else None,
                "note": ranked[1].note if ranked else None,
                "price": price_card(model_id),
            }
        )
    out.sort(key=lambda m: (m["rank"] is None, m["rank"] or 0, m["name"]))
    return out
