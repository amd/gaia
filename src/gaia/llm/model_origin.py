# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Whether a saved model id is a cloud model, from what GAIA recorded about it.

Lemonade lists a cloud model only while its provider is registered, so once the
provider is gone the list can no longer tell ``venice.some-model`` from a local
model with a dot in its name. This module answers from records instead: the
provider saved with a pick, the model Cloud last ran on, and the cloud answers
in the chat history. With no record the answer is "can't tell", never "local".
"""

from __future__ import annotations

import re
from typing import Iterable, Literal, Optional

Place = Literal["cloud", "local"]

#: What Lemonade accepts as a provider name, so ``Qwen3.5-2B`` names none.
_PROVIDER_RE = re.compile(r"[a-z0-9][a-z0-9_-]*", re.ASCII)
#: ``last_provider`` values that name no ``<provider>.<model>`` namespace, and
#: the prefix Lemonade gives local models the user added.
_NOT_A_NAMESPACE = frozenset({"local", "lemonade", "claude", "hybrid", "user"})

_answered: frozenset = frozenset()


def provider_prefix(model_id: Optional[str]) -> Optional[str]:
    """The part of *model_id* that would name its provider, or None when none could."""
    prefix, dot, rest = (model_id or "").partition(".")
    if not dot or not rest or prefix in _NOT_A_NAMESPACE:
        return None
    return prefix if _PROVIDER_RE.fullmatch(prefix) else None


def remember_cloud_answers(providers: Iterable[str]) -> None:
    """Note the *providers* that answered chats on this PC, per the chat history."""
    global _answered
    _answered = _answered | frozenset(p for p in providers if p)


def recorded_cloud_provider(model_id: Optional[str]) -> Optional[str]:
    """The provider GAIA recorded for *model_id*'s namespace, connected now or not.

    Raises:
        GaiaConfigError: config.json exists but can't be read.
    """
    prefix = provider_prefix(model_id)
    if prefix is None:
        return None
    from gaia.llm.lemonade_client import is_listed_local_model

    if is_listed_local_model(model_id):
        return None
    from gaia.config import GaiaConfig
    from gaia.llm import lemonade_client

    # A provider still serving other models here is one, whatever became of this model.
    if prefix in _answered or any(
        m.startswith(f"{prefix}.") for m in lemonade_client._CLOUD_MODELS
    ):
        return prefix

    config = GaiaConfig.load()
    if config.last_provider == prefix:
        return prefix
    # Only a model that ran in the cloud is ever saved in these.
    remote = [(config.run_profiles.get("cloud") or {}).get("chat")]
    remote += [p.get("chat") for p in config.remote_profiles.values()]
    return prefix if any(provider_prefix(m) == prefix for m in remote) else None


def model_place(model_id: Optional[str]) -> Optional[Place]:
    """``cloud``, ``local``, or None when GAIA can't tell; asks no server."""
    from gaia.llm.lemonade_client import (
        cloud_model_provider,
        find_model_requirement,
        is_cloud_model,
        is_listed_local_model,
    )

    if is_cloud_model(model_id) or cloud_model_provider(model_id):
        return "cloud"
    if (
        provider_prefix(model_id) is None
        or find_model_requirement(model_id) is not None
        or is_listed_local_model(model_id)
    ):
        return "local"
    return None
