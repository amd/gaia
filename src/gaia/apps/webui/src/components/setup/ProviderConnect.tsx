// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Check, Cloud, Eye, EyeOff, Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import * as providersApi from '../../services/providersApi';
import { forgetProviders } from '../../services/modelReads';
import { shortModelName, useModelStore } from '../../stores/modelStore';
import { useT } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/registry';
import { RadioGroup } from '../RadioGroup';
import { CloudPrices } from '../settings/CloudPrices';
import { CustomProviderFields, NO_CUSTOM_FIELDS, PROVIDER_PRESETS, addProviderBody, customReady, type CustomFields, type ProviderPreset } from '../providers/customProvider';
import { FIREWORKS_KEYS_URL, GATEWAY_GUIDE_URL } from './keyLinks';
import { SetupFooter } from './SetupFooter';
import { SetupHead } from './SetupHead';
import type { ProviderInfo, ProviderModel } from '../../types';

/** The list's last row: any OpenAI-compatible API, by name and address. */
export const OTHER_PROVIDER = '__other__';

/** A provider connected on this screen, and the model chat will use. */
export interface Connected {
    provider: string;
    name: string;
    model: string;
    models: ProviderModel[];
}

type Stage = 'idle' | 'key' | 'models' | 'model';

interface Entry {
    id: string;
    name: string;
    info?: ProviderInfo;
    preset?: ProviderPreset;
    other?: boolean;
}

const GATEWAY_NAME = 'AMD LLM Gateway';
const FIREWORKS_NAME = 'Fireworks AI';

/** The rows of "Use a cloud model": Fireworks, providers already added, presets, and any other API. */
function cloudEntries(providers: ProviderInfo[]): Entry[] {
    const info = (id: string) => providers.find((p) => p.id === id);
    return [
        { id: 'fireworks', name: info('fireworks')?.name ?? FIREWORKS_NAME, info: info('fireworks') },
        ...providers.filter((p) => p.custom && p.remote).map((p) => ({ id: p.id, name: p.name, info: p })),
        ...PROVIDER_PRESETS.filter((p) => !info(p.id)).map((p) => ({ id: p.id, name: p.name, preset: p })),
        { id: OTHER_PROVIDER, name: '', other: true },
    ];
}

/** The user's own server already serves this provider, so no key is asked for. */
export function serverHasProvider(usersServer: boolean, info: ProviderInfo | undefined): boolean {
    return usersServer && !!info?.registered && !!info.models_discovered
        && (info.key_source === 'lemonade' || info.key_source === 'environment');
}

/** A missing key and a key the OS has yet to release need different instructions. */
export function gatewayKeyStatus(info?: ProviderInfo): MessageKey | null {
    if (info?.key_state === 'waiting_for_os_permission') return 'settings.key.waitingOs';
    if (info?.key_state === 'store_locked') return 'settings.key.storeLocked';
    if (info?.key_source === 'stored') return 'setup.plan.gatewayWhy.saved';
    return info?.key_source ? 'setup.plan.gatewayWhy.available' : null;
}

/** Retry the provider read without picking the surrounding card or submitting the form. */
export function GatewayKeyRetry({ onRetry }: { onRetry: () => void }) {
    const t = useT();
    return (
        <p className="setup-hint" id="setup-key-status" role="status">
            {t('setup.key.gatewayCheckFailed')}{' '}
            <button type="button" className="link-btn" onClick={(e) => { e.stopPropagation(); onRetry(); }}>
                {t('setup.key.checkAgain')}
            </button>
        </p>
    );
}

function isAbort(err: unknown): boolean {
    return err instanceof DOMException && err.name === 'AbortError';
}

const STAGE_TEXT: Record<Exclude<Stage, 'idle'>, MessageKey> = {
    key: 'setup.key.testing',
    models: 'setup.key.readingModels',
    model: 'setup.key.choosingModel',
};

interface Props {
    /** The gateway's own screen, or the list of third-party providers. */
    mode: 'gateway' | 'cloud';
    providers: ProviderInfo[];
    /** The row picked when the screen opens. */
    initial: string | null;
    /** GAIA uses a Lemonade Server the user runs. */
    usersServer: boolean;
    /** The cloud model chat uses now, kept picked when its provider is. */
    inUse: { provider: string; model: string | null } | null;
    /** Null until the backend has said whether the gateway answers. */
    gatewayReachable: boolean | null;
    keyReadFailed: boolean;
    connected: Connected | null;
    onConnected: (c: Connected) => void;
    /** A provider row was picked. */
    onChoose: (id: string) => void;
    onBack: () => void;
    /** Continue: the only way on, so setup's run starts when the user says so. */
    onContinue: (c: Connected) => void;
    /** The provider list changed (a provider was added), so read it again. */
    onProvidersChanged: () => void;
    onRecheckGateway: () => void;
    runGoing: boolean;
    /** Shown above the buttons in both states, e.g. the memory and search row. */
    extra?: ReactNode;
}

/** Connect the AMD LLM Gateway, or a third-party provider: key, live status, Cancel, then Continue. */
export function ProviderConnect({
    mode, providers, initial, usersServer, inUse, gatewayReachable, keyReadFailed, connected, onConnected, onChoose, onBack, onContinue,
    onProvidersChanged, onRecheckGateway, runGoing, extra,
}: Props) {
    const t = useT();
    const selectModel = useModelStore((s) => s.select);
    const gateway = mode === 'gateway';
    const entries: Entry[] = gateway
        ? [{ id: 'amd', name: providers.find((p) => p.id === 'amd')?.name ?? GATEWAY_NAME, info: providers.find((p) => p.id === 'amd') }]
        : cloudEntries(providers);
    const [sel, setSel] = useState<string>(() => (gateway ? 'amd' : initial && entries.some((e) => e.id === initial) ? initial : 'fireworks'));
    const entry = entries.find((e) => e.id === sel) ?? entries[0];
    const adding = !!entry.preset || !!entry.other;
    const info = entry.info;
    const anyBlocked = providers.some((p) => p.remote && p.blocked);
    const blockedRow = (e: Entry) => (e.info ? !!e.info.blocked : anyBlocked);
    const blocked = blockedRow(entry);
    const offline = gateway && gatewayReachable === false;
    const serverHas = !adding && serverHasProvider(usersServer, info);
    const [ask, setAsk] = useState<string | null>(null);
    const asksKey = adding || !serverHas || ask !== null;
    const savedKey = info?.key_source === 'stored' || info?.key_source === 'lemonade';
    const envKey = !usersServer && info?.key_source === 'environment' && info.key_hint ? info : undefined;
    const keyStatus = gateway && !envKey ? gatewayKeyStatus(info) : null;
    const [key, setKey] = useState('');
    const [showKey, setShowKey] = useState(false);
    const [fields, setFields] = useState<CustomFields>(NO_CUSTOM_FIELDS);
    const [pick, setPick] = useState<string | null>(() => (inUse?.provider === sel ? inUse.model : null));
    const [listDefault, setListDefault] = useState<string | null>(null);
    const [stage, setStage] = useState<Stage>('idle');
    const [waiting, setWaiting] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [switching, setSwitching] = useState(false);
    const abort = useRef<AbortController | null>(null);
    useEffect(() => () => abort.current?.abort(), []);
    const busy = stage !== 'idle';
    const shown = connected && connected.provider === sel ? connected : null;
    const name = entry.other ? fields.name.trim() : entry.name;

    const switchTo = (id: string) => {
        if (busy || id === sel) return;
        setSel(id);
        setAsk(null);
        setError(null);
        setKey('');
        setPick(inUse?.provider === id ? inUse.model : null);
        setListDefault(null);
        if (providers.some((p) => p.id === id)) onChoose(id);
    };

    const connect = useCallback(async () => {
        if (abort.current || runGoing) return;
        const ctrl = new AbortController();
        abort.current = ctrl;
        const live = () => !ctrl.signal.aborted;
        setError(null);
        setWaiting(null);
        setStage('key');
        try {
            let id = sel;
            let label = entry.name;
            if (adding) {
                const added = await providersApi.addProvider(addProviderBody(entry.preset ?? null, fields, key, ask !== null), ctrl.signal);
                id = added.id;
                label = added.name;
                onProvidersChanged();
            } else {
                await api.connectProviderWaitingForOs(
                    id,
                    { api_key: (asksKey && key.trim()) || undefined, ...(ask !== null ? { allow_server_change: true } : {}) },
                    (message) => { if (live()) setWaiting(message); },
                    () => !live(),
                    ctrl.signal,
                );
            }
            forgetProviders();
            if (!live()) return;
            setWaiting(null);
            setStage('models');
            const { models } = await api.listProviderModels(id, ctrl.signal);
            if (!live()) return;
            setStage('model');
            // The row shown as chosen; a provider with no price list takes its top pick.
            const wanted = pick ?? listDefault;
            const chosen = wanted ? models.find((m) => m.id === wanted) : models.find((m) => m.rank === 1) ?? models[0];
            if (!chosen) throw new Error(wanted ? t('setup.key.modelNotOffered', { model: shortModelName(wanted) }) : t('setup.key.noModels'));
            await selectModel(chosen.id);
            if (!live()) return;
            setKey('');
            setAsk(null);
            setFields(NO_CUSTOM_FIELDS);
            setSel(id);
            setStage('idle');
            onConnected({ provider: id, name: label, model: chosen.id, models });
        } catch (err) {
            // Cancel already put the form back; nothing to say.
            if (!live() || isAbort(err)) return;
            setStage('idle');
            setWaiting(null);
            if (err instanceof api.ApiError && err.reason === 'users_server_ask' && ask === null) setAsk(err.detail);
            else setError(err instanceof Error ? err.message : String(err));
        } finally {
            if (abort.current === ctrl) abort.current = null;
        }
    }, [adding, ask, asksKey, entry, fields, key, listDefault, onConnected, onProvidersChanged, pick, runGoing, sel, selectModel, t]);

    const cancel = () => {
        const ctrl = abort.current;
        abort.current = null;
        ctrl?.abort();
        setStage('idle');
        setWaiting(null);
        setError(null);
        // An add the server finished anyway shows up as a row, not as a name already taken.
        if (adding) onProvidersChanged();
    };

    const changeModel = async (model: string) => {
        if (!shown) return;
        setSwitching(true);
        setError(null);
        try {
            await selectModel(model);
            onConnected({ ...shown, model });
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSwitching(false);
        }
    };

    const title: MessageKey = gateway ? 'setup.gateway.title' : 'setup.key.title';
    const ready = !busy && !blocked && !offline && !runGoing && (!adding || customReady(entry.preset ?? null, fields));
    const keyLabel = name ? t('setup.key.labelFor', { provider: name }) : t('settings.providers.key');

    const form = (
        <>
            {sel === 'fireworks' && !serverHas && !blocked && (
                <p className="setup-hint setup-key-get"><a href={FIREWORKS_KEYS_URL} target="_blank" rel="noreferrer">{t('setup.key.getOne')}</a></p>
            )}
            {gateway && !serverHas && !blocked && (
                <p className="setup-hint"><a href={GATEWAY_GUIDE_URL} target="_blank" rel="noreferrer">{t('setup.key.gatewayHelp')}</a></p>
            )}
            {sel === 'fireworks' && !blocked && (
                <CloudPrices provider="fireworks" limit={3} picked={pick} onPick={setPick} onDefault={setListDefault} pickDisabled={busy || runGoing} quiet />
            )}
            {entry.other && !blocked && <CustomProviderFields fields={fields} onChange={setFields} busy={busy} idPrefix="setup-provider" />}
            {usersServer && serverHas && ask === null && (
                <p className="setup-hint" role="status">{t('setup.key.serverHas', { name })}</p>
            )}
            {ask !== null && (
                <div className="setup-hint" role="status">
                    <p>{t('setup.key.serverAskShort', { name })}</p>
                    <details className="dl-details">
                        <summary>{t('setup.progress.details')}</summary>
                        <p><bdi>{ask}</bdi></p>
                    </details>
                </div>
            )}
            {asksKey && !blocked && (
                <>
                    <label className="setup-key-label" htmlFor="setup-key-input">{keyLabel}</label>
                    <div className="setup-row setup-key-row">
                        <input
                            id="setup-key-input"
                            className="settings-input"
                            type={showKey ? 'text' : 'password'}
                            dir="ltr"
                            autoComplete="off"
                            spellCheck={false}
                            value={key}
                            readOnly={busy}
                            onChange={(e) => setKey(e.target.value)}
                            aria-describedby={adding ? 'setup-key-blank' : keyStatus ? 'setup-key-status' : undefined}
                            placeholder={keyStatus ? undefined : t.bare(savedKey ? 'setup.key.placeholder' : 'setup.key.placeholderNew')}
                        />
                        <button type="button" className="btn-secondary setup-key-show" aria-label={t(showKey ? 'setup.key.hide' : 'setup.key.show')} title={t(showKey ? 'setup.key.hide' : 'setup.key.show')} onClick={() => setShowKey((s) => !s)}>
                            {showKey ? <EyeOff size={14} aria-hidden="true" /> : <Eye size={14} aria-hidden="true" />}
                        </button>
                    </div>
                    {adding && <p className="setup-hint" id="setup-key-blank">{t('settings.providers.keyBlank')}</p>}
                    {gateway && keyReadFailed ? <GatewayKeyRetry onRetry={onRecheckGateway} /> : keyStatus && (
                        <p className="setup-hint" id="setup-key-status" role="status">
                            {t.compose((say) => {
                                const status = say(keyStatus);
                                if (info?.key_state === 'store_locked') {
                                    return `${status} ${say('setup.key.retryLocked', { action: say('setup.key.connect') })}`;
                                }
                                return info?.key_source ? `${status} ${say('setup.key.testAvailable')}` : status;
                            })}
                        </p>
                    )}
                </>
            )}
            {envKey && !key && (
                <p className="setup-hint" role="status">{t('setup.key.foundEnv', { name: envKey.name, hint: envKey.key_hint ?? '' })}</p>
            )}
            {extra}
            {busy && (
                <p className="setup-hint setup-connect-stage" role="status">
                    <Loader2 size={13} className="spin" aria-hidden="true" /> {waiting ?? t(stage === 'key' && !asksKey ? 'setup.key.connecting' : STAGE_TEXT[stage as Exclude<Stage, 'idle'>])}
                </p>
            )}
            {error && <p className="setup-error" role="alert"><bdi>{error}</bdi></p>}
            <SetupFooter>
                {busy
                    ? <button type="button" className="btn-secondary" onClick={cancel}>{t('setup.progress.cancel')}</button>
                    : <button type="button" className="btn-secondary" onClick={onBack}>{t('setup.back')}</button>}
                <button type="submit" form="setup-key-form" className="btn-primary" disabled={!ready}>
                    {busy && <Loader2 size={13} className="spin" aria-hidden="true" />} {t(ask !== null ? 'setup.key.serverAskConfirm' : asksKey ? 'setup.key.connect' : 'setup.key.connectNoKey')}
                </button>
            </SetupFooter>
        </>
    );

    const done = shown && (
        <>
            <p className="setup-ok setup-key-accepted" role="status">
                <Check size={14} aria-hidden="true" /> {t('setup.key.connected', { provider: shown.name, model: shortModelName(shown.model) })}
            </p>
            {shown.models.length > 1 && (
                <>
                    <label className="setup-key-label" htmlFor="setup-model-pick">{t('setup.key.model')}</label>
                    <select id="setup-model-pick" className="settings-input setup-model-pick" value={shown.model} disabled={switching || runGoing} onChange={(e) => void changeModel(e.target.value)}>
                        {shown.models.map((m) => <option key={m.id} value={m.id}>{shortModelName(m.id)}</option>)}
                    </select>
                </>
            )}
            {extra}
            {error && <p className="setup-error" role="alert"><bdi>{error}</bdi></p>}
            <SetupFooter>
                <button type="button" className="btn-secondary" onClick={onBack} disabled={switching}>{t('setup.back')}</button>
                <button type="submit" form="setup-key-form" className="btn-primary" disabled={switching || runGoing}>{t('setup.continue')}</button>
            </SetupFooter>
        </>
    );

    return (
        <form
            id="setup-key-form"
            className="setup-form"
            aria-label={t(title)}
            onSubmit={(e) => {
                e.preventDefault();
                if (shown) onContinue(shown);
                else if (ready) void connect();
            }}
        >
            <SetupHead stage={mode === 'gateway' ? 'gateway' : 'key'} title={t(title)} eyes={{ phase: 'wait' }}>
                <p className="setup-lede">{t(gateway ? 'setup.plan.gatewayWhy.short' : 'setup.plan.cloudWhy.key')}</p>
            </SetupHead>
            {!gateway && (
                <RadioGroup className="setup-choices" aria-label={t('setup.key.provider')}>
                    {entries.map((e) => (
                        <button
                            key={e.id}
                            type="button"
                            role="radio"
                            aria-checked={sel === e.id}
                            className={`setup-choice${sel === e.id ? ' is-active' : ''}${blockedRow(e) ? ' is-disabled' : ''}`}
                            onClick={() => switchTo(e.id)}
                            disabled={busy || blockedRow(e)}
                            title={blockedRow(e) ? t('settings.privacy.localOnlyBlocked') : undefined}
                        >
                            <Cloud size={18} className="duo" data-hue="sky" aria-hidden="true" />
                            <span>
                                <span className="setup-choice-title">{e.other ? t('settings.providers.other') : <bdi>{e.name}</bdi>}</span>
                                {blockedRow(e) && <span className="setup-choice-note">{t('settings.privacy.localOnlyBlocked')}</span>}
                            </span>
                        </button>
                    ))}
                </RadioGroup>
            )}
            {blocked && <p className="setup-a11y-alert" role="alert">{t('settings.privacy.localOnlyBlocked')}</p>}
            {offline && (
                <p className="setup-hint" role="status">
                    {t('setup.key.gatewayOff')}{' '}
                    {(!keyReadFailed || shown) && <button type="button" className="link-btn" onClick={onRecheckGateway}>{t('setup.key.checkAgain')}</button>}
                </p>
            )}
            {done || form}
        </form>
    );
}
