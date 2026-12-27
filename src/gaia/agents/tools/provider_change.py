# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Send a change to a mail or calendar provider, and read what became of it.

The one place that decides it. A provider that answered no, or was never
reached, did nothing. A connection that broke once the request was out, or a
408 or 5xx, leaves the outcome unknown, so the person is told to look.
"""

from __future__ import annotations

from typing import Any, Type

import httpx

from gaia.agents.base.tool_outcome import note_change


def send_change(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    provider: str,
    where: str,
    check: str,
    failed: Type[Exception],
    unknown: Type[Exception],
    **request: Any,
) -> httpx.Response:
    """The provider's answer to one change, sent once and never retried.

    Args:
        provider: Its name, for the errors.
        where: The request as the errors name it.
        check: Where the person can see whether it took effect.
        failed: Raised when the request never went out.
        unknown: Raised when it may have taken effect.

    Returns:
        The response, unless it leaves the outcome unknown. The caller reads a refusal its own way.
    """
    try:
        response = client.request(method, url, **request)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
        raise failed(
            f"Could not reach {provider} for {where} ({type(exc).__name__}), so the "
            "request never went out. Check network connectivity, then retry."
        ) from exc
    except httpx.HTTPError as exc:
        note_change(where, sure=False)
        raise unknown(
            f"The connection to {provider} failed during {where} "
            f"({type(exc).__name__}), so GAIA can't tell whether it took effect. "
            f"Check {check} before trying again."
        ) from exc
    if response.status_code == 408 or response.status_code >= 500:
        note_change(where, sure=False)
        raise unknown(
            f"{provider} answered {response.status_code} during {where}, so GAIA "
            f"can't tell whether it took effect. Check {check} before trying again."
        )
    if response.is_success:
        note_change(where)
    return response
