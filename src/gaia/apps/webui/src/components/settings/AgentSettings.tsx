// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { sameModelId, useModelStore } from '../../stores/modelStore';
import { log } from '../../utils/logger';
import { AgentChoice } from '../setup/AgentChoice';
import { ModelInUse } from './ModelInUse';
import type { ProviderModel } from '../../types';

/** Settings › Models: which agent program runs, and how it uses the model in use. */
export function AgentSettings() {
    const t = useT();
    const active = useModelStore((s) => s.active);
    const [row, setRow] = useState<ProviderModel | null>(null);
    const provider = active?.provider;
    const model = active?.model;

    // The in-use model's row carries its device and size.
    useEffect(() => {
        if (!provider || !model) return;
        let live = true;
        api.listProviderModels(provider)
            .then((r) => { if (live) setRow(r.models.find((m) => sameModelId(model, m.id)) ?? null); })
            .catch((err) => log.ui.warn('Could not read the model in use from its provider list', err));
        return () => { live = false; };
    }, [provider, model]);

    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.agent')}</h2>
            <AgentChoice inSettings />
            <ModelInUse row={sameModelId(row?.id, model) ? row : null} providerName={active?.provider_name ?? null} />
        </div>
    );
}
