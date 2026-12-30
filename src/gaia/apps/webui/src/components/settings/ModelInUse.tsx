// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../../i18n/useT';
import { useChatStore } from '../../stores/chatStore';
import { useModelStore, displayModelName } from '../../stores/modelStore';
import { GATEWAY_PROVIDER } from '../../utils/providerText';
import { lostModelText } from '../../utils/lostModel';
import { LostModelActions } from '../LostModelActions';
import { ctxLabel } from '../modelMeta';
import { ContextCap } from './ContextCap';
import { ModelContextSize } from './ModelContextSize';
import { ModelThinkingLevel } from './ModelThinkingLevel';
import type { ProviderModel } from '../../types';

interface Props {
    /** The in-use model's row, once a list held it; carries its device and size. */
    row: ProviderModel | null;
    providerName: string | null;
}

/** The answer to "what am I using?": the model, what it runs on, and its context size. Models are picked under Model provider. */
export function ModelInUse({ row, providerName }: Props) {
    const t = useT();
    const active = useModelStore((s) => s.active);
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const readError = useModelStore((s) => s.error);
    const model = active?.model ?? null;
    const remote = !!active?.remote;
    const lost = active?.lost;
    const title = t(lost ? 'settings.model.lastPickedTitle' : 'settings.model.inUseTitle');
    const gateway = active?.provider === GATEWAY_PROVIDER;
    const downloaded = active?.downloaded ?? row?.downloaded;
    const state = remote ? null
        : row?.state === 'loaded' ? t('settings.model.loaded')
        : downloaded === true ? t('settings.model.downloaded')
        : downloaded === false ? t('settings.model.notDownloaded')
        : null;
    const device = row?.placement?.device;

    return (
        <section className="settings-card model-in-use" aria-label={title}>
            <span className="model-in-use-label">{title}</span>
            {model ? (
                <bdi className="model-in-use-name" title={model}>{row?.display_name || active?.display_name || displayModelName(model)}</bdi>
            ) : active || readError ? (
                <span className="settings-hint">{t('settings.model.noneInUse')}</span>
            ) : (
                <span className="settings-hint">{t('settings.loading')}</span>
            )}
            {active?.config_error && <p className="settings-error" role="alert"><bdi>{active.config_error}</bdi></p>}
            {lost && (
                <>
                    <p className="settings-error" role="alert">{lostModelText(t, lost)}</p>
                    <div className="model-in-use-actions">
                        <LostModelActions
                            lost={lost}
                            className="btn-secondary"
                            onPick={() => jumpToSetting({ section: 'model', target: '[data-settings-target="run-mode"]' })}
                        />
                    </div>
                </>
            )}
            {model && !lost && !remote && row?.available === false && (
                <p className="settings-error" role="alert">{t('settings.model.inUseCantRun')}</p>
            )}
            {model && !lost && (
                <span className="model-chips">
                    {remote && !gateway && <span className="model-badge is-device">{t('settings.model.cloud')}</span>}
                    {remote && providerName && <bdi className="model-badge is-ready">{providerName}</bdi>}
                    {device && <span className="model-badge is-device">{device.toUpperCase()}</span>}
                    {state && <span className={`model-badge ${row?.state === 'loaded' ? 'is-loaded' : 'is-ready'}`}>{state}</span>}
                    {row?.fits === true && <span className="model-badge is-fit">{t('settings.model.fits')}</span>}
                    {!!row?.size_gb && <bdi dir="ltr" className="model-badge is-size">{row.size_gb} GB</bdi>}
                    {remote && !!row?.context_length && (
                        <span className="model-badge is-ready">{t('settings.model.contextChip', { size: ctxLabel(row.context_length) })}</span>
                    )}
                </span>
            )}
            {model && !lost && !remote && active?.downloaded !== false && <ModelContextSize model={model} />}
            {model && <ContextCap key={model} model={model} cloud={remote && !lost} />}
            {model && !lost && !remote && active?.downloaded !== false && <ModelThinkingLevel key={'thinking-' + model} model={model} />}
        </section>
    );
}
