// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { useT } from '../../i18n/useT';
import { ComputerUseControl } from '../ComputerUseControl';
import type { ComputerUseView } from '../../types';

/** Whether setup shows the step: where a person can turn it on here, or it is already on. */
export function offeredInSetup(view: ComputerUseView, desktopApp: boolean): boolean {
    return view.level !== 'off' || (!view.unavailable && desktopApp);
}

/**
 * Setup's optional last step. Closed and off by default: starting to chat
 * without opening it leaves computer use off.
 */
export function ComputerUseStep() {
    const t = useT();
    const [view, setView] = useState<ComputerUseView | null>(null);
    const [failed, setFailed] = useState(false);
    const shown = failed || (!!view && offeredInSetup(view, !!window.gaiaAPI?.computerUse));
    return (
        <details className="setup-optional" hidden={!shown} data-testid="setup-computer-use">
            <summary>
                <ChevronDown size={14} className="setup-optional-chevron" aria-hidden="true" />
                <span id="setup-computer-use-title">{t('computerUse.setup.title')}</span>
                {view && <span className="setup-optional-state">{t(`computerUse.level.${view.level}.name`)}</span>}
            </summary>
            <p className="setup-hint">{t('computerUse.lede')}</p>
            <ComputerUseControl labelledBy="setup-computer-use-title" onView={setView} onLoadError={() => setFailed(true)} />
        </details>
    );
}
