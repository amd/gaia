// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { ChevronRight } from 'lucide-react';
import { useT } from '../../i18n/useT';
import * as api from '../../services/api';
import { lastModels, readModels } from '../../services/modelReads';
import { useChatStore, type SettingsSection } from '../../stores/chatStore';
import { displayModelName, useModelStore } from '../../stores/modelStore';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { formatMemorySize, formatSize, ltrIn, totalMemory } from '../setup/format';
import { isServerDown } from './ErrorNotice';
import { restoreFailedText } from '../../utils/restoreNotice';
import { gpuNames } from '../../utils/modelLabels';
import { groupModels, sameModelId } from '../../utils/modelList.core';
import type { GpuMemoryStatus, PreflightReport, ProviderId, ProviderModel, SetupPlan } from '../../types';

interface Row {
    label: string;
    value: string | null;
    /** Where the row's setting lives; a row without one only reports. */
    section?: SettingsSection;
    /** The setting this row is about, inside that section. */
    target?: string;
    provider?: ProviderId;
    /** False when this PC or this model has no such setting to land on. */
    shown?: boolean;
}

/** Everything setup chose, each with its home in Settings, and setup again. */
export function SetupSettings() {
    const t = useT();
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const closeSettings = useChatStore((s) => s.closeSettings);
    const runSetupAgain = useChatStore((s) => s.runSetupAgain);
    const active = useModelStore((s) => s.active);
    const serverDown = useChatStore((s) => s.systemStatus?.lemonade_running === false);
    // The failed restore the main window's banner reports, when it is about the model in use.
    const restoreFailed = active?.restore?.status === 'failed' && !!active.model && active.restore.model_id === active.model;
    const restore = active?.restore;
    const chatFailure = restoreFailed && restore?.message
        ? restoreFailedText(t, { message: restore.message, model: restore.model, reason: restore.reason, reasonCode: restore.reason_code })
        : null;
    const chatUnusable = !serverDown && restoreFailed;
    const [plan, setPlan] = useState<SetupPlan | null>(null);
    const [hardware, setHardware] = useState<PreflightReport | null>(null);
    const [gpu, setGpu] = useState<GpuMemoryStatus | null>(null);
    const [gpuError, setGpuError] = useState<string | null>(null);
    const [localModels, setLocalModels] = useState<ProviderModel[] | null>(() => lastModels('local')?.models ?? null);
    const [error, setError] = useState<string | null>(null);
    const [asking, setAsking] = useState(false);

    useEffect(() => {
        api.getSetupPlan().then(setPlan).catch((err) => setError(err instanceof Error ? err.message : String(err)));
        api.getOnboardingPreflight().then(setHardware).catch((err) => setError(err instanceof Error ? err.message : String(err)));
        // Settings > Models > Model provider reports this failure under its own GPU memory heading.
        api.getGpuMemory().then((status) => setGpu(status ?? null)).catch((err) => setGpuError(err instanceof Error ? err.message : String(err)));
        readModels('local', true).then((r) => setLocalModels(r.models)).catch((err) => {
            setLocalModels(null);
            const text = err instanceof Error ? err.message : String(err);
            // A stopped model server is the status line's to report.
            if (!isServerDown(text)) setError(text);
        });
    }, []);

    // The plan's chat model is setup's local pick; a cloud user runs something else.
    const planned = plan?.catalog?.find((e) => e.id === plan.chat_model.id);
    // A local model's label is its raw id and an English place word; a cloud one names its provider.
    const activeName = active?.model ? (active.remote ? active.label ?? displayModelName(active.model) : displayModelName(active.model)) : null;
    const chatName = activeName ?? planned?.name ?? null;
    // The Models panel's Downloaded group, counted from the same list so the two can't disagree.
    const onThisPc = localModels ? groupModels(localModels, { query: '', provider: 'local', showAll: true, activeModel: active?.model }).onThisPc : null;
    const onThisPcGb = (onThisPc ?? []).reduce((sum, m) => sum + (m.size_gb ?? 0), 0);
    // Everything else setup downloaded (search, speech and image models), named so the disk use adds up.
    const others = onThisPc ? (plan?.catalog ?? []).filter((e) => e.downloaded && !onThisPc.some((m) => sameModelId(m.id, e.id))) : [];
    const othersGb = others.reduce((sum, e) => sum + (e.full_size_gb ?? 0), 0);
    const device = [...gpuNames(hardware), hardware?.npu_detected ? t('setup.checks.npu') : null].filter(Boolean).join(' · ');
    // The figures setup showed: memory models can use, of the PC's total.
    const shownTotal = totalMemory(plan?.system?.physical_memory, hardware?.ram_gb);
    const total = shownTotal && ltrIn(t.locale, shownTotal);
    const forModels = plan?.capacity_gb != null ? ltrIn(t.locale, formatMemorySize(plan.capacity_gb)) : null;
    const memory = forModels
        ? total ? t('settings.setup.memoryOf', { size: forModels, total }) : t('settings.setup.memoryFor', { size: forModels })
        : total;
    const groups: Array<{ title: string; rows: Row[] }> = [
        {
            title: t('settings.setup.where'),
            rows: [
                { label: t('settings.setup.chatRuns'), value: chatName, section: 'agent', target: '.model-in-use' },
                { label: t('settings.setup.cloudKeys'), value: null, section: 'model', target: '[data-settings-target="cloud-key"]', provider: 'fireworks' },
            ],
        },
        {
            title: t('setup.pc.step'),
            rows: [
                { label: t('settings.setup.detected'), value: [device, memory].filter(Boolean).join(' · ') || null },
                { label: t('settings.setup.server'), value: plan?.lemonade.mode === 'external' ? t('settings.setup.serverYours') : t('settings.setup.serverOwn'), section: 'advanced', target: '[data-settings-target="model-server"]' },
                { label: t('setup.gpu.title'), value: null, section: 'model', target: '#settings-gpu-title', provider: 'local', shown: !!gpu?.applies || (!!gpuError && !isServerDown(gpuError)) },
            ],
        },
        {
            title: t('setup.models.step'),
            rows: [
                { label: t('settings.setup.models'), value: onThisPc ? t('settings.setup.modelsValue', { n: String(onThisPc.length), size: ltrIn(t.locale, formatSize(onThisPcGb)) }) : null, section: 'model', target: '[data-settings-target="models-on-pc"]', provider: 'local' },
                { label: t('settings.setup.otherModels'), value: t('settings.setup.otherModelsValue', { names: others.map((e) => e.name).join(', '), size: ltrIn(t.locale, formatSize(othersGb)) }), shown: others.length > 0 },
                { label: t('settings.setup.context'), value: null, section: 'agent', target: '#ctx-size', shown: !!active?.model && !active.remote && active.downloaded !== false },
            ],
        },
        {
            title: t('settings.setup.after'),
            rows: [
                { label: t('settings.section.connectors'), value: null, section: 'connectors' },
                { label: t('settings.section.memory'), value: null, section: 'memory' },
                { label: t('settings.language'), value: null, section: 'general', target: '#ui-language' },
                { label: t('settings.setup.signIn'), value: null, section: 'general', target: '#desktop-startOnLogin', shown: !!window.gaiaAPI?.tray },
            ],
        },
    ];

    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.setup')}</h2>
            <p className="settings-hint">{t('settings.setup.lede')}</p>
            <div className="settings-setup-status">
                <span>
                    <strong>{t(serverDown ? 'settings.setup.serverDown' : chatUnusable ? 'settings.setup.chatUnusable' : 'settings.setup.ready')}</strong>
                    {chatUnusable && chatFailure && <span className="settings-hint"> <bdi>{chatFailure}</bdi>{' '}
                        <button type="button" className="link-btn" onClick={() => jumpToSetting({ section: 'model', target: '.settings-pane-title', from: 'setup' })}>
                            {t('model.restore.pick')}
                        </button>
                    </span>}
                    {chatName && !serverDown && !chatUnusable && <span className="settings-hint"> <bdi>{t('settings.setup.running', { name: chatName })}</bdi></span>}
                </span>
                <button type="button" className="btn-secondary" data-testid="setup-run-again" onClick={() => setAsking(true)}>
                    {t('settings.setup.runAgain')}
                </button>
            </div>
            {error && <p className="setup-error" role="alert">{error}</p>}
            {groups.map((g) => (
                <section key={g.title} className="settings-setup-group" aria-label={g.title}>
                    <h3 className="settings-label">{g.title}</h3>
                    {g.rows.filter((r) => r.shown !== false).map((r) => {
                        const text = (
                            <span>
                                <span className="settings-setup-row-label">{r.label}</span>
                                {r.value && <bdi className="settings-hint settings-setup-row-value">{r.value}</bdi>}
                            </span>
                        );
                        const to = r.section;
                        if (!to) return <div key={r.label} className="settings-setup-row is-fact">{text}</div>;
                        return (
                            <button key={r.label} type="button" className="settings-setup-row" onClick={() => jumpToSetting({ section: to, target: r.target ?? '.settings-pane-title', from: 'setup' }, r.provider)}>
                                {text}
                                <ChevronRight size={14} className="settings-setup-chevron" aria-hidden="true" />
                            </button>
                        );
                    })}
                </section>
            ))}
            {asking && (
                <ConfirmSheet
                    title={t('settings.setup.confirmTitle')}
                    confirmLabel={t('settings.setup.confirmYes')}
                    cancelLabel={t('setup.again.notNow')}
                    onConfirm={() => { setAsking(false); closeSettings(); runSetupAgain(true); }}
                    onCancel={() => setAsking(false)}
                >
                    <p>{t('settings.setup.confirmBody')}</p>
                </ConfirmSheet>
            )}
        </div>
    );
}
