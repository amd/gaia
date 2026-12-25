// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import type { MessageKey } from '../../i18n/registry';

/**
 * What closing GAIA does to a download, as this PC is set: a browser tab leaves it
 * running, the desktop window hides, or quits GAIA where "keep running" is off.
 */
export function useCloseNote(): MessageKey {
    const tray = window.gaiaAPI?.tray;
    const [keepsRunning, setKeepsRunning] = useState<boolean | null>(null);
    useEffect(() => {
        if (!tray) return;
        let live = true;
        tray.getConfig()
            .then((cfg) => { if (live) setKeepsRunning(cfg.tray.minimizeToTray); })
            .catch((err: unknown) => console.warn('[SetupScreen] could not read what closing the window does', err));
        return () => { live = false; };
    }, [tray]);
    if (!tray) return 'setup.download.closeTab';
    if (keepsRunning === null) return 'setup.download.closeUnknown';
    return keepsRunning ? 'setup.download.closeHides' : 'setup.download.closeQuits';
}
