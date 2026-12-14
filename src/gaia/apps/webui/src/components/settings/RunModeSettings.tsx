// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useEffect, useState } from 'react';
import { Cloud, Cpu, Loader2, RotateCcw, Split } from 'lucide-react';
import * as api from '../../services/api';
import { requestErrorText } from '../../utils/requestErrors';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useChatStore } from '../../stores/chatStore';
import { cloudProviderName, displayModelName, syncModelAfterSettingChange, useModelStore } from '../../stores/modelStore';
import { sameListedModel } from '../modelMeta';
import { useT } from '../../i18n/useT';
import type { HybridPolicy, ProviderInfo, ProviderModel, RunMode, RunModeId, RunModesView } from '../../types';
import './RunModeSettings.css';

interface Listed {
    provider: ProviderInfo;
    models: ProviderModel[];
    error?: string;
}

const CLOUD_KEY_TARGET = '[data-settings-target="cloud-key"]';
const MODE_ICONS = { local: Cpu, hybrid: Split, cloud: Cloud } as const;

/** Capabilities that only Full-featured (gaiapy) supports. */
const FULL_AGENT_ONLY = new Set(['speech_to_text', 'images']);

/** Local models a mode can run now: downloaded, and runnable on this PC. */
function usable(m: ProviderModel, remote: boolean): boolean {
    return m.available !== false && (remote || m.downloaded);
}

/** Where GAIA runs: each mode side by side, what serves each capability, and Reset to defaults. */
export function RunModeSettings() {
    const t = useT();
    const isFastAgent = useActiveAgentStore((s) => s.current) === 'gaiacpp';
    const openSettings = useChatStore((s) => s.openSettings);
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const turnRunning = useChatStore((s) => s.isStreaming);
    const activeModel = useModelStore((s) => s.active?.model);
    useModelStore((s) => s.names); // re-render when friendly names arrive
    const [view, setView] = useState<RunModesView | null>(null);
    const [listed, setListed] = useState<Listed[]>([]);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [error, setError] = useState<{ mode: RunModeId; text: string } | null>(null);
    const [busy, setBusy] = useState<RunModeId | null>(null);

    const load = useCallback(async () => {
        setLoadError(null);
        try {
            const [modes, { providers }] = await Promise.all([api.getRunModes(), api.listProviders()]);
            const lists = await Promise.all(providers
                // A cloud provider is listed once connected; Fireworks always, so its key can be asked for.
                .filter((p) => !p.remote || p.models_discovered || p.id === 'fireworks')
                .map(async (provider): Promise<Listed> => {
                    if (provider.blocked || (provider.remote && !provider.models_discovered)) return { provider, models: [] };
                    try {
                        return { provider, models: (await api.listProviderModels(provider.id)).models };
                    } catch (err) {
                        return { provider, models: [], error: requestErrorText(err) };
                    }
                }));
            useModelStore.getState().rememberNames(lists.flatMap((l) => l.models));
            setListed(lists);
            setView(modes);
        } catch (err) {
            setLoadError(requestErrorText(err));
        }
    }, []);

    // A pick made anywhere else (the composer, Agent & model) moves the mode with it.
    useEffect(() => { void load(); }, [load, activeModel]);

    const change = async (mode: RunModeId, send: () => Promise<RunModesView>) => {
        setBusy(mode);
        setError(null);
        try {
            setView(await send());
            await syncModelAfterSettingChange(activeModel);
        } catch (err) {
            setError({ mode, text: requestErrorText(err) });
        } finally {
            setBusy(null);
        }
    };

    const title = <h2 className="settings-pane-title">{t('settings.section.mode')}</h2>;
    if (loadError) {
        return (
            <div className="settings-pane">
                {title}
                <p className="settings-error" role="alert">{t('runMode.settings.loadFailed', { reason: loadError })}</p>
                <button type="button" className="btn-secondary" onClick={() => void load()}>{t('runMode.settings.retry')}</button>
            </div>
        );
    }
    if (!view) {
        return <p className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.loading')}</p>;
    }

    /** Whether a Local (cloud=false) or Cloud chat model can be used, and the models it can switch to. */
    const readiness = (cloud: boolean, chatModel: string) => {
        const lists = listed.filter((l) => l.provider.remote === cloud);
        const blocked = cloud && lists.some((l) => l.provider.blocked);
        const connected = lists.filter((l) => !l.provider.remote || l.provider.models_discovered);
        const needsKey = cloud && !blocked && connected.length === 0;
        // A key is saved but found no models: rejected, or the provider is listing none.
        const keyNotWorking = needsKey && lists.some((l) => l.provider.key_source);
        const choices = connected.map((l) => ({ ...l, models: l.models.filter((m) => usable(m, cloud)) }));
        const current = choices.flatMap((l) => l.models).find((m) => sameListedModel(chatModel, m.id));
        const listsLoaded = connected.length > 0 && connected.every((l) => !l.error);
        const notDownloaded = !cloud && listsLoaded && !current;
        return { lists, blocked, needsKey, keyNotWorking, choices, current, notDownloaded, ok: !blocked && !needsKey && !notDownloaded };
    };

    type Readiness = ReturnType<typeof readiness>;

    /** What stands in the way of using a mode, each with the one button that fixes it. */
    const notices = (r: Readiness, localName: string | null) => (
        <>
            {r.blocked && (
                <div className="settings-notice" role="status">
                    <p>{t('settings.privacy.localOnlyBlocked')}</p>
                    <button type="button" className="btn-secondary" onClick={() => openSettings('privacy')}>
                        {t('runMode.settings.openPrivacy')}
                    </button>
                </div>
            )}
            {r.needsKey && (
                <div className="settings-notice" role="status">
                    <p>{t(r.keyNotWorking ? 'runMode.settings.keyNotWorking' : 'runMode.settings.needsKey')}</p>
                    <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => jumpToSetting({ section: 'model', target: CLOUD_KEY_TARGET }, 'fireworks')}
                    >
                        {t(r.keyNotWorking ? 'runMode.settings.checkKey' : 'runMode.settings.addKey')}
                    </button>
                </div>
            )}
            {r.notDownloaded && localName && (
                <div className="settings-notice" role="status">
                    <p>{t('runMode.settings.notDownloaded', { name: localName })}</p>
                    <button type="button" className="btn-secondary" onClick={() => openSettings('model', 'local')}>
                        {t('runMode.settings.download')}
                    </button>
                </div>
            )}
            {r.lists.filter((l) => l.error || l.provider.error).map((l) => (
                <p key={l.provider.id} className="settings-error" role="alert">{l.error ?? l.provider.error}</p>
            ))}
        </>
    );

    const capabilityRows = (mode: RunMode, provider: string) => mode.capabilities.map((c) => {
        const fastAgentOff = isFastAgent && FULL_AGENT_ONLY.has(c.id);
        const fastAgentKeywordDocs = isFastAgent && c.id === 'documents';
        const unavailable = fastAgentOff ? 'fast_agent' : c.unavailable;
        const cloudNote = !fastAgentOff && !fastAgentKeywordDocs ? c.cloud_note : null;
        return (
            <div className="run-mode-row" key={c.id}>
                <dt>{t(`runMode.cap.${c.id}`)}</dt>
                <dd>
                    {fastAgentKeywordDocs ? (
                        <span className="run-mode-value">{t('runMode.documents.keywordOnly')}</span>
                    ) : unavailable || !c.model ? (
                        <span className="run-mode-value is-off">{t(`runMode.unavailable.${unavailable ?? 'platform'}`)}</span>
                    ) : (
                        <span className="run-mode-value">
                            {t('runMode.settings.onThisPc')} · <bdi dir="ltr">{c.display_name}</bdi>
                        </span>
                    )}
                    {c.settings && !unavailable && (
                        <button type="button" className="link-btn run-mode-more" onClick={() => openSettings(c.settings!)}>
                            {t('runMode.settings.change')}
                        </button>
                    )}
                    {cloudNote && (
                        <span className="run-mode-why">{t(`runMode.cloudWhy.${cloudNote}`, { provider })}</span>
                    )}
                </dd>
            </div>
        );
    });

    const head = (mode: RunMode, canUse: boolean, resetTitle: string) => {
        const Icon = MODE_ICONS[mode.id];
        return (
            <div className="run-mode-card-head">
                <h3 className="run-mode-card-title" id={`run-mode-${mode.id}`}>
                    <Icon size={15} aria-hidden="true" /> {t(`runMode.${mode.id}`)}
                    {mode.active && <span className="run-mode-badge">{t('runMode.settings.inUse')}</span>}
                </h3>
                <div className="run-mode-card-actions">
                    {!mode.active && (
                        <button
                            type="button"
                            className="btn-primary"
                            disabled={!canUse || turnRunning || busy !== null}
                            onClick={() => void change(mode.id, () => api.selectRunMode(mode.id))}
                        >
                            {busy === mode.id && <Loader2 size={13} className="spin" aria-hidden="true" />}
                            {t(`runMode.settings.use.${mode.id}`)}
                        </button>
                    )}
                    <button
                        type="button"
                        className="btn-secondary"
                        disabled={!mode.chat.customized || busy !== null || (mode.active && turnRunning)}
                        title={mode.chat.customized ? resetTitle : t('runMode.settings.resetNothing')}
                        onClick={() => void change(mode.id, () => api.resetRunMode(mode.id))}
                    >
                        <RotateCcw size={13} aria-hidden="true" /> {t('runMode.settings.reset')}
                    </button>
                </div>
            </div>
        );
    };

    /** Every model a Hybrid side can use: downloaded local ones, then each cloud provider's. */
    const hybridChoices = listed
        .filter((l) => !l.provider.blocked && (!l.provider.remote || l.provider.models_discovered))
        .map((l) => ({ ...l, models: l.models.filter((m) => usable(m, l.provider.remote)) }))
        .filter((l) => l.models.length > 0);

    const optionLabel = (m: ProviderModel) => {
        const base = m.display_name ?? displayModelName(m.id);
        const name = m.backend_untested ? `${base} · ${t.bare('setup.label.untestedBackend')}` : base;
        if (m.rank) return t.bare('runMode.settings.recommended', { name });
        return m.tight ? t.bare('runMode.settings.tight', { name }) : name;
    };

    const hybridCard = (mode: RunMode) => {
        const routing = mode.routing!;
        const needsAgent = mode.unavailable === 'agent';
        const sides = [
            { key: 'weak' as const, entry: routing.weak, label: 'runMode.settings.hybridWeak' as const, hint: 'runMode.settings.hybridWeakHint' as const },
            { key: 'strong' as const, entry: routing.strong, label: 'runMode.settings.hybridStrong' as const, hint: 'runMode.settings.hybridStrongHint' as const },
        ];
        const ready = sides.map((side) => readiness(side.entry.remote, side.entry.model));
        // Both sides may use one provider: its key or Local only is said once.
        const cloudIssue = ready.find((r, i) => sides[i].entry.remote && (r.blocked || r.needsKey));
        const policyId = 'run-mode-hybrid-policy';
        return (
            <section
                key={mode.id}
                className={`settings-card run-mode-card${mode.active ? ' is-active' : ''}`}
                aria-labelledby={`run-mode-${mode.id}`}
                data-run-mode={mode.id}
            >
                {head(mode, !needsAgent && ready.every((r) => r.ok), t('runMode.settings.hybridResetTitle'))}
                <p className="settings-hint">{t('runMode.settings.hybridLede')}</p>
                {needsAgent && (
                    <div className="settings-notice" role="status">
                        <p>{t('runMode.settings.hybridNeedsAgent')}</p>
                        <button type="button" className="btn-secondary" onClick={() => openSettings('model')}>
                            {t('runMode.settings.openAgent')}
                        </button>
                    </div>
                )}
                {cloudIssue && notices({ ...cloudIssue, notDownloaded: false }, null)}
                {sides.map((side, i) => !side.entry.remote && ready[i].notDownloaded && (
                    <Fragment key={side.key}>
                        {notices({ ...ready[i], blocked: false, needsKey: false, lists: [] }, side.entry.display_name)}
                    </Fragment>
                ))}
                {error?.mode === mode.id && <p className="settings-error" role="alert">{error.text}</p>}

                <dl className="run-mode-rows">
                    {sides.map((side) => {
                        const selectId = `run-mode-hybrid-${side.key}`;
                        const current = hybridChoices.flatMap((l) => l.models).find((m) => sameListedModel(side.entry.model, m.id));
                        return (
                            <div className="run-mode-row" key={side.key}>
                                <dt><label htmlFor={selectId}>{t(side.label)}</label></dt>
                                <dd>
                                    <select
                                        id={selectId}
                                        className="settings-input"
                                        value={current?.id ?? ''}
                                        disabled={busy !== null}
                                        onChange={(e) => void change(mode.id, () => api.updateHybrid({ [side.key]: e.target.value }))}
                                    >
                                        {!current && (
                                            <option value="" disabled>
                                                {t.bare('runMode.settings.notListed', { name: side.entry.display_name })}
                                            </option>
                                        )}
                                        {hybridChoices.map((l) => (
                                            <optgroup
                                                key={l.provider.id}
                                                label={l.provider.remote ? l.provider.name : t.bare('runMode.settings.groupThisPc')}
                                            >
                                                {l.models.map((m) => <option key={m.id} value={m.id}>{optionLabel(m)}</option>)}
                                            </optgroup>
                                        ))}
                                    </select>
                                    <span className="run-mode-why">{t(side.hint)}</span>
                                </dd>
                            </div>
                        );
                    })}
                    <div className="run-mode-row">
                        <dt><label htmlFor={policyId}>{t('runMode.settings.policy')}</label></dt>
                        <dd>
                            <select
                                id={policyId}
                                className="settings-input"
                                value={routing.policy}
                                disabled={busy !== null}
                                onChange={(e) => void change(mode.id, () => api.updateHybrid({ policy: e.target.value as HybridPolicy }))}
                            >
                                {routing.policies.map((p) => (
                                    <option key={p} value={p}>{t.bare(`runMode.policy.${p}`)}</option>
                                ))}
                            </select>
                        </dd>
                    </div>
                    {capabilityRows(mode, cloudProviderName('fireworks'))}
                </dl>
            </section>
        );
    };

    const card = (mode: RunMode) => {
        if (mode.id === 'hybrid') return hybridCard(mode);
        const cloud = mode.id === 'cloud';
        const r = readiness(cloud, mode.chat.model);
        const { choices, current } = r;
        const provider = mode.chat.provider_name ?? cloudProviderName('fireworks');
        const selectId = `run-mode-chat-${mode.id}`;
        return (
            <section
                key={mode.id}
                className={`settings-card run-mode-card${mode.active ? ' is-active' : ''}`}
                aria-labelledby={`run-mode-${mode.id}`}
                data-run-mode={mode.id}
            >
                {head(mode, r.ok, t('runMode.settings.resetTitle', { name: mode.chat.default_display_name }))}
                <p className="settings-hint">
                    {cloud ? t('runMode.settings.cloudLede', { provider }) : t('runMode.localNote')}
                </p>
                {notices(r, mode.chat.display_name)}
                {error?.mode === mode.id && <p className="settings-error" role="alert">{error.text}</p>}

                <dl className="run-mode-rows">
                    <div className="run-mode-row">
                        <dt><label htmlFor={selectId}>{t('runMode.settings.chat')}</label></dt>
                        <dd>
                            {choices.some((l) => l.models.length > 0) ? (
                                <select
                                    id={selectId}
                                    className="settings-input"
                                    value={current?.id ?? ''}
                                    disabled={busy !== null || (mode.active && turnRunning)}
                                    onChange={(e) => void change(mode.id, () => api.updateRunMode(mode.id, e.target.value))}
                                >
                                    {!current && (
                                        <option value="" disabled>
                                            {t.bare('runMode.settings.notListed', { name: mode.chat.display_name })}
                                        </option>
                                    )}
                                    {choices.map((l) => (cloud ? (
                                        <optgroup key={l.provider.id} label={l.provider.name}>
                                            {l.models.map((m) => <option key={m.id} value={m.id}>{optionLabel(m)}</option>)}
                                        </optgroup>
                                    ) : l.models.map((m) => <option key={m.id} value={m.id}>{optionLabel(m)}</option>)))}
                                </select>
                            ) : (
                                <span className="run-mode-value" dir="auto">{mode.chat.display_name}</span>
                            )}
                            <button
                                type="button"
                                className="link-btn run-mode-more"
                                onClick={() => openSettings('model', cloud ? 'fireworks' : 'local')}
                            >
                                {t('runMode.settings.moreModels')}
                            </button>
                        </dd>
                    </div>
                    {capabilityRows(mode, provider)}
                </dl>
            </section>
        );
    };

    return (
        <div className="settings-pane">
            {title}
            <p className="settings-pane-lede">{t('runMode.settings.lede')}</p>
            {turnRunning && <p className="settings-hint" role="status">{t('runMode.settings.turnRunning')}</p>}
            {view.modes.map(card)}
        </div>
    );
}
