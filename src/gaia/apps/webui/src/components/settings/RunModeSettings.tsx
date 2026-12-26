// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { isServerDown } from '../../utils/serverDown';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, RotateCcw } from 'lucide-react';
import * as api from '../../services/api';
import { keepRunModes, lastConnectedModes, lastModels, lastProviders, lastRunModes, readModels, readProviders, readRunModes, rememberConnectedModes } from '../../services/modelReads';
import { requestErrorText } from '../../utils/requestErrors';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useChatStore } from '../../stores/chatStore';
import { cloudProviderName, displayModelName, syncModelAfterSettingChange, useModelStore } from '../../stores/modelStore';
import { MODE_ICONS, sameListedModel } from '../modelMeta';
import { useT } from '../../i18n/useT';
import { GATEWAY_PROVIDER, LOCAL_PROVIDER, providerName, runModeOfProvider, shownInModelMenus } from '../../utils/providerText';
import type { ProviderInfo, ProviderModel, RunMode, RunModeId, RunModesView } from '../../types';
import './RunModeSettings.css';

interface ModelList {
    models: ProviderModel[];
    error?: string;
}

interface Listed extends ModelList {
    provider: ProviderInfo;
    /** Its models have not been read yet, so nothing may be said about them. */
    pending: boolean;
}

const isConnected = (p: ProviderInfo) => !p.blocked && (!p.remote || !!p.models_discovered);

/** The run modes last read, unless the model in use has changed since. */
function knownModes(activeModel: string | null | undefined): RunModesView | null {
    const last = lastRunModes();
    const chat = last?.modes.find((m) => m.active)?.chat.model;
    return last && activeModel && chat && sameListedModel(chat, activeModel) ? last : null;
}

function knownLists(): Record<string, ModelList> {
    const ids = [LOCAL_PROVIDER, ...(lastProviders()?.providers ?? [])].map((p) => p.id);
    return Object.fromEntries(ids.flatMap((id) => {
        const last = lastModels(id);
        return last ? [[id, { models: last.models }]] : [];
    }));
}

const CLOUD_KEY_TARGET = '[data-settings-target="cloud-key"]';

/** Capabilities that only Full-featured (gaiapy) supports. */
const FULL_AGENT_ONLY = new Set(['speech_to_text']);

/** Local models a mode can run now: downloaded, and runnable on this PC. */
function usable(m: ProviderModel, remote: boolean): boolean {
    return m.available !== false && (remote || m.downloaded);
}

/**
 * Where GAIA runs: Local, AMD LLM Gateway and Cloud side by side, what serves each
 * capability, and Reset to defaults: the top of Settings › Models › Model provider.
 */
export function RunModeSettings() {
    const t = useT();
    const isFastAgent = useActiveAgentStore((s) => s.current) === 'gaiacpp';
    const openSettings = useChatStore((s) => s.openSettings);
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const turnRunning = useChatStore((s) => s.isStreaming);
    const activeModel = useModelStore((s) => s.active?.model);
    const lost = useModelStore((s) => !!s.active?.lost);
    useModelStore((s) => s.names); // re-render when friendly names arrive
    const [view, setView] = useState<RunModesView | null>(() => knownModes(activeModel));
    const [providers, setProviders] = useState<ProviderInfo[] | null>(() => lastProviders()?.providers ?? null);
    const [lists, setLists] = useState<Record<string, ModelList>>(knownLists);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [error, setError] = useState<{ mode: RunModeId; text: string } | null>(null);
    const [busy, setBusy] = useState<RunModeId | null>(null);
    const [connectedBefore] = useState(lastConnectedModes);
    const loads = useRef(0);
    const viewReads = useRef(0);

    // Each part lands on its own: the model server can take seconds to list its models.
    const load = useCallback(async (join: boolean) => {
        const run = ++loads.current;
        const viewRead = ++viewReads.current;
        const current = () => loads.current === run;
        setLoadError(null);
        const list = async (id: string) => {
            let next: ModelList;
            try {
                next = { models: (await readModels(id, join)).models };
                useModelStore.getState().rememberNames(next.models);
            } catch (err) {
                next = { models: [], error: requestErrorText(err) };
            }
            if (current()) setLists((prev) => ({ ...prev, [id]: next }));
        };
        try {
            await Promise.all([
                readRunModes(join).then((modes) => { if (viewReads.current === viewRead) setView(modes); }),
                list(LOCAL_PROVIDER.id),
                readProviders(join).then(({ providers: all }) => {
                    if (!current()) return;
                    setProviders(all);
                    rememberConnectedModes([...new Set(all.filter((p) => p.remote && p.models_discovered).map(runModeOfProvider))]);
                    return Promise.all(all.filter((p) => p.remote && shownInModelMenus(p) && isConnected(p)).map((p) => list(p.id)));
                }),
            ]);
        } catch (err) {
            if (current()) setLoadError(requestErrorText(err));
        }
    }, []);

    // A pick made anywhere else (the composer, a provider tab) moves the mode with it.
    const opened = useRef(false);
    useEffect(() => {
        void load(!opened.current);
        opened.current = true;
    }, [load, activeModel]);

    const change = async (mode: RunModeId, send: () => Promise<RunModesView>) => {
        setBusy(mode);
        setError(null);
        try {
            const next = await send();
            viewReads.current += 1;
            keepRunModes(next);
            setView(next);
            await syncModelAfterSettingChange(activeModel);
        } catch (err) {
            setError({ mode, text: requestErrorText(err) });
        } finally {
            setBusy(null);
        }
    };

    if (loadError) {
        return (
            <section className="run-mode-settings" aria-label={t('runMode.settings.title')} data-settings-target="run-mode">
                <p className="settings-error" role="alert">{t('runMode.settings.loadFailed', { reason: loadError })}</p>
                <button type="button" className="btn-secondary" onClick={() => void load(false)}>{t('runMode.settings.retry')}</button>
            </section>
        );
    }
    if (!view) {
        return <p className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.loading')}</p>;
    }

    const listed: Listed[] = (providers ?? [LOCAL_PROVIDER]).filter(shownInModelMenus).map((provider) => ({
        provider,
        models: [],
        ...(isConnected(provider) ? lists[provider.id] : undefined),
        pending: isConnected(provider) && !lists[provider.id],
    }));

    const card = (mode: RunMode) => {
        const cloud = mode.id !== 'local';
        const gateway = mode.id === 'gateway';
        const lists = listed.filter((l) => runModeOfProvider(l.provider) === mode.id);
        // The gateway shows only where this network reaches it, or while it is in use.
        if (gateway && lists.length === 0 && !mode.active && (providers || !connectedBefore.includes(mode.id))) return null;
        const blocked = cloud && lists.some((l) => l.provider.blocked);
        const connected = lists.filter((l) => !l.provider.remote || l.provider.models_discovered);
        const connectionUnknown = cloud && !providers;
        const waiting = connectionUnknown || connected.some((l) => l.pending);
        // Sized like the card it most likely becomes, so the page below doesn't jump.
        const checkingConnection = connectionUnknown && !mode.active && !connectedBefore.includes(mode.id);
        const needsKey = cloud && !blocked && !connectionUnknown && connected.length === 0;
        // A key is saved but found no models: rejected, or the provider didn't answer.
        const keyedProvider = needsKey ? lists.find((l) => l.provider.key_source)?.provider : undefined;
        const keyNotWorking = !!keyedProvider;
        const choices = connected.map((l) => ({ ...l, models: l.models.filter((m) => usable(m, cloud)) }));
        const current = choices.flatMap((l) => l.models).find((m) => sameListedModel(mode.chat.model, m.id));
        const listsLoaded = !waiting && connected.length > 0 && connected.every((l) => !l.error);
        const notDownloaded = !cloud && listsLoaded && !current;
        const canUse = !waiting && !blocked && !needsKey && !notDownloaded;
        const modeName = t(`runMode.${mode.id}`);
        const provider = mode.chat.provider_name ?? cloudProviderName(gateway ? GATEWAY_PROVIDER : 'fireworks');
        const keyProvider = gateway ? GATEWAY_PROVIDER : 'fireworks';
        const moreModelsProvider = cloud ? (connected[0]?.provider.id ?? keyProvider) : 'local';
        const Icon = MODE_ICONS[mode.id];
        const optionLabel = (m: ProviderModel) => {
            const base = m.display_name ?? displayModelName(m.id);
            const tags = [m.backend_untested && t.bare('setup.label.untestedBackend'), m.experimental && t.bare('setup.label.experimental')].filter(Boolean);
            const name = tags.length ? `${base} · ${tags.join(' · ')}` : base;
            if (m.rank) return t.bare('runMode.settings.recommended', { name });
            return m.tight ? t.bare('runMode.settings.tight', { name }) : name;
        };
        const selectId = `run-mode-chat-${mode.id}`;
        return (
            <section
                key={mode.id}
                className={`settings-card run-mode-card${mode.active && !lost ? ' is-active' : ''}`}
                aria-labelledby={`run-mode-${mode.id}`}
                data-run-mode={mode.id}
                aria-busy={waiting || undefined}
            >
                <div className="run-mode-card-head">
                    <h3 className="run-mode-card-title" id={`run-mode-${mode.id}`}>
                        <Icon size={15} aria-hidden="true" /> {modeName}
                        {mode.active && !lost && <span className="run-mode-badge">{t('runMode.settings.inUse')}</span>}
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
                            title={mode.chat.customized
                                ? t('runMode.settings.resetTitle', { name: mode.chat.default_display_name })
                                : t('runMode.settings.resetNothing')}
                            onClick={() => void change(mode.id, () => api.resetRunMode(mode.id))}
                        >
                            <RotateCcw size={13} aria-hidden="true" /> {t('runMode.settings.reset')}
                        </button>
                    </div>
                </div>
                <p className="settings-hint">
                    {t(`runMode.${mode.id}Note`)}
                </p>

                {blocked && (
                    <div className="settings-notice" role="status">
                        <p>{t('settings.privacy.localOnlyBlocked')}</p>
                        <button type="button" className="btn-secondary" onClick={() => openSettings('privacy')}>
                            {t('runMode.settings.openPrivacy')}
                        </button>
                    </div>
                )}
                {needsKey && (
                    <div className="settings-notice" role="status">
                        <p>{gateway ? t('runMode.settings.gatewayNotConnected')
                            : keyedProvider ? t('runMode.settings.keyNotWorking', { provider: providerName(t, keyedProvider) })
                            : t('runMode.settings.needsKey')}</p>
                        <button
                            type="button"
                            className="btn-secondary"
                            onClick={() => jumpToSetting({ section: 'model', target: CLOUD_KEY_TARGET }, keyProvider)}
                        >
                            {t(gateway ? 'runMode.settings.connect' : keyNotWorking ? 'runMode.settings.checkKey' : 'runMode.settings.addKey')}
                        </button>
                    </div>
                )}
                {checkingConnection && (
                    <div className="settings-notice" role="status">
                        <p>{t('settings.loading')}</p>
                        <button type="button" className="btn-secondary" disabled>
                            {t(gateway ? 'runMode.settings.connect' : 'runMode.settings.addKey')}
                        </button>
                    </div>
                )}
                {notDownloaded && (
                    <div className="settings-notice" role="status">
                        <p>{t('runMode.settings.notDownloaded', { name: mode.chat.display_name })}</p>
                        <button type="button" className="btn-secondary" onClick={() => openSettings('model', 'local')}>
                            {t('runMode.settings.download')}
                        </button>
                    </div>
                )}
                {/* A stopped model server is the page's one notice below; no raw copy here. */}
                {lists.filter((l) => { const e = l.error ?? l.provider.error; return !!e && !isServerDown(e); }).map((l) => (
                    <p key={l.provider.id} className="settings-error" role="alert">{l.error ?? l.provider.error}</p>
                ))}
                {error?.mode === mode.id && <p className="settings-error" role="alert">{error.text}</p>}

                {!needsKey && !checkingConnection && (<dl className="run-mode-rows">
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
                                            {waiting ? mode.chat.display_name : t.bare('runMode.settings.notListed', { name: mode.chat.display_name })}
                                        </option>
                                    )}
                                    {choices.map((l) => (cloud ? (
                                        <optgroup key={l.provider.id} label={l.provider.name}>
                                            {l.models.map((m) => <option key={m.id} value={m.id}>{optionLabel(m)}</option>)}
                                        </optgroup>
                                    ) : l.models.map((m) => <option key={m.id} value={m.id}>{optionLabel(m)}</option>)))}
                                </select>
                            ) : waiting ? (
                                <select id={selectId} className="settings-input" value="" disabled aria-busy="true">
                                    <option value="">{mode.chat.display_name}</option>
                                </select>
                            ) : (
                                <span className="run-mode-value" dir="auto">{mode.chat.display_name}</span>
                            )}
                            <button
                                type="button"
                                className="link-btn run-mode-more"
                                onClick={() => openSettings('model', moreModelsProvider)}
                            >
                                {t('runMode.settings.moreModels')}
                            </button>
                        </dd>
                    </div>
                    {mode.capabilities.map((c) => {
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
                    })}
                </dl>)}
            </section>
        );
    };

    return (
        <section className="run-mode-settings" aria-label={t('runMode.settings.title')} data-settings-target="run-mode">
            <p className="settings-pane-lede">{t('runMode.settings.lede')}</p>
            {turnRunning && <p className="settings-hint" role="status">{t('runMode.settings.turnRunning')}</p>}
            {view.modes.map(card)}
        </section>
    );
}
