// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';
import type { LostModel } from '../types';
import { ADD_PROVIDER_TARGET } from './settings/settingsGroups';

interface Props {
    lost: LostModel;
    className: string;
    onPick: () => void;
    /** Runs before either button acts. */
    onUse?: () => void;
}

/** The ways out of a lost model: reconnect its provider, where that can help, or pick another. */
export function LostModelActions({ lost, className, onPick, onUse }: Props) {
    const t = useT();
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const code = lost.reason_code;
    const gone = code === 'provider_gone' && lost.provider_name ? lost.provider_name : undefined;
    return (
        <>
            {(code === 'provider_gone' || code === 'not_found') && (
                <button
                    type="button"
                    className={className}
                    onClick={() => { onUse?.(); jumpToSetting({ section: 'model', target: ADD_PROVIDER_TARGET, addProvider: gone }); }}
                >
                    {gone ? t('model.lost.reconnect', { provider: gone }) : t('model.lost.connect')}
                </button>
            )}
            <button type="button" className={className} onClick={() => { onUse?.(); onPick(); }}>
                {t('model.restore.pick')}
            </button>
        </>
    );
}
