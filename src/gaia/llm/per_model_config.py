# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Read and write a per-model setting kept as a map in ``config.json``.

``context_sizes`` and ``thinking_levels`` both map a model id to the user's
choice. Ids match the way Lemonade names models (``_model_ids_match``), so a
``user.`` prefix or a case difference finds the same entry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional


def per_model_value(
    key: str, model_id: Optional[str], *, path: Optional[Path] = None
) -> Optional[Any]:
    """What ``config.json``'s *key* map holds for *model_id*, or None."""
    if not model_id:
        return None
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match

    config = GaiaConfig.load() if path is None else GaiaConfig.load(path)
    for name, value in getattr(config, key).items():
        if _model_ids_match(name, model_id):
            return value
    return None


def set_per_model_value(
    key: str,
    model_id: str,
    value: Optional[Any],
    *,
    path: Optional[Path] = None,
) -> None:
    """Store *value* for *model_id* under *key*; None removes the entry.

    Any entry naming the same model under another spelling is replaced, and an
    emptied map is dropped from the file.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match

    def _apply(doc: Dict[str, Any]) -> None:
        values = {
            k: v
            for k, v in (doc.get(key) or {}).items()
            if not _model_ids_match(k, model_id)
        }
        if value is not None:
            values[model_id] = value
        if values:
            doc[key] = values
        else:
            doc.pop(key, None)

    if path is None:
        GaiaConfig.edit_doc(_apply)
    else:
        GaiaConfig.edit_doc(_apply, path)
