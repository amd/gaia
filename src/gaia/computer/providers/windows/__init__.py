# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Windows providers.

Order matters: the engine tries providers in this order for each kind, so the
ones that call the operating system directly come before the one that operates
an app's own controls.
"""

from __future__ import annotations

from typing import Callable, List, Optional

from gaia.computer.model import Provider


def app_providers(hint_fn=None, *, defer_uia=False) -> List[Provider]:
    """Inventory needs no audio, display, media, settings or UIA probe."""
    from gaia.computer.providers.windows.apps import AppProvider
    from gaia.computer.providers.windows.controls import ControlProvider

    return [AppProvider(hint_fn=hint_fn), ControlProvider(defer_uia=defer_uia)]


def windows_providers(
    hint_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> List[Provider]:
    """Every Windows provider. Each one probes itself; the engine drops the rest.

    *hint_fn* maps an app key to a one-sentence note, e.g. that GAIA has a
    connector for that app and should use it first.
    """
    from gaia.computer.providers.windows.audio import AudioProvider
    from gaia.computer.providers.windows.display import DisplayProvider
    from gaia.computer.providers.windows.media import MediaProvider
    from gaia.computer.providers.windows.session import SessionProvider
    from gaia.computer.providers.windows.settings import SettingsProvider
    from gaia.computer.providers.windows.windows import WindowProvider

    return [
        SettingsProvider(),
        AudioProvider(),
        DisplayProvider(),
        MediaProvider(),
        SessionProvider(),
        WindowProvider(hint_fn=hint_fn),
        *app_providers(hint_fn),
    ]
