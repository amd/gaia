# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Usage panel: answers, tokens, speed and cost, on this PC and in the cloud."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import usage
from ..database import ChatDatabase
from ..dependencies import get_db

router = APIRouter(tags=["usage"])


class UsageTokens(BaseModel):
    answers: int
    tokens_in: int
    tokens_cached: int
    # Read by answers whose server didn't report reuse; priced at the cached rate.
    tokens_reuse_unknown: int
    tokens_out: int
    # Answers missing a token count, so the totals are a floor.
    uncounted: int


class CloudUsageTokens(UsageTokens):
    usd: float
    unpriced: int


class UsageTimeSplit(BaseModel):
    answers: int
    loading: Optional[float]
    model: Optional[float]
    tools: Optional[float]
    other: Optional[float]


class UsageModel(UsageTokens):
    model: Optional[str]
    local: bool
    place: Optional[str]
    tokens_per_second: Optional[float]
    first_token_seconds: Optional[float]
    usd: Optional[float]
    unpriced: int
    time: UsageTimeSplit


class UsageSpeedDay(BaseModel):
    date: str
    tokens_per_second: float
    answers: int
    slower: bool


class UsageSpeedSeries(BaseModel):
    model: str
    prompt_band: Literal["short", "medium", "long"]
    days: List[UsageSpeedDay]


class RateCard(BaseModel):
    model: str
    input: float
    cached: float
    output: float


class UsageDay(BaseModel):
    date: str
    local: UsageTokens
    cloud: UsageTokens


class UsageTotals(BaseModel):
    local: UsageTokens
    cloud: CloudUsageTokens


class UsageReport(BaseModel):
    days: int
    since: str
    by_day: List[UsageDay]
    totals: UsageTotals
    models: List[UsageModel]
    speed_by_day: List[UsageSpeedSeries]
    rate_cards: List[RateCard]
    price_source: str


@router.get("/api/usage", response_model=UsageReport)
def get_usage(
    days: int = Query(30, description="How many days back, ending today: 7, 30 or 90."),
    db: ChatDatabase = Depends(get_db),
):
    """Answers by day and by model, speed over time, and the rate cards for savings."""
    try:
        return usage.usage_report(db, days)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.delete("/api/usage")
def clear_usage(db: ChatDatabase = Depends(get_db)) -> Dict[str, int]:
    """Forget the usage history. Chats and their answers stay."""
    return {"cleared": db.clear_usage()}
