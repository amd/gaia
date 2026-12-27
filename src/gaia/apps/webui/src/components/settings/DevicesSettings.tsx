// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useLayoutEffect, useState } from 'react';
import { AlertTriangle, Check, Clock, Copy, Hourglass } from 'lucide-react';
import QRCode from 'qrcode';
import { useT } from '../../i18n/useT';
import type { Translate } from '../../i18n/translator';
import { ref, type MessageKey, type MessageRef } from '../../i18n/registry';
import { ApiError } from '../../services/api';
import {
    allowDevice,
    closeDevicePairing,
    openDevicePairing,
    removeDevice,
    getDeviceChanges,
    resetDevicePairing,
    setDeviceFeature,
    startAwayRoute,
    startDeviceListener,
    stopAwayRoute,
    stopDeviceListener,
    type DeviceAccessStatus,
    type DeviceChange,
    type DevicePairingOffer,
    type PairedDevice,
} from '../../services/devicesApi';
import { useDeviceStore } from '../../stores/deviceStore';
import { formatCountdown } from '../../utils/permissionPrompts.core';
import { log } from '../../utils/logger';
import { pairingLink } from '../../utils/pairingLink';
import { MarkedText, markLtr } from '../MarkedText';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { SettingsDisclosure } from './SettingsDisclosure';
import './DevicesSettings.css';

const REASON_KEYS = {
    expired: 'settings.devices.reason.expired',
    used: 'settings.devices.reason.used',
    wrong: 'settings.devices.reason.wrong',
    closed: 'settings.devices.reason.closed',
    rate_limited: 'settings.devices.reason.rateLimited',
} as const;

const ROUTE_ERROR_KEYS = {
    no_tailscale_address: 'settings.devices.tailnetMissing',
} as const;

const PLATFORM_KEYS = {
    ios: 'settings.devices.platform.ios',
    ipados: 'settings.devices.platform.ipados',
    android: 'settings.devices.platform.android',
} as const;

/** Each change kind the server sends: its message, and the params that message fills in. */
const CHANGE_KINDS = {
    pairingClosed: ['settings.devices.change.pairingClosed', []],
} as const satisfies Record<string, readonly [MessageKey, readonly string[]]>;

const CHANGES_PAGE = 20;
const CHANGES_ALL = 200;
const warnedKinds = new Set<string>();

/** True the first time an id is seen, so each unknown kind logs once. */
function firstSight(id: string): boolean {
    if (warnedKinds.has(id)) return false;
    warnedKinds.add(id);
    return true;
}

const present = (v: unknown): v is string | number => (typeof v === 'string' && v !== '') || typeof v === 'number';

/** A change's label: its params are values, each kept left to right; a kind or variant this app lacks reads as a generic change. */
function changeWhat(c: DeviceChange): { what: MessageRef; unknownKind?: string } {
    const generic = { what: ref('settings.devices.change.unknown'), unknownKind: c.kind };
    const p = c.params ?? {};
    const val = (name: string): string => markLtr(String(p[name]));
    const missing = (name: string) => {
        log.ui.error(`A device change of kind ${c.kind} came without ${name}`);
        return generic;
    };
    switch (c.kind) {
        case 'deviceRemoved':
            return present(p.device)
                ? { what: ref('settings.devices.change.deviceRemoved', { device: val('device') }) }
                : { what: ref('settings.devices.change.deviceRemovedUnnamed') };
    }
    if (!(c.kind in CHANGE_KINDS)) {
        if (firstSight(c.kind)) log.ui.warn(`A device change of a kind this app has no label for: ${c.kind}`);
        return generic;
    }
    const [key, names] = CHANGE_KINDS[c.kind as keyof typeof CHANGE_KINDS] as readonly [MessageKey, readonly string[]];
    const params: Record<string, string> = {};
    for (const name of names) {
        const value = p[name];
        if (value === null || value === undefined) return missing(name);
        params[name] = markLtr(String(value));
    }
    return { what: ref(key, params) };
}

type ChangesState =
    | { phase: 'loading' }
    | { phase: 'error'; message: string }
    | { phase: 'ready'; changes: DeviceChange[]; total: number };

/** What one device changed on this PC, read when the section opens. */
function DeviceChanges({ device, now }: { device: PairedDevice; now: number }) {
    const t = useT();
    const [opened, setOpened] = useState(false);
    const [limit, setLimit] = useState(CHANGES_PAGE);
    const [state, setState] = useState<ChangesState>({ phase: 'loading' });
    const [attempt, setAttempt] = useState(0);
    const count = device.changes_count ?? 0;

    useEffect(() => {
        if (!opened) return;
        let live = true;
        getDeviceChanges(device.id, limit)
            .then((list) => { if (live) setState({ phase: 'ready', changes: list.changes, total: list.total }); })
            .catch((err: unknown) => {
                log.api.error('Reading what a device changed failed', err);
                if (live) setState({ phase: 'error', message: errorText(err) });
            });
        return () => { live = false; };
    }, [opened, device.id, limit, attempt, count]);

    return (
        <div className="devices-changes">
            <SettingsDisclosure title={t('settings.devices.changesTitle', { n: count })} onToggle={(open) => { if (open) setOpened(true); }}>
                {state.phase === 'loading' && <p className="settings-hint" role="status">{t('settings.loading')}</p>}
                {state.phase === 'error' && (
                    <div className="settings-field">
                        <p className="settings-error" role="alert">{t('settings.devices.changesLoadFailed', { error: state.message })}</p>
                        <div className="settings-row">
                            <button type="button" className="btn-secondary" onClick={() => { setState({ phase: 'loading' }); setAttempt((n) => n + 1); }}>
                                {t('settings.devices.changesRetry')}
                            </button>
                        </div>
                    </div>
                )}
                {state.phase === 'ready' && state.changes.length === 0 && <p className="settings-hint">{t('settings.devices.changesNone')}</p>}
                {state.phase === 'ready' && state.changes.length > 0 && (
                    <>
                        <ul className="devices-list devices-change-list">
                            {state.changes.map((c) => {
                                const { what, unknownKind } = changeWhat(c);
                                return (
                                    <li key={c.id} className="devices-change">
                                        <span><MarkedText text={t('settings.devices.changeRow', { what, when: ago(c.at, now) })} /></span>
                                        {unknownKind && <span className="settings-hint devices-change-kind"><bdi dir="ltr">{unknownKind}</bdi></span>}
                                    </li>
                                );
                            })}
                        </ul>
                        {state.total > state.changes.length && limit < CHANGES_ALL && (
                            <div className="settings-row">
                                <button type="button" className="btn-secondary" onClick={() => { setState({ phase: 'loading' }); setLimit(CHANGES_ALL); }}>
                                    {t('settings.devices.changesShowAll')}
                                </button>
                            </div>
                        )}
                    </>
                )}
            </SettingsDisclosure>
        </div>
    );
}

function errorText(err: unknown): string {
    if (err instanceof ApiError) return err.detail || err.message;
    return err instanceof Error ? err.message : String(err);
}

/** A code from the API the catalog doesn't map is contract drift: show it raw and say so in the log. */
function mapped<K extends string>(table: Record<K, string>, code: string, t: Translate, what: string): string {
    if (code in table) return t(table[code as K] as MessageKey);
    log.ui.error(`Unmapped device ${what} from the API: ${code}`);
    return code;
}

/** Like `mapped`, but a ref for a `t()` param, so the outer sentence glosses it once. */
function mappedRef<K extends string>(table: Record<K, string>, code: string, what: string): MessageRef | string {
    if (code in table) return ref(table[code as K] as MessageKey);
    log.ui.error(`Unmapped device ${what} from the API: ${code}`);
    return code;
}

export const platformName = (platform: string) => mappedRef(PLATFORM_KEYS, platform, 'platform');

function ago(iso: string, now: number): MessageRef {
    const secs = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000));
    if (secs < 60) return ref('time.justNow');
    const mins = Math.floor(secs / 60);
    if (mins < 60) return ref('time.minutesAgo', { n: mins });
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return ref('time.hoursAgo', { n: hrs });
    return ref('time.daysAgo', { n: Math.floor(hrs / 24) });
}

const secondsLeft = (deadlineMs: number, now: number) => Math.max(0, Math.ceil((deadlineMs - now) / 1000));

function useNow(active: boolean): number {
    const [now, setNow] = useState(() => Date.now());
    // Read the clock as soon as a code shows, not a tick later, so its countdown never starts above the limit.
    useLayoutEffect(() => {
        if (!active) return;
        setNow(Date.now());
        const timer = setInterval(() => setNow(Date.now()), 1000);
        return () => clearInterval(timer);
    }, [active]);
    return now;
}

/** The pairing code as a QR image, the theme's ink on its paper, as Mobile access draws its code. */
function PairingQr({ offer }: { offer: DevicePairingOffer }) {
    const t = useT();
    const [src, setSrc] = useState<string | null>(null);
    const [failed, setFailed] = useState<string | null>(null);
    useEffect(() => {
        let live = true;
        // The raster needs literal colors: read the tokens as they resolve now.
        const css = getComputedStyle(document.documentElement);
        const ink = css.getPropertyValue('--text-primary').trim();
        const paper = css.getPropertyValue('--bg-primary').trim();
        if (!ink || !paper) {
            log.ui.error('Pairing QR code skipped: --text-primary/--bg-primary did not resolve; styles/index.css must load first.');
            setFailed('--text-primary/--bg-primary');
            return;
        }
        QRCode.toDataURL(JSON.stringify(offer), { width: 200, margin: 2, color: { dark: ink, light: paper } })
            .then((url: string) => { if (live) setSrc(url); })
            .catch((err: unknown) => {
                log.ui.error('Pairing QR code could not be drawn', err);
                if (live) setFailed(errorText(err));
            });
        return () => { live = false; };
    }, [offer]);
    if (failed) return <p className="settings-error" role="alert">{failed}</p>;
    return <div className="devices-qr">{src && <img src={src} width={200} height={200} alt={t('settings.devices.qrAlt')} />}</div>;
}

type Confirm = { kind: 'remove'; device: PairedDevice } | { kind: 'reset' };

/** Settings > Connectors > Phones and tablets: turn phones and tablets on, then everything under it once they are. */
export function DevicesSettings() {
    const t = useT();
    const { enabled, status, devices, loadError, refresh } = useDeviceStore();
    // The switch's value while its request runs; cleared after, so a failure springs back.
    const [switching, setSwitching] = useState<boolean | null>(null);
    const [enableError, setEnableError] = useState<string | null>(null);
    const [offError, setOffError] = useState<string | null>(null);
    const [confirmOff, setConfirmOff] = useState(false);

    useEffect(() => { void refresh(); }, [refresh]);

    const paired = devices.filter((d) => d.status === 'allowed').length;
    const turn = async (on: boolean) => {
        setSwitching(on);
        setEnableError(null);
        setOffError(null);
        try {
            await setDeviceFeature(on);
        } catch (err) {
            log.ui.error(`Turning phones and tablets ${on ? 'on' : 'off'} failed`, err);
            (on ? setEnableError : setOffError)(errorText(err));
        } finally {
            setConfirmOff(false);
            await refresh();
            setSwitching(null);
        }
    };
    const onSwitch = () => {
        if (enabled !== true) void turn(true);
        else if (paired > 0) setConfirmOff(true);
        else void turn(false);
    };

    if (enabled === null) {
        return (
            <div className="settings-pane">
                <h2 className="settings-pane-title">{t('settings.section.devices')}</h2>
                {loadError ? <p className="settings-error" role="alert">{loadError}</p> : <p className="settings-hint">{t('settings.loading')}</p>}
            </div>
        );
    }

    const enableLabel = t('settings.devices.enable');
    return (
        <div className="settings-pane devices-pane">
            <h2 className="settings-pane-title">{t('settings.section.devices')}</h2>
            <p className="settings-pane-lede">{t('settings.devices.lede')}</p>

            <section className="settings-card" aria-label={enableLabel}>
                <div>
                    <label className="setting-row">
                        <strong id="devices-enable-title">{enableLabel}</strong>
                        <span className="toggle-switch">
                            <input
                                type="checkbox"
                                role="switch"
                                id="devices-enable-switch"
                                checked={switching ?? enabled}
                                aria-describedby="devices-enable-hint"
                                onChange={onSwitch}
                                disabled={switching !== null}
                                aria-busy={switching !== null}
                            />
                            <span className="toggle-track" />
                        </span>
                    </label>
                    <p className="settings-hint" id="devices-enable-hint">{t('settings.devices.enableHint')}</p>
                </div>
                {enableError !== null && (
                    <div className="devices-enable-failed" role="alert">
                        <p className="settings-error">{t('settings.devices.enableFailed')}</p>
                        {enableError ? <p className="devices-error-detail"><bdi dir="ltr">{enableError}</bdi></p> : null}
                    </div>
                )}
                {offError !== null && <p className="settings-error" role="alert">{offError}</p>}
            </section>

            {enabled && (
                <div className="devices-access">
                    {status
                        ? <DeviceControls status={status} />
                        : loadError ? <p className="settings-error" role="alert">{loadError}</p> : <p className="settings-hint">{t('settings.loading')}</p>}
                </div>
            )}

            {confirmOff && (
                <ConfirmSheet
                    title={t('settings.devices.disableTitle')}
                    confirmLabel={t('settings.devices.turnOff')}
                    cancelLabel={t('settings.devices.cancel')}
                    danger
                    busy={switching !== null}
                    onCancel={() => setConfirmOff(false)}
                    onConfirm={() => void turn(false)}
                >
                    <span><MarkedText text={t.plural('settings.devices.disableBody', paired, { n: markLtr(String(paired)) })} /></span>
                </ConfirmSheet>
            )}
        </div>
    );
}

/** Connect, away routes, pairing, waiting and paired devices: shown while phones and tablets are on. */
function DeviceControls({ status }: { status: DeviceAccessStatus }) {
    const t = useT();
    const { devices, loadError, refresh, setStatus } = useDeviceStore();
    const [offer, setOffer] = useState<DevicePairingOffer | null>(null);
    const [expired, setExpired] = useState(false);
    const [busy, setBusy] = useState(false);
    const [actionError, setActionError] = useState<{ text: string; code: unknown } | null>(null);
    const [confirm, setConfirm] = useState<Confirm | null>(null);
    const [copied, setCopied] = useState<'ok' | 'failed' | null>(null);
    // Pair turned "Allow paired devices to connect" on first; the pairing panel says so.
    const [connectTurnedOn, setConnectTurnedOn] = useState(false);

    const pending = devices.filter((d) => d.status === 'pending');
    const allowed = devices.filter((d) => d.status === 'allowed');
    const now = useNow(offer !== null || pending.length > 0);
    const listening = status.listening;
    // Left on before this PC had a home network: the switch stays on, and the backend starts it on its own.
    const waiting = status.waiting_for_home === true;

    // The window closes on the first pairing (or on the PC's Cancel): the code must vanish with it.
    useEffect(() => {
        if (offer && !status.pairing_open) setOffer(null);
    }, [offer, status]);
    useEffect(() => {
        if (offer && secondsLeft(offer.exp * 1000, now) === 0) {
            setOffer(null);
            setExpired(true);
        }
    }, [offer, now]);

    // A copied or failed notice belongs to one code.
    useEffect(() => setCopied(null), [offer]);
    useEffect(() => {
        if (copied !== 'ok') return;
        const timer = setTimeout(() => setCopied(null), 2000);
        return () => clearTimeout(timer);
    }, [copied]);

    const act = useCallback(async (run: () => Promise<unknown>) => {
        setBusy(true);
        setActionError(null);
        try {
            await run();
        } catch (err) {
            log.ui.error('Device action failed', err);
            setActionError({ text: errorText(err), code: err instanceof ApiError ? err.body?.code : null });
        } finally {
            setBusy(false);
            await refresh();
        }
    }, [refresh]);

    const tailnet = status.routes?.find((r) => r.kind === 'tailnet');
    // Turned on but Tailscale isn't up: still on, so the switch turns it off.
    const tailnetWanted = !!(tailnet?.on || tailnet?.wanted);
    const tailnetWaiting = !!tailnet?.wanted && !tailnet.on;
    const toggleTailnet = () => act(async () => {
        setStatus(await (tailnetWanted ? stopAwayRoute('tailnet') : startAwayRoute('tailnet')));
    });

    useEffect(() => {
        if (!waiting && !tailnetWaiting) return;
        const timer = setInterval(() => void refresh(), 5000);
        return () => clearInterval(timer);
    }, [waiting, tailnetWaiting, refresh]);

    const toggle = () => act(async () => {
        if (listening) setOffer(null);
        setStatus(await (listening || waiting ? stopDeviceListener() : startDeviceListener()));
    });
    const pair = () => act(async () => {
        setExpired(false);
        let current = status;
        setConnectTurnedOn(!listening);
        if (!listening) {
            current = await startDeviceListener();
            setStatus(current);
        }
        const opened = await openDevicePairing();
        // In the same render as the code, or the closed-window effect clears it before the refresh lands.
        setStatus({ ...current, pairing_open: true, pairing_expires_at: new Date(opened.exp * 1000).toISOString() });
        setOffer(opened);
    });
    const copyLink = (current: DevicePairingOffer) => {
        navigator.clipboard.writeText(pairingLink(current)).then(
            () => setCopied('ok'),
            (err: unknown) => {
                log.ui.error('Pairing link could not be copied', err);
                setCopied('failed');
            },
        );
    };
    const cancelPairing = () => act(async () => {
        setOffer(null);
        setStatus(await closeDevicePairing());
    });

    const connectLabel = t('settings.devices.connect');
    const listenError = waiting ? null : status.error_code === 'port_in_use'
        ? t('settings.devices.portInUse', { port: markLtr(String(status.port)) })
        : status.error_code ? t('settings.devices.listenFailed', { detail: status.error_detail ?? status.error_code }) : null;
    // A refusal that a switch above already explains isn't said twice.
    const explained = actionError?.code && [listenError && status.error_code, tailnet?.error_code].includes(actionError.code as string);
    const pageError = (explained ? null : actionError?.text) ?? loadError;
    const failed = status.failed_redemptions ?? [];

    return (
        <>
            <section className="settings-card" aria-label={connectLabel}>
                <div>
                    <label className="setting-row">
                        <strong>{connectLabel}</strong>
                        <span className="toggle-switch">
                            <input
                                type="checkbox"
                                role="switch"
                                id="devices-connect-switch"
                                checked={listening || waiting}
                                aria-describedby="devices-connect-hint"
                                onChange={() => void toggle()}
                                aria-busy={busy}
                            />
                            <span className="toggle-track" />
                        </span>
                    </label>
                    <p className="settings-hint" id="devices-connect-hint">{t('settings.devices.connectHint')}</p>
                </div>
                {waiting && (
                    <div className="devices-waiting" role="status">
                        <Hourglass size={16} aria-hidden="true" className="devices-row-icon" />
                        <div>
                            <p className="settings-note">{t('settings.devices.waitingForHome')}</p>
                            <p className="settings-hint">{t('settings.devices.waitingForHomeHint')}</p>
                        </div>
                    </div>
                )}
                {listenError && <p className="settings-error" role="alert"><MarkedText text={listenError} /></p>}
                {tailnet && (
                    <div>
                        <label className="setting-row">
                            <strong>{t('settings.devices.tailnet')}</strong>
                            <span className="toggle-switch">
                                <input
                                    type="checkbox"
                                    role="switch"
                                    checked={tailnetWanted}
                                    disabled={!listening}
                                    aria-describedby="devices-tailnet-hint"
                                    onChange={() => void toggleTailnet()}
                                    aria-busy={busy}
                                />
                                <span className="toggle-track" />
                            </span>
                        </label>
                        <p className="settings-hint" id="devices-tailnet-hint">
                            {tailnet.on && tailnet.origin
                                ? <MarkedText text={t('settings.devices.tailnetOnHint', { address: markLtr(new URL(tailnet.origin).hostname) })} />
                                : t('settings.devices.tailnetHint')}
                        </p>
                        {tailnetWaiting && (
                            <p className="devices-route-waiting" role="status" aria-live="polite">
                                <Clock size={14} aria-hidden="true" className="devices-route-waiting-icon" />
                                <span>{t('settings.devices.tailnetWaiting')}</span>
                            </p>
                        )}
                        {tailnet.error_code && (
                            <p className="settings-error" role="alert">{mapped(ROUTE_ERROR_KEYS, tailnet.error_code, t, 'route error')}</p>
                        )}
                    </div>
                )}
            </section>

            <section className="settings-card" aria-label={t('settings.devices.pair')}>
                {!offer && (
                    <div className="settings-field">
                        <div className="settings-row">
                            <button type="button" className="btn-primary" disabled={waiting || busy} onClick={() => void pair()}>
                                {expired ? t('settings.devices.newCode') : t('settings.devices.pair')}
                            </button>
                        </div>
                        {expired && <p className="settings-hint" role="status">{t('settings.devices.expired')}</p>}
                    </div>
                )}
                {offer && (
                    <div className="devices-pairing">
                        <PairingQr offer={offer} />
                        <div className="settings-field">
                            {connectTurnedOn && <p className="settings-hint" role="status">{t('settings.devices.connectTurnedOn')}</p>}
                            <p className="settings-note">{t('settings.devices.scan')}</p>
                            <p className="settings-hint">
                                <MarkedText text={t('settings.devices.expiresIn', { time: markLtr(formatCountdown(secondsLeft(offer.exp * 1000, now))) })} />
                            </p>
                            <div className="settings-row">
                                <button type="button" className="btn-secondary" onClick={() => copyLink(offer)}>
                                    {copied === 'ok' ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
                                    {copied === 'ok' ? t('settings.messaging.copied') : t('settings.devices.copyLink')}
                                </button>
                                <button type="button" className="btn-secondary" disabled={busy} onClick={() => void cancelPairing()}>
                                    {t('settings.devices.cancel')}
                                </button>
                            </div>
                            <p className="settings-hint">
                                <MarkedText text={t('settings.devices.linkHint', { time: markLtr(formatCountdown(secondsLeft(offer.exp * 1000, now))) })} />
                            </p>
                            {copied === 'failed' && <p className="settings-error" role="alert">{t('settings.devices.copyLinkFailed')}</p>}
                        </div>
                    </div>
                )}
            </section>

            {pending.length > 0 && (
                <section className="settings-card" aria-labelledby="devices-waiting-title">
                    <h3 className="settings-label" id="devices-waiting-title">{t('settings.devices.waitingTitle')}</h3>
                    <ul className="devices-list" role="status">
                        {pending.map((d) => (
                            <li key={d.id} className="devices-row" data-device-id={d.id}>
                                <Hourglass size={16} aria-hidden="true" className="devices-row-icon" />
                                <div className="devices-row-text">
                                    <span className="devices-name"><bdi>{d.name}</bdi></span>
                                    <span className="settings-hint">
                                        {t('settings.devices.pairedAt', { platform: platformName(d.platform), when: ago(d.created_at, now) })}
                                        {d.expires_at && (
                                            <> · <span className="perm-card-timer" title={t('prompt.timer')}><bdi dir="ltr">{formatCountdown(secondsLeft(Date.parse(d.expires_at), now))}</bdi></span></>
                                        )}
                                    </span>
                                </div>
                                <div className="devices-row-actions">
                                    <button type="button" className="btn-primary" disabled={busy} aria-label={t('settings.devices.allowAria', { name: d.name })} onClick={() => void act(() => allowDevice(d.id))}>
                                        {t('settings.devices.allow')}
                                    </button>
                                    <button type="button" className="btn-secondary" disabled={busy} aria-label={t('settings.devices.denyAria', { name: d.name })} onClick={() => void act(() => removeDevice(d.id))}>
                                        {t('settings.devices.deny')}
                                    </button>
                                </div>
                            </li>
                        ))}
                    </ul>
                    <p className="settings-hint">{t('settings.devices.waitingHint')}</p>
                </section>
            )}

            <section className="settings-card" aria-labelledby="devices-paired-title">
                <h3 className="settings-label" id="devices-paired-title">{t('settings.devices.pairedTitle')}</h3>
                {allowed.length === 0 ? (
                    <p className="settings-hint">{t('settings.devices.none')}</p>
                ) : (
                    <ul className="devices-list">
                        {allowed.map((d) => (
                            <li key={d.id} className="devices-row" data-device-id={d.id}>
                                <div className="devices-row-text">
                                    <span className="devices-name"><bdi>{d.name}</bdi></span>
                                    <span className="settings-hint">
                                        {d.last_seen_at
                                            ? t('settings.devices.lastConnected', { platform: platformName(d.platform), when: ago(d.last_seen_at, now) })
                                            : t('settings.devices.neverConnected', { platform: platformName(d.platform) })}
                                    </span>
                                </div>
                                <div className="devices-row-actions">
                                    <button type="button" className="btn-secondary" disabled={busy} aria-label={t('settings.devices.removeAria', { name: d.name })} onClick={() => setConfirm({ kind: 'remove', device: d })}>
                                        {t('settings.devices.remove')}
                                    </button>
                                </div>
                                <DeviceChanges device={d} now={now} />
                            </li>
                        ))}
                    </ul>
                )}
                <p className="settings-hint">{t.plural('settings.devices.autoRemove', status.idle_expiry_days)}</p>
            </section>

            {failed.length > 0 && (
                <section className="settings-card" aria-labelledby="devices-failed-title">
                    <h3 className="settings-label" id="devices-failed-title">{t('settings.devices.failedTitle')}</h3>
                    <ul className="devices-list">
                        {failed.map((f) => (
                            <li key={`${f.at}-${f.address}-${f.reason}`} className="devices-failed">
                                <AlertTriangle size={14} aria-hidden="true" />
                                <span>
                                    <MarkedText text={t('settings.devices.failedRow', {
                                        when: ago(f.at, now),
                                        reason: mappedRef(REASON_KEYS, f.reason, 'failure reason'),
                                        address: markLtr(f.address),
                                    })} />
                                </span>
                            </li>
                        ))}
                    </ul>
                </section>
            )}

            <section className="settings-card" aria-label={t('settings.devices.reset')}>
                <div className="settings-row">
                    <button type="button" className="btn-danger" disabled={busy} onClick={() => setConfirm({ kind: 'reset' })}>
                        {t('settings.devices.reset')}
                    </button>
                </div>
                <p className="settings-hint">{t('settings.devices.resetHint')}</p>
            </section>

            {pageError && <p className="settings-error" role="alert">{pageError}</p>}
            <p className="settings-note">{t('settings.devices.browserNote', { label: t('sidebar.mobileAccess') })}</p>

            {confirm?.kind === 'remove' && (
                <ConfirmSheet
                    title={t('settings.devices.removeTitle', { name: confirm.device.name })}
                    confirmLabel={t('settings.devices.remove')}
                    cancelLabel={t('settings.devices.cancel')}
                    danger
                    busy={busy}
                    onCancel={() => setConfirm(null)}
                    onConfirm={() => void act(() => removeDevice(confirm.device.id)).then(() => setConfirm(null))}
                >
                    <span>{t('settings.devices.removeBody')}</span>
                    {(confirm.device.changes_count ?? 0) > 0 && (
                        <span>{t.plural('settings.devices.removeHasChanges', confirm.device.changes_count ?? 0)}</span>
                    )}
                </ConfirmSheet>
            )}
            {confirm?.kind === 'reset' && (
                <ConfirmSheet
                    title={t('settings.devices.resetTitle')}
                    confirmLabel={t('settings.devices.resetYes')}
                    cancelLabel={t('settings.devices.cancel')}
                    danger
                    busy={busy}
                    onCancel={() => setConfirm(null)}
                    onConfirm={() => void act(async () => { setOffer(null); setStatus(await resetDevicePairing()); }).then(() => setConfirm(null))}
                >
                    {t('settings.devices.resetBody')}
                </ConfirmSheet>
            )}
        </>
    );
}
