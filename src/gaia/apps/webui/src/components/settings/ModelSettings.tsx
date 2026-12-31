// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { formatFitGb } from '../setup/format';
import { RadioGroup } from '../RadioGroup';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, Cloud, Cpu, Loader2, Plus, RotateCw, Trash2 } from 'lucide-react';
import * as api from '../../services/api';
import { ApiError } from '../../services/api';
import * as providersApi from '../../services/providersApi';
import { forgetModels, keepModels, lastModels, lastProviders, readModels, readProviders } from '../../services/modelReads';
import { isCloudNoModels, requestErrorText } from '../../utils/requestErrors';
import { useModelStore, displayModelName, distinctModelLabels, sameModelId, syncModelAfterSettingChange } from '../../stores/modelStore';
import { useChatStore } from '../../stores/chatStore';
import { useT, type Translate } from '../../i18n/useT';
import { FIREWORKS_PROVIDER, LOCAL_PROVIDER, providerName, providerNotice } from '../../utils/providerText';
import { setVisibleInterval } from '../../utils/visibleInterval';
import { AddCloudProvider } from './AddCloudProvider';
import { AddCustomModel } from './AddCustomModel';
import { ErrorNotice, isServerDown } from './ErrorNotice';
import { LocalModelsSections } from './LocalModelsSections';
import { ModelRow } from './ModelRow';
import { RunModeSettings } from './RunModeSettings';
import { useModelDownload } from '../../hooks/useModelDownload';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { SettingsDisclosure } from './SettingsDisclosure';
import { ADD_PROVIDER_TARGET } from './settingsGroups';
import { isDownloading } from '../modelMeta';
import { groupModels } from '../../utils/modelList.core';
import { modelServerHealth } from '../../services/statusPoll';
import '../ModelPicker.css';
import { CloudPrices } from './CloudPrices';
import { SpendingLimit } from './SpendingLimit';
import './CloudSpending.css';
import type { ProviderId, ProviderInfo, ProviderModel, ProviderModelsResponse } from '../../types';

const DOWNLOAD_POLL_MS = 2000;

function maskedKey(p: ProviderInfo, t: Translate): string {
    if (p.key_source === 'environment') return t('settings.key.setIn', { name: p.env_var ?? '' });
    return `••••••••••••••••••••${p.key_hint ? ` ${p.key_hint}` : ''}`;
}

function memoryText(r: ProviderModelsResponse): string | null {
    const budget = r.capacity_gb ?? r.memory_gb;
    return budget != null ? `${formatFitGb(budget)} (${r.memory_source})` : r.capacity_error ?? null;
}

/** Local, Fireworks AI, the AMD LLM Gateway or an added provider; keys and the model list — the TUI's /provider. */
export function ModelSettings() {
    const { requestDownload, downloadPrompt } = useModelDownload();
    const t = useT();
    const active = useModelStore((s) => s.active);
    const selectModel = useModelStore((s) => s.select);
    const refreshActive = useModelStore((s) => s.refresh);
    const rememberNames = useModelStore((s) => s.rememberNames);
    const serverHung = useChatStore((s) => !!s.systemStatus && modelServerHealth(s.systemStatus) === 'unresponsive');

    const [providers, setProviders] = useState<ProviderInfo[] | null>(() => lastProviders()?.providers ?? null);
    const [loadError, setLoadError] = useState<string | null>(null);
    const requested = useChatStore((s) => s.settingsProvider);
    const [chosen, setChosenProvider] = useState<ProviderId>(requested ?? active?.provider ?? 'local');
    // The Add provider tab is open instead of a provider's card.
    const [adding, setAdding] = useState(false);
    const [addingName, setAddingName] = useState<string>();
    const [confirmRemoveProvider, setConfirmRemoveProvider] = useState(false);
    // The question before GAIA sets the provider up on the user's own Lemonade Server.
    const [serverAsk, setServerAsk] = useState<string | null>(null);
    const setChosen = useCallback((id: ProviderId) => { setAdding(false); setChosenProvider(id); }, []);
    const [models, setModels] = useState<ProviderModel[] | null>(null);
    const [modelsError, setModelsError] = useState<string | null>(null);
    const [query, setQuery] = useState('');
    const [showAllFireworksModels, setShowAllFireworksModels] = useState(false);
    const [key, setKey] = useState('');
    const [replacingKey, setReplacingKey] = useState(false);
    const [confirmForget, setConfirmForget] = useState(false);
    const [amd, setAmd] = useState({ base_url: '', auth_header_name: '', auth_header_prefix: '' });
    const [busy, setBusy] = useState<string | null>(null);
    const [memory, setMemory] = useState<string | null>(null);
    const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
    // A notice that must outlive the tab switch that follows it (provider added or removed).
    const carriedNotice = useRef<{ ok: boolean; text: string } | null>(null);
    const [confirmRemove, setConfirmRemove] = useState<string | null>(null);
    const [justAdded, setJustAdded] = useState(false);
    const [downloadsSlot, setDownloadsSlot] = useState<HTMLDivElement | null>(null);

    // A connect waiting on an OS prompt stops once the user picks another provider or leaves.
    const chosenRef = useRef(chosen);
    chosenRef.current = chosen;
    const mounted = useRef(true);
    useEffect(() => {
        mounted.current = true;
        return () => { mounted.current = false; };
    }, []);

    // The tabs every install has, until the provider list answers.
    const tabs = providers ?? [LOCAL_PROVIDER, FIREWORKS_PROVIDER];
    // Local needs no key or connection, so its card doesn't wait for that list.
    const provider = (providers ?? (loadError ? [] : [LOCAL_PROVIDER])).find((p) => p.id === chosen) ?? null;
    const offline = (p: ProviderInfo | null) => p?.network?.reachable === false;
    const blocked = (p: ProviderInfo | null) => !!p?.blocked;
    // Off AMD's network the gateway is not offered, unless chat runs on it or its page is open.
    const hiddenOffNetwork = (p: ProviderInfo) => p.id === 'amd' && offline(p) && chosen !== p.id && active?.provider !== p.id;
    const connected = !!provider && !blocked(provider) && (!provider.remote || !!provider.models_discovered);

    const loadProviders = useCallback(async (join = false) => {
        setLoadError(null);
        try {
            const r = await readProviders(join);
            setProviders(r.providers);
            if (r.lemonade_error) setLoadError(r.lemonade_error);
        } catch (err) {
            setLoadError(err instanceof Error ? err.message : String(err));
        }
    }, []);

    // The user closed the OS unlock prompt; GAIA asks again only on this click.
    const retryKeyStore = useCallback(async () => {
        try {
            await api.retryKeyStore();
        } catch (err) {
            setLoadError(err instanceof Error ? err.message : String(err));
            return;
        }
        await loadProviders();
    }, [loadProviders]);

    const loadModels = useCallback(async (id: ProviderId, quiet = false) => {
        if (!quiet) {
            const last = lastModels(id);
            setModels(last?.models ?? null);
            if (last) setMemory(memoryText(last));
            setModelsError(null);
        }
        try {
            const r = await readModels(id, !quiet);
            // A list that arrives after the user switched tabs belongs to another provider.
            if (chosenRef.current !== id) return;
            rememberNames(r.models);
            setModels(r.models);
            setMemory(memoryText(r));
            if (r.blocked) setModelsError(t('settings.privacy.localOnlyBlocked'));
        } catch (err) {
            if (chosenRef.current !== id) return;
            if (!quiet) setModels(null);
            setModelsError(err instanceof Error ? err.message : String(err));
        }
    }, [rememberNames, t]);

    const refreshModels = useCallback(async () => {
        const id = chosen;
        setBusy('refresh');
        setModelsError(null);
        setNotice(null);
        try {
            const r = await providersApi.refreshProviderModels(id);
            keepModels(id, r);
            if (chosenRef.current !== id) return;
            rememberNames(r.models);
            setModels(r.models);
        } catch (err) {
            if (chosenRef.current !== id) return;
            const p = providers?.find((x) => x.id === id);
            setModelsError(isCloudNoModels(err) && p
                ? t('modelMenu.foundNoModels', { provider: providerName(t, p) })
                : requestErrorText(err));
        } finally {
            if (mounted.current) setBusy(null);
        }
    }, [chosen, providers, rememberNames, t]);

    useEffect(() => { void loadProviders(true); }, [loadProviders]);
    // Ask again while the OS keychain dialog is open, so answering it is enough.
    const awaitingPermission = !!providers?.some((p) => p.key_state === 'waiting_for_os_permission');
    useEffect(() => {
        if (!awaitingPermission) return;
        return setVisibleInterval(() => { void loadProviders(); }, DOWNLOAD_POLL_MS);
    }, [awaitingPermission, loadProviders]);
    const activeProvider = active?.provider;
    useEffect(() => { if (activeProvider && !requested) setChosen(activeProvider); }, [activeProvider, requested, setChosen]);
    // A link to the form for adding a provider opens it, since the form is on a tab of its own.
    const jump = useChatStore((s) => (s.settingsJump?.section === 'model' ? s.settingsJump : null));
    useEffect(() => {
        if (!jump) return;
        setAdding(jump.target === ADD_PROVIDER_TARGET);
        setAddingName(jump.addProvider);
    }, [jump]);
    useEffect(() => {
        setKey('');
        setReplacingKey(false);
        setConfirmForget(false);
        setNotice(carriedNotice.current);
        carriedNotice.current = null;
        setQuery('');
        setShowAllFireworksModels(false);
        setJustAdded(false);
        setConfirmRemoveProvider(false);
        setServerAsk(null);
    }, [chosen]);
    useEffect(() => {
        if (connected) void loadModels(chosen);
        else setModels(null);
    }, [chosen, connected, loadModels]);

    const connect = useCallback(async (allowServerChange = false) => {
        if (!provider) return;
        setBusy('connect');
        setNotice(null);
        setServerAsk(null);
        try {
            const allow = allowServerChange ? { allow_server_change: true } : {};
            const body = chosen === 'amd'
                ? { api_key: key || undefined, ...allow, ...Object.fromEntries(Object.entries(amd).filter(([, v]) => v !== '')) }
                : { api_key: key || undefined, ...allow };
            const movedOn = () => !mounted.current || chosenRef.current !== chosen;
            const r = await api.connectProviderWaitingForOs(
                chosen,
                body,
                (waiting) => { if (!movedOn()) setNotice({ ok: true, text: waiting }); },
                movedOn,
            );
            forgetModels(chosen);
            if (movedOn()) return;
            setKey('');
            setReplacingKey(false);
            setNotice({
                ok: true,
                text: r.remember_error
                    ? t('settings.key.sessionOnly', { reason: r.remember_error })
                    : r.known_models ? t('settings.key.knownModels', { name: provider.name })
                    : r.remembered ? t('settings.key.kept') : t('settings.key.connectedDone'),
            });
            await loadProviders();
        } catch (err) {
            if (mounted.current && chosenRef.current === chosen) {
                if (err instanceof ApiError && err.reason === 'users_server_ask') setServerAsk(err.detail);
                else setNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
            }
        } finally {
            if (mounted.current) setBusy(null);
        }
    }, [amd, chosen, key, loadProviders, provider, t]);

    const forget = useCallback(async () => {
        setBusy('forget');
        setConfirmForget(false);
        setNotice(null);
        try {
            await api.forgetProviderKey(chosen);
            forgetModels(chosen);
            setNotice({ ok: true, text: t('settings.key.cleared') });
            await loadProviders();
            await refreshActive();
        } catch (err) {
            setNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
        } finally {
            setBusy(null);
        }
    }, [chosen, loadProviders, refreshActive, t]);

    const providerAdded = useCallback(async (id: string, name: string) => {
        await loadProviders();
        carriedNotice.current = { ok: true, text: t('settings.providers.added', { name }) };
        setChosen(id);
    }, [loadProviders, setChosen, t]);

    const removeProvider = useCallback(async () => {
        if (!provider) return;
        const name = provider.name;
        const modelBefore = useModelStore.getState().active?.model;
        setBusy('remove-provider');
        setConfirmRemoveProvider(false);
        setNotice(null);
        try {
            await providersApi.removeProvider(provider.id);
            forgetModels(provider.id);
            await loadProviders();
            carriedNotice.current = { ok: true, text: t('settings.providers.removed', { name }) };
            setChosen('local');
            await syncModelAfterSettingChange(modelBefore);
        } catch (err) {
            setNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
        } finally {
            setBusy(null);
        }
    }, [loadProviders, provider, setChosen, t]);

    const use = useCallback(async (model: string) => {
        setBusy(model);
        setNotice(null);
        try {
            await selectModel(model);
            setNotice({ ok: true, text: t('settings.model.switched', { name: displayModelName(model) }) });
            await loadModels(chosen, true);
        } catch (err) {
            setNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
        } finally {
            setBusy(null);
        }
    }, [chosen, loadModels, selectModel, t]);

    const download = useCallback(async (model: string) => {
        setBusy(`dl:${model}`);
        setNotice(null);
        setJustAdded(false);
        try {
            if (!(await requestDownload(model))) return;
            await loadModels('local', true);
        } catch (err) {
            setNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
        } finally {
            setBusy(null);
        }
    }, [loadModels, requestDownload]);

    const remove = useCallback(async (model: string) => {
        const modelBefore = useModelStore.getState().active?.model;
        setBusy(`rm:${model}`);
        setNotice(null);
        try {
            const r = await api.removeCustomModel(model);
            setConfirmRemove(null);
            const removed = r.cleared.includes('last_model') ? 'settings.model.removedLast'
                : r.cleared.includes('default_model') ? 'settings.model.removedDefault' : 'settings.model.removed';
            setNotice({ ok: true, text: t(removed, { name: r.display_name }) });
            await loadModels('local', true);
            // Removing the model in use puts chat back on the default, which loads now.
            await syncModelAfterSettingChange(modelBefore);
        } catch (err) {
            setNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
        } finally {
            setBusy(null);
        }
    }, [loadModels, t]);

    const added = useCallback(async (name: string) => {
        setNotice({ ok: true, text: t('settings.model.added', { name }) });
        setJustAdded(true);
        await loadModels('local', true);
    }, [loadModels, t]);

    // Poll while a download runs so its row shows progress, then its new state.
    const anyDownloading = !!models?.some(isDownloading);
    // A finished download can be the model in use, so "Not downloaded" must clear.
    useEffect(() => {
        if (anyDownloading) return () => { void refreshActive(); };
    }, [anyDownloading, refreshActive]);
    useEffect(() => {
        if (chosen !== 'local' || !anyDownloading) return;
        return setVisibleInterval(() => { void loadModels('local', true); }, DOWNLOAD_POLL_MS);
    }, [anyDownloading, chosen, loadModels]);

    const { filtered, visibleRunnable, onThisPc, toDownload, unavailable, collapsed: fireworksCollapsed, hiddenCount } = useMemo(
        () => groupModels(models, { query, provider: chosen, showAll: showAllFireworksModels, activeModel: active?.model }),
        [models, query, chosen, showAllFireworksModels, active?.model],
    );
    const labels = distinctModelLabels(models ?? []);
    const searching = !!query.trim();
    const waitingText = serverHung ? t('settings.model.waitingServer') : t('settings.loading');
    const isCurrent = (m: ProviderModel) => sameModelId(active?.model, m.id);
    const local = provider?.id === 'local';
    const removing = confirmRemove ? (models ?? []).find((m) => m.id === confirmRemove) ?? null : null;

    const renderRow = (m: ProviderModel) => (
        <ModelRow
            key={m.id}
            model={m}
            label={labels[m.id]}
            current={isCurrent(m)}
            remote={!!provider?.remote}
            busy={busy}
            onUse={() => void use(m.id)}
            onDownload={() => void download(m.id)}
            onAskRemove={() => setConfirmRemove(m.id)}
            onNpuRecheck={() => void loadModels(chosen, true)}
        />
    );

    return (
        <div className="settings-pane">
            {downloadPrompt}
            <h2 className="settings-pane-title">{t('settings.section.model')}</h2>

            <RunModeSettings />

            <RadioGroup className="provider-tabs" aria-label={t('settings.model.whereRuns')}>
                {tabs.filter((p) => !hiddenOffNetwork(p)).map((p) => (
                    <button
                        key={p.id}
                        type="button"
                        role="radio"
                        aria-checked={!adding && chosen === p.id}
                        className={`provider-tab${!adding && chosen === p.id ? ' is-active' : ''}${offline(p) || blocked(p) ? ' is-disabled' : ''}`}
                        onClick={() => setChosen(p.id)}
                        disabled={(offline(p) || blocked(p)) && chosen !== p.id}
                        title={blocked(p) ? t('settings.privacy.localOnlyBlocked') : offline(p) ? t('setup.key.gatewayOff') : undefined}
                    >
                        {p.remote ? <Cloud size={14} aria-hidden="true" /> : <Cpu size={14} aria-hidden="true" />}
                        <span>{providerName(t, p)}</span>
                        {p.remote && p.models_discovered && <span className="provider-tab-dot" aria-label={t('settings.key.connectedDot')} />}
                    </button>
                ))}
                <button
                    type="button"
                    role="radio"
                    aria-checked={adding}
                    className={`provider-tab provider-tab-add${adding ? ' is-active' : ''}`}
                    onClick={() => { if (!adding) setAddingName(undefined); setAdding(true); setNotice(null); }}
                >
                    <Plus size={14} aria-hidden="true" />
                    <span>{t('settings.providers.add')}</span>
                </button>
            </RadioGroup>

            {adding && (
                <section className="settings-card" aria-label={t('settings.providers.addTitle')}>
                    <AddCloudProvider key={addingName ?? ''} startOn={addingName} taken={(providers ?? []).map((p) => p.id)} onAdded={(id, name) => void providerAdded(id, name)} />
                </section>
            )}

            {!provider && !loadError && (
                <p className="settings-hint" role="status"><Loader2 size={13} className="spin" /> {waitingText}</p>
            )}

            {loadError && (
                <ErrorNotice message={loadError} onRetry={() => { void loadProviders(); void loadModels(chosen, true); }} />
            )}

            {provider && !adding && (
                <section className="settings-card" aria-label={providerName(t, provider)}>
                    {provider.remote && <p className="settings-note"><bdi>{providerNotice(t, provider)}</bdi></p>}
                    {provider.custom && <p className="settings-hint">{t('settings.providers.unverified')}</p>}

                    {provider.custom && (
                        <div className="settings-field">
                            <div className="settings-row settings-row-between">
                                <span className="settings-label">{t('settings.providers.address')}</span>
                                <button
                                    type="button"
                                    className="btn-secondary"
                                    onClick={() => setConfirmRemoveProvider(true)}
                                    disabled={busy !== null}
                                >
                                    {busy === 'remove-provider' ? <Loader2 size={13} className="spin" /> : <Trash2 size={13} aria-hidden="true" />}{' '}
                                    {t('settings.providers.remove')}
                                </button>
                            </div>
                            <bdi dir="ltr" className="settings-hint">{provider.base_url}</bdi>
                        </div>
                    )}

                    <details className="settings-more">
                        <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.model.howItWorks')}</summary>
                        <p className="settings-hint">{t('settings.model.lede')}</p>
                        {local && <p className="settings-hint"><bdi>{providerNotice(t, provider)}</bdi></p>}
                        {local && <p className="settings-hint">{t('settings.model.devices')}</p>}
                        {local && memory && <p className="settings-hint">{t('settings.model.memory', { memory })}</p>}
                    </details>

                    {provider.remote && !provider.custom && !connected && (
                        <div className="settings-field">
                            <span className="settings-label">{t('settings.model.prices')}</span>
                            <CloudPrices provider={provider.id} />
                        </div>
                    )}

                    {blocked(provider) && (
                        <div className="settings-field">
                            <p className="settings-error" role="alert">{t('settings.privacy.localOnlyBlocked')}</p>
                        </div>
                    )}

                    {offline(provider) && (
                        <div className="settings-field">
                            <p className="settings-error" role="alert">{provider.network?.detail}</p>
                            <button type="button" className="btn-secondary" onClick={() => void loadProviders()}>
                                {t('settings.key.checkAgain')}
                            </button>
                        </div>
                    )}

                    {provider.remote && !offline(provider) && !blocked(provider) && (
                        <form
                            className="settings-field"
                            data-settings-target="cloud-key"
                            onSubmit={(e) => { e.preventDefault(); void connect(); }}
                        >
                            <div className="settings-row settings-row-between">
                                <span className="settings-label">{t('settings.key.title')}</span>
                                {provider.key_source && (
                                    <span className={`settings-key-status ${connected ? 'settings-ok' : 'settings-error'}`}>
                                        {connected ? t('settings.key.connected') : t('settings.key.notConnected')}
                                    </span>
                                )}
                            </div>
                            {!provider.key_source && provider.key_state === 'store_locked' && (
                                <span className="settings-hint" role="status">
                                    {t('settings.key.storeLocked')}{' '}
                                    <button type="button" className="link-btn" onClick={() => void retryKeyStore()}>
                                        {t('settings.key.unlockAgain')}
                                    </button>
                                </span>
                            )}
                            {!provider.key_source && provider.key_state !== 'store_locked' && (
                                <span className="settings-hint">
                                    {provider.key_state === 'waiting_for_os_permission'
                                        ? provider.key_message ?? t('settings.key.waitingOs')
                                        : t('settings.key.none')}
                                </span>
                            )}
                            {provider.id === 'amd' && (!provider.key_source || replacingKey) && (
                                <div className="settings-grid">
                                    <input
                                        className="settings-input"
                                        placeholder={t('settings.key.gatewayPlaceholder')}
                                        value={amd.base_url}
                                        onChange={(e) => setAmd({ ...amd, base_url: e.target.value })}
                                        aria-label={t('settings.key.gatewayUrl')}
                                    />
                                    <input
                                        className="settings-input"
                                        placeholder={t('settings.key.headerPlaceholder')}
                                        value={amd.auth_header_name}
                                        onChange={(e) => setAmd({ ...amd, auth_header_name: e.target.value })}
                                        aria-label={t('settings.key.headerName')}
                                    />
                                </div>
                            )}
                            {provider.key_source && !replacingKey ? (
                                <div className="settings-row">
                                    <input
                                        className="settings-input settings-key-masked"
                                        readOnly
                                        value={maskedKey(provider, t)}
                                        aria-label={t('settings.key.savedAria', { name: provider.name })}
                                    />
                                    {!connected && (
                                        <button type="submit" className="btn-primary" disabled={busy !== null}>
                                            {busy === 'connect' ? <Loader2 size={13} className="spin" /> : null}
                                            {t('settings.key.reconnect')}
                                        </button>
                                    )}
                                    {(provider.key_source !== 'environment' || provider.key_from_gaia_env) && (
                                        <>
                                            <button type="button" className="btn-secondary" onClick={() => setReplacingKey(true)} disabled={busy !== null}>{t('settings.key.replace')}</button>
                                            {provider.key_source !== 'environment' && (
                                                <button
                                                    type="button"
                                                    className="btn-secondary settings-key-remove"
                                                    onClick={() => setConfirmForget(true)}
                                                    disabled={busy !== null}
                                                    aria-label={t('settings.key.remove')}
                                                    title={t('settings.key.remove')}
                                                >
                                                    <Trash2 size={14} aria-hidden="true" />
                                                </button>
                                            )}
                                        </>
                                    )}
                                </div>
                            ) : (
                                <div className="settings-row">
                                    <input
                                        className="settings-input"
                                        type="password"
                                        autoComplete="off"
                                        spellCheck={false}
                                        autoFocus={replacingKey}
                                        value={key}
                                        onChange={(e) => setKey(e.target.value)}
                                        placeholder={replacingKey ? t('settings.key.pasteNew') : t('settings.key.paste')}
                                        aria-label={t('settings.key.fieldAria', { name: provider.name })}
                                    />
                                    <button type="submit" className="btn-primary" disabled={busy !== null || (!key && (replacingKey || !provider.custom))}>
                                        {busy === 'connect' ? <Loader2 size={13} className="spin" /> : null}
                                        {replacingKey ? t('settings.key.save') : t('settings.key.connect')}
                                    </button>
                                    {replacingKey && (
                                        <button type="button" className="btn-secondary" onClick={() => { setKey(''); setReplacingKey(false); }} disabled={busy !== null}>
                                            {t('settings.key.cancel')}
                                        </button>
                                    )}
                                </div>
                            )}
                            {provider.key_source && !connected && !provider.error && !replacingKey && (
                                <p className="settings-hint">{t('settings.key.notConnectedHint', { name: provider.name })}</p>
                            )}
                            {provider.error && <p className="settings-error" role="alert">{provider.error}</p>}
                        </form>
                    )}

                    {notice?.ok && <p className="settings-ok" role="status">{notice.text}</p>}
                    {notice && !notice.ok && <ErrorNotice message={notice.text} />}

                    {provider.known_models && (
                        <p className="settings-hint" role="status">
                            {t('settings.key.knownList', { name: provider.name })}
                        </p>
                    )}

                    {local && <div className="models-downloads-slot" ref={setDownloadsSlot} />}

                    {connected && (
                        <div className="settings-field">
                            <div className="settings-row settings-row-between">
                                <span className="settings-label">{t('settings.model.models')}</span>
                                {provider.remote && (
                                    <button
                                        type="button"
                                        className="btn-secondary"
                                        onClick={() => void refreshModels()}
                                        disabled={busy !== null}
                                    >
                                        <RotateCw size={13} className={busy === 'refresh' ? 'spin' : undefined} aria-hidden="true" />{' '}
                                        {busy === 'refresh' ? t('settings.model.refreshing') : t('settings.model.refresh')}
                                    </button>
                                )}
                            </div>
                            {(models?.length ?? 0) > 6 && (
                                <input
                                    className="settings-input"
                                    type="search"
                                    value={query}
                                    onChange={(e) => setQuery(e.target.value)}
                                    placeholder={t('settings.model.search')}
                                    aria-label={t('settings.model.search')}
                                />
                            )}
                            {modelsError && !(loadError && isServerDown(modelsError)) && <ErrorNotice message={modelsError} />}
                            {!models && !modelsError && <p className="settings-hint" role="status"><Loader2 size={13} className="spin" /> {waitingText}</p>}
                            {models && filtered.length === 0 && !modelsError && (
                                <p className="settings-hint">{searching || !local ? t('settings.model.noMatch') : t('settings.model.noModels')}</p>
                            )}
                            {local ? (
                                <>
                                    {onThisPc.length > 0 && (
                                        <SettingsDisclosure title={t('settings.model.groupDownloaded')} count={onThisPc.length} defaultOpen forceOpen={searching} targetId="models-on-pc">
                                            <ul className="model-list">{onThisPc.map(renderRow)}</ul>
                                        </SettingsDisclosure>
                                    )}
                                    {toDownload.length > 0 && (
                                        <SettingsDisclosure
                                            title={t('settings.model.groupAvailable')}
                                            count={toDownload.length}
                                            defaultOpen={onThisPc.length === 0}
                                            forceOpen={searching || justAdded || toDownload.some(isDownloading)}
                                            targetId="models-to-download"
                                        >
                                            <ul className="model-list">{toDownload.map(renderRow)}</ul>
                                        </SettingsDisclosure>
                                    )}
                                </>
                            ) : (
                                <ul className="model-list">{visibleRunnable.map(renderRow)}</ul>
                            )}
                            {fireworksCollapsed && hiddenCount > 0 && (
                                <button
                                    type="button"
                                    className="btn-secondary"
                                    onClick={() => setShowAllFireworksModels(true)}
                                >
                                    {t('settings.model.showAll')}
                                </button>
                            )}
                            {!local && showAllFireworksModels && !searching && (models ?? []).some((m) => m.rank !== null) && (
                                <button
                                    type="button"
                                    className="btn-secondary"
                                    onClick={() => setShowAllFireworksModels(false)}
                                >
                                    {t('settings.model.showRecommended')}
                                </button>
                            )}
                            {unavailable.length > 0 && (
                                <SettingsDisclosure title={t('settings.model.groupUnavailable')} count={unavailable.length} forceOpen={searching}>
                                    <ul className="model-list">{unavailable.map(renderRow)}</ul>
                                </SettingsDisclosure>
                            )}
                        </div>
                    )}

                    {local && connected && (
                        <SettingsDisclosure title={t('settings.custom.title')} targetId="model-from-link">
                            <AddCustomModel onAdded={(name) => void added(name)} />
                        </SettingsDisclosure>
                    )}

                    {local && connected && <LocalModelsSections downloadsSlot={downloadsSlot} />}

                    {provider.remote && provider.id !== 'amd' && <SpendingLimit />}
                </section>
            )}
            {removing && (
                <ConfirmSheet
                    title={t('settings.models.removeTitle', { name: labels[removing.id] ?? removing.id })}
                    confirmLabel={removing.downloaded ? t('settings.model.removeDownload') : t('settings.models.remove')}
                    cancelLabel={t('settings.models.keep')}
                    danger
                    onConfirm={() => { setConfirmRemove(null); void remove(removing.id); }}
                    onCancel={() => setConfirmRemove(null)}
                >
                    {removing.downloaded && <p>{t('settings.model.removeDownloadBody')}</p>}
                </ConfirmSheet>
            )}
            {confirmRemoveProvider && provider?.custom && (
                <ConfirmSheet
                    title={t('settings.providers.removeAsk', { name: provider.name })}
                    confirmLabel={t('settings.providers.remove')}
                    cancelLabel={t('settings.models.keep')}
                    danger
                    onConfirm={() => void removeProvider()}
                    onCancel={() => setConfirmRemoveProvider(false)}
                >
                    <p>{t('settings.providers.removeBody', { name: provider.name })}</p>
                </ConfirmSheet>
            )}
            {serverAsk && provider && (
                <ConfirmSheet
                    title={t('settings.key.serverAskTitle', { name: provider.name })}
                    confirmLabel={t('settings.key.serverAskConfirm')}
                    cancelLabel={t('settings.key.cancel')}
                    onConfirm={() => void connect(true)}
                    onCancel={() => setServerAsk(null)}
                >
                    <p><bdi>{serverAsk}</bdi></p>
                </ConfirmSheet>
            )}
            {confirmForget && provider && (
                <ConfirmSheet
                    title={t('settings.key.removeAsk')}
                    confirmLabel={t('settings.key.remove')}
                    cancelLabel={t('settings.models.keep')}
                    danger
                    onConfirm={() => void forget()}
                    onCancel={() => setConfirmForget(false)}
                >
                    <p>{t('settings.key.removeBody', { name: provider.name })}</p>
                </ConfirmSheet>
            )}
        </div>
    );
}
