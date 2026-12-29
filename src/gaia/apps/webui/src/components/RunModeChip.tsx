// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { AlertCircle, ArrowRight, Check, ChevronDown, ChevronRight, Download, HelpCircle, Keyboard, KeyRound, Loader2, RotateCw, Search, SlidersHorizontal, Server, Sparkles, Wrench } from 'lucide-react';
import { Popover } from './Popover';
import './ModelPicker.css';
import './setup/setup.css';
import * as api from '../services/api';
import * as providersApi from '../services/providersApi';
import { keepModels, lastModels, lastProviders, lastRunModes, readModels, readProviders, readRunModes } from '../services/modelReads';
import { isCloudNoModels, requestErrorText } from '../utils/requestErrors';
import { useChatStore } from '../stores/chatStore';
import {
    useModelStore, useInferencePlace, selectChipModel, displayModelName, distinctModelLabels, sameModelId, UNKNOWN_PLACE_TITLE,
} from '../stores/modelStore';
import { MODE_ICONS, RECOMMENDED_NOTES, STATE_LABELS, isDownloading, modelState, placementText, sameListedModel } from './modelMeta';
import { InfoBubble } from './InfoBubble';
import { ProviderModelWarning, SupportTag } from './SupportTag';
import { formatPrice } from './settings/cloudPrice';
import { useModelDownload } from '../hooks/useModelDownload';
import { useT, type Translate } from '../i18n/useT';
import { LOCAL_PROVIDER, providerName, providerNotice, runModeOfModelId, runModeOfProvider, shownInModelMenus } from '../utils/providerText';
import { lostModelShort, lostModelText } from '../utils/lostModel';
import { setVisibleInterval } from '../utils/visibleInterval';
import { MarkedText, markLtr } from './MarkedText';
import { log } from '../utils/logger';
import type { ProviderInfo, ProviderModel, RunModeId, RunModesView } from '../types';

interface ProviderModels {
    provider: ProviderInfo;
    models: ProviderModel[];
    error?: string;
    /** Still being read; `models` are the ones last read, if any. */
    pending?: boolean;
}

/** *providers* with the models last read for each, to draw while they are read again. */
function knownGroups(providers: ProviderInfo[]): ProviderModels[] {
    return providers.filter(shownInModelMenus).map((provider) => {
        if (provider.blocked || (provider.remote && !provider.models_discovered)) return { provider, models: [] };
        const models = lastModels(provider.id)?.models ?? [];
        return { provider, models: models.filter((m) => m.available !== false), pending: true };
    });
}

const DOWNLOAD_POLL_MS = 2000;
const KEY_WAITING = 'waiting_for_os_permission';
const KEY_LOCKED = 'store_locked';

/** Connected providers refresh; so does one whose key found nothing, since its list may just have timed out. */
function canRefresh(provider: ProviderInfo): boolean {
    if (provider.models_discovered) return true;
    return !!provider.key_source && provider.key_state !== KEY_LOCKED && provider.key_state !== KEY_WAITING;
}

// How many polls a picked model may show no download before the pick is given up.
const PICK_START_POLLS = 5;

type DetailItem = { key: string; content: ReactNode };

/** What the info bubble lists for *m*: where it runs, size, speed, rank, price. */
function modelDetails(m: ProviderModel, remote: boolean, t: Translate): DetailItem[] {
    const noteKey = m.note ? RECOMMENDED_NOTES[m.note] : undefined;
    const rank: DetailItem | null = m.rank ? {
        key: 'rank',
        content: (
            <>
                <bdi dir="ltr">#{m.rank}</bdi>
                {m.note ? <> {noteKey ? t(noteKey) : <bdi>{m.note}</bdi>}</> : null}
            </>
        ),
    } : null;
    if (remote) {
        const price = formatPrice(m.price, t);
        const items: Array<DetailItem | null> = [
            rank,
            price ? { key: 'price', content: price } : null,
        ];
        return items.filter((x): x is DetailItem => x !== null);
    }
    const placement = placementText(m.placement, t);
    const items: Array<DetailItem | null> = [
        placement ? { key: 'placement', content: placement } : null,
        m.size_gb ? { key: 'size', content: <bdi dir="ltr">{m.size_gb} GB</bdi> } : null,
        m.tokens_per_second
            ? { key: 'speed', content: <MarkedText text={t('settings.model.speed', { speed: markLtr(`${Math.round(m.tokens_per_second)} tok/s`) })} /> }
            : null,
        rank,
        m.custom ? { key: 'custom', content: t('settings.model.custom') } : null,
    ];
    return items.filter((x): x is DetailItem => x !== null);
}

/** Not on this PC yet, so listed under "Available to download"; the model in use never is. */
function toDownload(m: ProviderModel, current: string | null | undefined): boolean {
    return !sameModelId(current, m.id) && (isDownloading(m) || modelState(m) === 'not_downloaded');
}

/** The provider in use first; in a local list, the models on this PC before the ones to download,
 *  and among those to download the verified ones first, in the server's (setup's) order. */
function orderGroups(groups: ProviderModels[], activeProvider: string | undefined, current: string | null | undefined): ProviderModels[] {
    const inUse = (g: ProviderModels) => (g.provider.id === activeProvider ? 0 : 1);
    const rank = (m: ProviderModel) => (toDownload(m, current) ? (m.support === 'verified' ? 1 : 2) : 0);
    return [...groups]
        .sort((a, b) => inUse(a) - inUse(b))
        .map((g) => (g.provider.remote ? g : {
            ...g,
            models: [...g.models].sort((a, b) => rank(a) - rank(b)),
        }));
}

/** Loaded (green dot), downloaded, or a download button — always with a text label. */
function StateMark({ m, onDownload, busy }: { m: ProviderModel; onDownload: () => void; busy: boolean }) {
    const t = useT();
    if (isDownloading(m)) {
        const pct = Math.round(m.download_progress?.percent ?? 0);
        return (
            <span className="model-state is-downloading" title={t('modelMenu.downloading', { percent: pct })}>
                <Loader2 size={12} className="spin" aria-hidden="true" /> {pct}%
            </span>
        );
    }
    const state = modelState(m);
    if (state === 'not_downloaded') {
        return (
            <button
                type="button"
                className="model-state-btn"
                onClick={(e) => { e.stopPropagation(); onDownload(); }}
                disabled={busy}
                aria-label={t('modelMenu.downloadModel', { name: m.display_name ?? m.id })}
                title={m.size_gb ? `${STATE_LABELS.not_downloaded} (${m.size_gb} GB)` : STATE_LABELS.not_downloaded}
                // Picking the row downloads it too, so the list keeps one Tab stop.
                tabIndex={-1}
            >
                <Download size={13} aria-hidden="true" />
            </button>
        );
    }
    if (state === 'loaded') {
        return <span className="model-state is-loaded" role="img" aria-label={STATE_LABELS.loaded} title={STATE_LABELS.loaded} />;
    }
    return <span className="model-state is-ready" title={STATE_LABELS.downloaded}>{t('modelMenu.ready')}</span>;
}

const MODES: RunModeId[] = ['local', 'gateway', 'cloud'];
const NO_MODE_EXPANDED: Record<RunModeId, boolean> = { local: false, gateway: false, cloud: false };

/** Where GAIA runs, Local, AMD LLM Gateway or Cloud, with a menu to switch and to pick each mode's chat model. */
export function RunModeChip() {
    // Both popovers need their own positioned wrapper as the status row wraps.
    return <><ModePicker /><AdvancedMenu /></>;
}

function ModePicker() {
    const t = useT();
    const { requestDownload, downloadPrompt } = useModelDownload();
    const active = useModelStore((s) => s.active);
    const select = useModelStore((s) => s.select);
    const queued = useModelStore((s) => s.queued);
    const currentModel = queued ?? active?.model;
    const queue = useModelStore((s) => s.queue);
    const queueError = useModelStore((s) => s.queueError);
    const rememberNames = useModelStore((s) => s.rememberNames);
    useModelStore((s) => s.names); // re-render when friendly names arrive
    const place = useInferencePlace();
    const chipModel = useChatStore((s) => selectChipModel(active, s.sessions, s.currentSessionId));
    const turnRunning = useChatStore((s) => s.isStreaming);
    const openSettings = useChatStore((s) => s.openSettings);
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const [groups, setGroups] = useState<ProviderModels[] | null>(null);
    // Each mode's chat model, so a mode can be switched to without opening its list.
    const [view, setView] = useState<RunModesView | null>(null);
    // Until the provider list answers, nothing is known about a cloud connection.
    const [providersKnown, setProvidersKnown] = useState(false);
    const reads = useRef({ started: 0, landed: 0 });
    const [expanded, setExpanded] = useState<Record<RunModeId, boolean>>(NO_MODE_EXPANDED);
    const [showAllFireworksModels, setShowAllFireworksModels] = useState(false);
    const [query, setQuery] = useState('');
    const [unavailable, setUnavailable] = useState(0);
    const [error, setError] = useState<string | null>(null);
    const [pendingCloud, setPendingCloud] = useState<{ model: string; provider: ProviderInfo } | null>(null);
    // A download asked for, waiting on the user's yes; `pick` switches to it once downloaded.
    const [pendingDownload, setPendingDownload] = useState<{ model: string; provider: ProviderInfo; pick: boolean } | null>(null);
    const [switching, setSwitching] = useState<string | null>(null);
    const [downloading, setDownloading] = useState<string | null>(null);
    const [refreshingProvider, setRefreshingProvider] = useState<string | null>(null);
    // A model picked from the list before it was downloaded: switch to it once it is.
    const [pickAfterDownload, setPickAfterDownload] = useState<{ model: string; provider: ProviderInfo } | null>(null);
    // Download requests still waiting on an answer; until then a row still reads "not downloaded".
    const [requestsPending, setRequestsPending] = useState(0);
    // The switch after a download failed, possibly with the list closed: say so on the chip.
    const [autoSwitchError, setAutoSwitchError] = useState<string | null>(null);
    // List refreshes that found the picked model missing, or neither downloading nor downloaded.
    const pollsWithoutProgress = useRef(0);
    const lastCountedList = useRef<ProviderModels[] | null>(null);
    const listId = useId();
    const list = useRef<HTMLDivElement>(null);
    const searchInput = useRef<HTMLInputElement>(null);
    const consent = useRef<HTMLDivElement>(null);
    // The row holding the list's one Tab stop, and the row whose info bubble a key opened.
    const [activeRow, setActiveRow] = useState<string | null>(null);
    const [infoRow, setInfoRow] = useState<string | null>(null);
    const closeInfo = useCallback(() => setInfoRow(null), []);
    // Stable, so Popover's focus-on-open doesn't re-run (and refocus its first button) on each render.
    const close = useCallback(() => setOpen(false), []);
    useEffect(() => {
        const show = () => setOpen(true);
        window.addEventListener('gaia:open-model-menu', show);
        return () => window.removeEventListener('gaia:open-model-menu', show);
    }, []);
    // Set when a fresh list lands after opening, so focus moves to the current model once.
    const focusOnLoad = useRef(false);
    // Set when the Fireworks list expands, so focus moves to its first newly visible model.
    const focusFirstShown = useRef<string | null>(null);

    // Reading the run modes needs no model server, so they are there before the menu opens.
    useEffect(() => {
        readRunModes(true).catch((err) => log.ui.warn('Run modes not read ahead; opening the menu reads them again', err));
    }, []);

    const load = useCallback(async (quiet = false) => {
        const mine = ++reads.current.started;
        const lands = () => {
            if (mine < reads.current.landed) return false;
            reads.current.landed = mine;
            return true;
        };
        const readGroup = async (provider: ProviderInfo): Promise<{ group: ProviderModels; unavailable: number }> => {
            if (provider.blocked) return { group: { provider, models: [], error: t('settings.privacy.localOnlyBlocked') }, unavailable: 0 };
            if (provider.remote && !provider.models_discovered) return { group: { provider, models: [] }, unavailable: 0 };
            try {
                const response = await readModels(provider.id, !quiet);
                rememberNames(response.models);
                const models = response.models.filter((m) => m.available !== false);
                return {
                    group: { provider, models, error: response.blocked ? t('settings.privacy.localOnlyBlocked') : undefined },
                    unavailable: response.models.length - models.length,
                };
            } catch (err) {
                return { group: { provider, models: [], error: requestErrorText(err) }, unavailable: 0 };
            }
        };
        if (!quiet) {
            setError(null);
            const last = lastProviders();
            const modes = lastRunModes();
            if (modes) setView(modes);
            setProvidersKnown(!!last);
            setGroups(knownGroups(last?.providers ?? [LOCAL_PROVIDER]));
            focusOnLoad.current = true;
            // Ahead of the provider list, which can take seconds; readGroup joins it.
            readModels(LOCAL_PROVIDER.id, true).catch((err) => log.ui.warn('Local models not read ahead', err));
        }
        try {
            const modesRead = readRunModes(!quiet).then((modes) => { if (lands()) setView(modes); });
            // Awaited below; when the provider list fails first, that failure is the one shown.
            modesRead.catch(() => undefined);
            const { providers, lemonade_error } = await readProviders(!quiet);
            if (lemonade_error) throw new Error(lemonade_error);
            const shown = providers.filter(shownInModelMenus);
            if (!quiet && lands()) {
                setProvidersKnown(true);
                setGroups(knownGroups(providers));
            }
            const read = await Promise.all(shown.map(async (provider) => {
                const one = await readGroup(provider);
                // Each list shows as it lands, so one slow provider doesn't hold up the rest.
                if (!quiet && lands()) setGroups((prev) => prev && prev.map((g) => (g.provider.id === provider.id ? one.group : g)));
                return one;
            }));
            await modesRead;
            if (!lands()) return;
            setProvidersKnown(true);
            setUnavailable(read.reduce((sum, r) => sum + r.unavailable, 0));
            setGroups(read.map((r) => r.group));
        } catch (err) {
            if (!lands()) return;
            if (!quiet) setGroups(null);
            setError(requestErrorText(err));
        }
    }, [rememberNames, t]);

    // The user closed the OS unlock prompt; GAIA asks again only on this click.
    const retryKeyStore = useCallback(async () => {
        try {
            await api.retryKeyStore();
        } catch (err) {
            setError(requestErrorText(err));
            return;
        }
        await load(true);
    }, [load]);

    const refreshProvider = useCallback(async (provider: ProviderInfo) => {
        setRefreshingProvider(provider.id);
        try {
            const response = await providersApi.refreshProviderModels(provider.id);
            keepModels(provider.id, response);
            rememberNames(response.models);
            const visible = response.models.filter((m) => m.available !== false);
            // A refresh only succeeds once Lemonade found models with the key.
            setGroups((prev) => prev && prev.map((g) => (
                g.provider.id === provider.id
                    ? { ...g, provider: { ...g.provider, models_discovered: true }, models: visible, error: undefined, pending: false }
                    : g
            )));
        } catch (err) {
            const message = isCloudNoModels(err)
                ? t('modelMenu.stillNoModels', { provider: providerName(t, provider) })
                : requestErrorText(err);
            setGroups((prev) => prev && prev.map((g) => (
                g.provider.id === provider.id ? { ...g, error: message } : g
            )));
        } finally {
            setRefreshingProvider(null);
        }
    }, [rememberNames, t]);

    useEffect(() => {
        if (open) {
            setPendingCloud(null);
            setPendingDownload(null);
            setShowAllFireworksModels(false);
            setQuery('');
            setExpanded(NO_MODE_EXPANDED);
            setActiveRow(null);
            setInfoRow(null);
            void load();
        }
    }, [open, load]);

    useEffect(() => {
        if (!open || !groups || !view || !focusOnLoad.current) return;
        const row = list.current?.querySelector<HTMLElement>('[role="option"][tabindex="0"]');
        if (!row) return;
        focusOnLoad.current = false;
        row.focus();
        row.scrollIntoView?.({ block: 'nearest' });
    }, [open, groups, view]);

    useEffect(() => {
        const providerId = focusFirstShown.current;
        if (!open || !groups || !providerId || !showAllFireworksModels) return;
        const group = groups.find((g) => g.provider.id === providerId);
        const firstShown = group?.models.find((m) => m.rank === null && !sameModelId(currentModel, m.id));
        if (!firstShown) return;
        const row = Array.from(list.current?.querySelectorAll<HTMLElement>('[role="option"]') ?? [])
            .find((candidate) => candidate.dataset.row === firstShown.id);
        if (!row) return;
        focusFirstShown.current = null;
        setActiveRow(firstShown.id);
        row.focus();
        row.scrollIntoView?.({ block: 'nearest' });
    }, [open, groups, showAllFireworksModels, currentModel]);

    useEffect(() => {
        if (pendingCloud || pendingDownload) consent.current?.scrollIntoView?.({ block: 'nearest' });
    }, [pendingCloud, pendingDownload]);

    const onSearchKey = (e: KeyboardEvent<HTMLInputElement>) => {
        if (e.key !== 'ArrowDown') return;
        const rows = Array.from(list.current?.querySelectorAll<HTMLElement>('[role="option"]:not(:disabled)') ?? []);
        if (!rows.length) return;
        e.preventDefault();
        const target = (query.trim() ? rows.find((r) => !r.dataset.row?.startsWith('mode:')) : undefined) ?? rows[0];
        target.focus();
        target.scrollIntoView?.({ block: 'nearest' });
    };

    const onListKey = (e: KeyboardEvent<HTMLDivElement>) => {
        if (e.altKey || e.ctrlKey || e.metaKey) return;
        const rows = Array.from(list.current?.querySelectorAll<HTMLElement>('[role="option"]:not(:disabled)') ?? []);
        if (!rows.length) return;
        const at = rows.indexOf(document.activeElement as HTMLElement);
        let next: number;
        switch (e.key) {
            case 'ArrowDown': next = at < 0 ? 0 : Math.min(at + 1, rows.length - 1); break;
            case 'ArrowUp':
                if (at === 0 && searchInput.current) {
                    e.preventDefault();
                    searchInput.current.focus();
                    return;
                }
                next = at < 0 ? rows.length - 1 : Math.max(at - 1, 0);
                break;
            case 'Home': next = 0; break;
            case 'End': next = rows.length - 1; break;
            case 'ArrowRight':
            case 'i': {
                const row = at < 0 ? undefined : rows[at].dataset.row;
                if (!row) return;
                e.preventDefault();
                if (row.startsWith('mode:')) {
                    if (e.key === 'ArrowRight' && !searching) setExpanded((x) => ({ ...x, [row.slice(5)]: true }));
                    return;
                }
                setInfoRow((r) => (e.key === 'i' && r === row ? null : row));
                return;
            }
            case 'ArrowLeft': {
                e.preventDefault();
                const row = at < 0 ? undefined : rows[at].dataset.row;
                if (row?.startsWith('mode:') && !searching) setExpanded((x) => ({ ...x, [row.slice(5)]: false }));
                setInfoRow(null);
                return;
            }
            default:
                return;
        }
        e.preventDefault();
        rows[next].focus();
        rows[next].scrollIntoView?.({ block: 'nearest' });
    };

    const anyDownloading = !!groups?.some((g) => g.models.some(isDownloading));
    const awaitingPermission = !!groups?.some((g) => g.provider.key_state === KEY_WAITING);
    useEffect(() => {
        if (!(open || pickAfterDownload) || !(anyDownloading || pickAfterDownload || awaitingPermission)) return;
        const poll = () => { void load(true); };
        // A download picked to switch to must switch when it ends, even with the window hidden.
        if (pickAfterDownload) {
            const t = setInterval(poll, DOWNLOAD_POLL_MS);
            return () => clearInterval(t);
        }
        return setVisibleInterval(poll, DOWNLOAD_POLL_MS);
    }, [open, anyDownloading, pickAfterDownload, awaitingPermission, load]);

    const download = useCallback(async (model: string) => {
        setDownloading(model);
        setRequestsPending((n) => n + 1);
        setError(null);
        try {
            if (!(await requestDownload(model))) {
                setPickAfterDownload((p) => (p?.model === model ? null : p));
                return;
            }
            await load(true);
        } catch (err) {
            setPickAfterDownload((p) => (p?.model === model ? null : p));
            setError(requestErrorText(err));
        } finally {
            setDownloading(null);
            setRequestsPending((n) => n - 1);
        }
    }, [load, requestDownload]);

    const startDownload = useCallback((model: string, provider: ProviderInfo, pick: boolean) => {
        setPendingDownload(null);
        if (pick) {
            pollsWithoutProgress.current = 0;
            setAutoSwitchError(null);
            setPickAfterDownload({ model, provider });
        }
        void download(model);
    }, [download]);

    /** Switch to *model*; returns why it failed, or null. */
    const choose = useCallback(async (model: string, provider: ProviderInfo): Promise<string | null> => {
        if (provider.remote && !active?.remote && pendingCloud?.model !== model) {
            setPendingCloud({ model, provider });
            return null;
        }
        setPendingCloud(null);
        if (turnRunning) {
            // The running reply keeps its model; this one starts with the next message.
            queue(model === active?.model ? null : model);
            setOpen(false);
            return null;
        }
        setSwitching(model);
        setError(null);
        try {
            await select(model);
            setAutoSwitchError(null);
            setOpen(false);
            return null;
        } catch (err) {
            const message = requestErrorText(err);
            setError(message);
            return message;
        } finally {
            setSwitching(null);
        }
    }, [active?.model, active?.remote, pendingCloud, queue, select, turnRunning]);

    useEffect(() => {
        // Wait out the download request itself; until it answers, the row still reads "not downloaded".
        if (!pickAfterDownload || !groups || groups.some((g) => g.pending) || requestsPending > 0) return;
        const { model, provider } = pickAfterDownload;
        // Count each refreshed list once, not every effect run (`choose` changes too).
        const missedPoll = () => {
            if (lastCountedList.current !== groups) {
                lastCountedList.current = groups;
                pollsWithoutProgress.current += 1;
            }
            return pollsWithoutProgress.current >= PICK_START_POLLS;
        };
        const m = groups.flatMap((g) => g.models).find((x) => x.id === model);
        if (!m) {
            if (!missedPoll()) return;
            setPickAfterDownload(null);
            setAutoSwitchError(t('modelMenu.autoSwitch.gone', { name: displayModelName(model) }));
            return;
        }
        if (isDownloading(m)) {
            pollsWithoutProgress.current = 0;
            return;
        }
        const progress = m.download_progress;
        if (progress?.state === 'error') {
            setPickAfterDownload(null);
            setAutoSwitchError(t('modelMenu.autoSwitch.downloadFailed', { name: displayModelName(model), reason: progress.message ?? t.bare('modelMenu.autoSwitch.noReason') }));
            return;
        }
        // The model list can lag the finished download by a poll; "complete" already means downloaded.
        if (progress?.state !== 'complete' && modelState(m) === 'not_downloaded') {
            if (!missedPoll()) return;
            setPickAfterDownload(null);
            setAutoSwitchError(t('modelMenu.autoSwitch.neverStarted', { name: displayModelName(model) }));
            return;
        }
        setPickAfterDownload(null);
        void choose(model, provider).then((failed) => {
            if (failed) setAutoSwitchError(t('modelMenu.autoSwitch.switchFailed', { name: displayModelName(model), reason: failed }));
        });
    }, [groups, pickAfterDownload, requestsPending, choose, t]);

    const modeOf = (g: ProviderModels): RunModeId => runModeOfProvider(g.provider);
    const chatOf = (mode: RunModeId) => view?.modes.find((m) => m.id === mode)?.chat.model ?? null;
    const cloudChat = chatOf('cloud');
    const trimmedQuery = query.trim().toLowerCase();
    const searching = trimmedQuery.length > 0;
    const rowLabels = Object.fromEntries((groups ?? []).map((g) => [g.provider.id, distinctModelLabels(g.models)]));
    // Rows a collapsed Fireworks list still shows: the model in use and the one Cloud is set to.
    const kept = (id: string) => sameModelId(currentModel, id) || (!!cloudChat && sameListedModel(cloudChat, id));
    const fireworksCollapsed = (provider: ProviderInfo, models: ProviderModel[]) =>
        provider.id === 'fireworks' && !showAllFireworksModels && !searching && models.some((m) => m.rank !== null);
    const fireworksVisibleModels = (provider: ProviderInfo, models: ProviderModel[]) =>
        fireworksCollapsed(provider, models)
            ? models.filter((m) => m.rank !== null || kept(m.id))
            : models;
    const fireworksHasHiddenModels = (provider: ProviderInfo, models: ProviderModel[]) =>
        fireworksCollapsed(provider, models)
        && models.some((m) => m.rank === null && !kept(m.id));
    const orderedGroups = groups && orderGroups(groups, active?.provider, currentModel);
    const shownGroups = !orderedGroups || !searching
        ? orderedGroups
        : orderedGroups
            .map((g) => {
                const pName = providerName(t, g.provider).toLowerCase();
                const providerMatches = pName.includes(trimmedQuery) || g.provider.id.toLowerCase().includes(trimmedQuery);
                const labelsForProvider = rowLabels[g.provider.id] ?? {};
                const models = providerMatches
                    ? g.models
                    : g.models.filter((m) => (
                        m.id.toLowerCase().includes(trimmedQuery)
                        || (m.display_name ?? '').toLowerCase().includes(trimmedQuery)
                        || (labelsForProvider[m.id] ?? '').toLowerCase().includes(trimmedQuery)
                    ));
                return { ...g, models };
            })
            .filter((g) => g.models.length > 0);
    const hasAnyModels = !!groups?.some((g) => g.models.length > 0);
    const groupsIn = (mode: RunModeId) => (shownGroups ?? []).filter((g) => modeOf(g) === mode);
    /** Nothing read yet says whether *mode* can be used, so it can't be picked. */
    const isUnknown = (mode: RunModeId) => (mode !== 'local' && !providersKnown)
        || groupsIn(mode).some((g) => g.pending && g.models.length === 0);
    const reading = !providersKnown || !!groups?.some((g) => g.pending);
    const isExpanded = (mode: RunModeId) => searching || expanded[mode];
    const queuedGroup = queued ? groups?.find((g) => g.models.some((m) => sameModelId(queued, m.id))) : undefined;
    // The mode new messages run in: a queued pick already counts.
    const activeMode: RunModeId | null = active?.model && !(active.lost && active.place === null) ? runModeOfProvider({ id: active.provider, remote: !!active.remote }) : null;
    const currentMode: RunModeId | null = queuedGroup ? modeOf(queuedGroup) : activeMode;
    // The gateway shows only where its menus would list it, or while it is the one in use.
    const shownModes = MODES.filter((mode) => mode !== 'gateway'
        || groupsIn('gateway').length > 0 || currentMode === 'gateway' || activeMode === 'gateway');
    const visibleModes = searching ? shownModes.filter((mode) => groupsIn(mode).length > 0) : shownModes;
    // The row Tab lands on: the last one focused, else the mode in use, else the first.
    const pickable = visibleModes.flatMap((mode) => [
        `mode:${mode}`,
        ...(isExpanded(mode) ? groupsIn(mode).flatMap(({ provider, models }) => [
            ...(provider.key_state === KEY_LOCKED ? [`unlock:${provider.id}`] : []),
            ...(provider.remote && !provider.models_discovered ? [`key:${provider.id}`] : []),
            ...fireworksVisibleModels(provider, models)
                .filter((m) => switching === null && !isDownloading(m))
                .map((m) => m.id),
            ...(fireworksHasHiddenModels(provider, models) ? [`showall:${provider.id}`] : []),
        ]) : []),
    ]);
    const tabRow = activeRow && pickable.includes(activeRow)
        ? activeRow
        : currentMode ? `mode:${currentMode}` : pickable[0];
    const rowProps = (row: string) => ({
        role: 'option' as const,
        tabIndex: row === tabRow ? 0 : -1,
        'data-row': row,
        onFocus: () => setActiveRow(row),
        onBlur: () => setInfoRow(null),
    });

    /** Pick *m*: switch to it, or ask about the download it needs first. */
    const pickModel = (m: ProviderModel, provider: ProviderInfo) => {
        if (provider.remote || modelState(m) !== 'not_downloaded') {
            // A pick made since outranks one waiting on a download.
            setPickAfterDownload(null);
            setPendingDownload(null);
            return void choose(m.id, provider);
        }
        // One question open at a time.
        setPendingCloud(null);
        setPendingDownload({ model: m.id, provider, pick: true });
    };

    /** The model *mode* is set to, as its provider lists it. */
    const listedChat = (mode: RunModeId) => {
        const target = chatOf(mode);
        if (!target) return undefined;
        return groupsIn(mode)
            .flatMap((g) => g.models.map((m) => ({ m, provider: g.provider })))
            .find(({ m }) => sameListedModel(target, m.id));
    };

    /** Switch to *mode* on its chat model. The mode in use opens its model list instead. */
    const pickMode = (mode: RunModeId) => {
        if (mode === currentMode) {
            if (!searching) setExpanded((x) => ({ ...x, [mode]: !x[mode] }));
            return;
        }
        // Whatever stands in the way (a key to add, a download, a question) shows in the open list.
        setExpanded((x) => ({ ...x, [mode]: true }));
        const hit = listedChat(mode);
        const target = chatOf(mode);
        if (hit) return pickModel(hit.m, hit.provider);
        if (target && groupsIn(mode).some((g) => g.models.length > 0)) {
            setError(t(`runMode.modelNotListed.${mode}`, { name: displayModelName(target) }));
        }
    };

    /** The line under a mode's name: its chat model, or what stands in the way of using it. */
    const modeState = (mode: RunModeId): { text: string; warning: boolean } | null => {
        if (active?.lost && !queued && mode === currentMode) return { text: `${lostModelShort(t, active.lost)} · ${active.lost.name}`, warning: true };
        const inMode = groupsIn(mode);
        const target = chatOf(mode);
        const name = target ? displayModelName(target) : null;
        if (mode !== 'local') {
            if (inMode.some((g) => g.provider.blocked)) return { text: t('settings.privacy.localOnlyBlocked'), warning: true };
            if (!providersKnown) return name ? { text: name, warning: false } : null;
            const connected = inMode.filter((g) => g.provider.models_discovered);
            if (connected.length === 0 && mode === 'gateway') {
                return { text: t('runMode.gatewayNotConnected'), warning: currentMode === 'gateway' };
            }
            if (connected.length === 0) {
                // A key that found no models was rejected, or the provider didn't answer.
                const keyed = inMode.find((g) => g.provider.key_source)?.provider;
                return keyed
                    ? { text: t('runMode.keyNotWorking', { provider: providerName(t, keyed) }), warning: true }
                    : { text: t('runMode.needsKey'), warning: currentMode === 'cloud' };
            }
            const failed = connected.find((g) => g.error);
            if (failed && connected.every((g) => g.models.length === 0)) return { text: failed.error!, warning: true };
            return name ? { text: name, warning: false } : null;
        }
        const hit = listedChat(mode);
        if (name && hit && modelState(hit.m) === 'not_downloaded' && !isDownloading(hit.m)) {
            return { text: t('runMode.notDownloaded', { name }), warning: true };
        }
        if (name && hit?.m.tight) return { text: t('runMode.tight', { name }), warning: true };
        return name ? { text: name, warning: false } : null;
    };

    const lost = !queued && chipModel === active?.model ? active?.lost : null;
    const chipMode: RunModeId | null = lost ? (active?.place === 'cloud' ? 'cloud' : null) : place ? (place.gateway ? 'gateway' : place.remote ? 'cloud' : 'local') : null;
    const Icon = !lost && place?.endpoint ? Server : chipMode ? MODE_ICONS[chipMode] : HelpCircle;
    const name = chipModel ? displayModelName(chipModel) : t('runMode.noModel');
    const label = place?.endpoint ? t('runMode.endpoint') : chipMode ? t(`runMode.${chipMode}`) : t('runMode.unknown');
    // A queued switch to the other mode is named by the mode; within a mode, by the model.
    const queuedMode: RunModeId | null = !queued ? null
        : queuedGroup ? modeOf(queuedGroup)
        : runModeOfModelId(queued);
    const queuedCrossesMode = !!queuedMode && queuedMode !== chipMode;
    const notDownloaded = active?.downloaded === false && chipModel === active.model;
    const title = autoSwitchError
        ? autoSwitchError
        : queueError
        ? queueError
        : queued
            ? t('modelChip.queuedTitle', { model: displayModelName(queued) })
            : active?.config_error
                ? active.config_error
                : lost
                    ? lostModelText(t, lost)
                : notDownloaded
                    ? t('modelChip.notDownloadedTitle', { name })
                    : !place
                        ? UNKNOWN_PLACE_TITLE
                        // The server writes the model name as Markdown code; a tooltip shows backticks literally.
                        : place.description?.replace(/`/g, '')
                            ?? `${name} · ${place.remote ? t('modelStatus.runsRemote', { name: place.label }) : t('modelStatus.runsHere')}`;

    return (
        <div className="composer-chip-wrap run-mode-chip-wrap">
            {downloadPrompt}
            <button
                ref={anchor}
                type="button"
                className={`composer-chip${notDownloaded || lost || queueError || autoSwitchError ? ' is-warning' : ''}`}
                onClick={() => setOpen((v) => !v)}
                aria-haspopup="dialog"
                aria-expanded={open}
                title={title}
            >
                <Icon size={13} aria-hidden="true" />
                <span className="composer-chip-label" dir="auto">{label}</span>
                {/* The title names it for a screen reader. */}
                {chipModel && !queued && <bdi dir="ltr" className="composer-chip-detail is-model" aria-hidden="true">{displayModelName(chipModel)}</bdi>}
                {queued && (
                    <span className="composer-chip-next">
                        <ArrowRight size={11} className="composer-chip-next-arrow" aria-hidden="true" />
                        {queuedCrossesMode
                            ? <bdi className="composer-chip-next-model">{t.bare(`runMode.${queuedMode}`)}</bdi>
                            : <bdi dir="ltr" className="composer-chip-next-model">{displayModelName(queued)}</bdi>}
                        <span className="composer-chip-next-tag">{t.bare('modelChip.next')}</span>
                    </span>
                )}
                {notDownloaded && <Download size={12} aria-label={t('modelChip.notDownloaded')} />}
                {lost && !autoSwitchError && <AlertCircle size={12} aria-label={lostModelShort(t, lost)} />}
                {autoSwitchError && <AlertCircle size={12} aria-label={t('modelChip.switchFailed')} />}
                <ChevronDown size={12} aria-hidden="true" />
            </button>
            <Popover open={open} onClose={close} anchor={anchor} label={t('runMode.menuLabel')} align="end" className="model-menu run-mode-menu">
                {turnRunning && (
                    <div className="popover-message" role="status">
                        {chipModel
                            ? t('modelMenu.keepsModel', { model: displayModelName(chipModel) })
                            : t('modelMenu.keepsItsModel')}
                    </div>
                )}
                {autoSwitchError && <div className="popover-message is-error" role="alert">{autoSwitchError}</div>}
                {queueError && <div className="popover-message is-error" role="alert">{queueError}</div>}
                {error && <div className="popover-message is-error" role="alert">{error}</div>}
                {(!groups || !view) && !error && (
                    <div className="popover-message"><Loader2 size={13} className="spin" /> {t('modelMenu.loading')}</div>
                )}
                {groups && view && (hasAnyModels || reading) && (
                    <div className="run-mode-search-wrap">
                        <Search size={13} className="run-mode-search-icon" aria-hidden="true" />
                        <input
                            ref={searchInput}
                            type="search"
                            className="run-mode-search"
                            value={query}
                            onChange={(e) => setQuery(e.target.value)}
                            onKeyDown={onSearchKey}
                            placeholder={t('settings.model.search')}
                            aria-label={t('settings.model.search')}
                        />
                    </div>
                )}
                {groups && view && (
                <div ref={list} role="listbox" aria-label={t('runMode.menuLabel')} aria-busy={reading || undefined} onKeyDown={onListKey}>
                {searching && visibleModes.length === 0 && !reading && (
                    <div className="popover-message">{t('settings.model.noMatch')}</div>
                )}
                {visibleModes.map((mode) => {
                    const state = modeState(mode);
                    const ModeIcon = MODE_ICONS[mode];
                    const modeName = t(`runMode.${mode}`);
                    return (
                    <div key={mode} role="group" aria-label={modeName} className="run-mode-group">
                    <div className="popover-row">
                        <button
                            type="button"
                            className="popover-item run-mode-item"
                            {...rowProps(`mode:${mode}`)}
                            aria-selected={currentMode === mode}
                            onClick={() => pickMode(mode)}
                            disabled={switching !== null || (mode !== currentMode && isUnknown(mode))}
                        >
                            <span className="popover-item-check" aria-hidden="true">
                                {currentMode === mode ? <Check size={13} /> : null}
                            </span>
                            <span className="popover-item-body">
                                <span className="popover-item-title run-mode-name">
                                    <ModeIcon size={13} aria-hidden="true" /> {modeName}
                                </span>
                                <span className="popover-item-note">{t(`runMode.${mode}Note`)}</span>
                                {state && (
                                    <span className={`popover-item-note run-mode-state${state.warning ? ' is-warning' : ''}`}>
                                        {state.text}
                                    </span>
                                )}
                            </span>
                        </button>
                        <button
                            type="button"
                            className="run-mode-expand"
                            aria-expanded={isExpanded(mode)}
                            aria-label={t(`runMode.showModels.${mode}`)}
                            title={t(`runMode.showModels.${mode}`)}
                            // ArrowRight on the mode's row opens it, so the list keeps one Tab stop.
                            tabIndex={-1}
                            disabled={searching}
                            onClick={() => { if (!searching) setExpanded((x) => ({ ...x, [mode]: !x[mode] })); }}
                        >
                            {isExpanded(mode)
                                ? <ChevronDown size={13} aria-hidden="true" />
                                : <ChevronRight size={13} className="run-mode-chevron" aria-hidden="true" />}
                        </button>
                    </div>
                    {isExpanded(mode) && !searching && isUnknown(mode) && (
                        <div className="popover-message" role="status"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('modelMenu.loading')}</div>
                    )}
                    {isExpanded(mode) && groupsIn(mode).map(({ provider, models, error: groupError, pending }) => (
                    <div key={provider.id} role="group" aria-label={providerName(t, provider)} className="run-mode-models">
                        {mode === 'cloud' && (
                            <div className="popover-heading popover-heading-row">
                                <span>{providerName(t, provider)}</span>
                                {canRefresh(provider) && (
                                    <button
                                        type="button"
                                        className="popover-heading-action"
                                        onClick={() => void refreshProvider(provider)}
                                        disabled={refreshingProvider !== null}
                                        aria-label={t('modelMenu.refreshProvider', { provider: providerName(t, provider) })}
                                        title={t('modelMenu.refreshProvider', { provider: providerName(t, provider) })}
                                        tabIndex={0}
                                    >
                                        <RotateCw size={12} className={refreshingProvider === provider.id ? 'spin' : undefined} aria-hidden="true" />
                                    </button>
                                )}
                            </div>
                        )}
                        {groupError && <div className="popover-message is-error">{groupError}</div>}
                        {provider.key_state === KEY_WAITING ? (
                            <div className="popover-message" role="status">
                                <Loader2 size={13} className="spin" aria-hidden="true" /> {provider.key_message}
                            </div>
                        ) : provider.key_state === KEY_LOCKED ? (
                            <button
                                type="button"
                                className="popover-item"
                                {...rowProps(`unlock:${provider.id}`)}
                                aria-selected={false}
                                onClick={() => void retryKeyStore()}
                            >
                                <span className="popover-item-check"><KeyRound size={13} aria-hidden="true" /></span>
                                <span className="popover-item-body">
                                    <span className="popover-item-title">{t('settings.key.unlockAgain')}</span>
                                    <span className="popover-item-note">{t('settings.key.storeLocked')}</span>
                                </span>
                            </button>
                        ) : provider.remote && !provider.models_discovered && (
                            <button
                                type="button"
                                className="popover-item"
                                {...rowProps(`key:${provider.id}`)}
                                aria-selected={false}
                                onClick={() => { setOpen(false); openSettings('model', provider.id); }}
                            >
                                <span className="popover-item-check"><KeyRound size={13} aria-hidden="true" /></span>
                                <span className="popover-item-body">
                                    <span className="popover-item-title">{t(provider.key_source ? 'runMode.settings.checkKey' : 'modelMenu.addKey')}</span>
                                    <span className="popover-item-note">{t(provider.key_source ? 'modelMenu.replaceInSettings' : 'modelMenu.connectInSettings', { provider: provider.name })}</span>
                                </span>
                            </button>
                        )}
                        {!groupError && !pending && models.length === 0 && provider.models_discovered !== false && (
                            <div className="popover-message">{t('modelMenu.noModels')}</div>
                        )}
                        {fireworksVisibleModels(provider, models).map((m, i, visible) => {
                            const firstToDownload = !provider.remote
                                && toDownload(m, currentModel)
                                && i === visible.findIndex((v) => toDownload(v, currentModel));
                            const current = sameModelId(queued ?? active?.model, m.id);
                            const modelName = rowLabels[provider.id][m.id];
                            const details = modelDetails(m, provider.remote, t);
                            const infoId = `${listId}-info-${provider.id}-${m.id}`;
                            return (
                                <Fragment key={m.id}>
                                    {firstToDownload && (
                                        <div className="popover-subheading">{t('modelMenu.availableToDownload')}</div>
                                    )}
                                    <div className="popover-row">
                                        <button
                                            type="button"
                                            className="popover-item"
                                            onClick={() => pickModel(m, provider)}
                                            disabled={switching !== null || isDownloading(m)}
                                            {...rowProps(m.id)}
                                            aria-selected={current}
                                            aria-describedby={infoRow === m.id ? infoId : undefined}
                                        >
                                            <span className="popover-item-check" aria-hidden="true">
                                                {switching === m.id ? <Loader2 size={13} className="spin" /> : current ? <Check size={13} /> : null}
                                            </span>
                                            <span className="popover-item-body is-inline">
                                                <span className="popover-item-title is-model">{modelName}</span>
                                                {provider.remote && <ProviderModelWarning model={m} />}
                                                {!provider.remote && <SupportTag support={m.support} experimental={!!m.experimental} backendUntested={!!m.backend_untested} />}
                                                {!provider.remote && m.size_gb ? (
                                                    <span className="popover-item-meta"><bdi dir="ltr">{m.size_gb} GB</bdi></span>
                                                ) : null}
                                            </span>
                                        </button>
                                        <InfoBubble
                                            label={t('modelMenu.aboutModel', { name: modelName })}
                                            warning={!!m.placement?.warning}
                                            id={infoId}
                                            pinned={infoRow === m.id}
                                            onUnpin={closeInfo}
                                            // The row's ArrowRight opens it, so the icon needs no Tab stop.
                                            tabIndex={-1}
                                        >
                                            <div className="info-bubble-title"><bdi dir="ltr">{modelName}</bdi></div>
                                            {details.length > 0 && (
                                                <ul className="info-bubble-lines">
                                                    {details.map((d) => <li key={d.key}>{d.content}</li>)}
                                                </ul>
                                            )}
                                            {m.placement?.warning && (
                                                <ul className="info-bubble-lines">
                                                    <li className="is-warning">{m.placement.warning}</li>
                                                </ul>
                                            )}
                                            <div className="info-bubble-id" dir="ltr">{m.id}</div>
                                        </InfoBubble>
                                        <span className="popover-row-state">
                                            {!provider.remote && (
                                                <StateMark
                                                    m={m}
                                                    busy={downloading !== null}
                                                    onDownload={() => { setPendingCloud(null); setPendingDownload({ model: m.id, provider, pick: false }); }}
                                                />
                                            )}
                                        </span>
                                    </div>
                                    {pendingDownload?.model === m.id && pendingDownload.provider.id === provider.id && (
                                        <div ref={consent} className="popover-message model-download-confirm" role="alert">
                                            <span>
                                                <MarkedText text={m.size_gb
                                                    ? t('modelMenu.downloadConfirm', { name: markLtr(modelName), size: markLtr(`${m.size_gb} GB`) })
                                                    : t('modelMenu.downloadConfirmNoSize', { name: markLtr(modelName) })} />
                                                {pendingDownload.pick && ` ${t('modelMenu.switchWhenDone')}`}
                                            </span>
                                            <span className="model-download-confirm-actions">
                                                <button
                                                    type="button"
                                                    className="btn-primary"
                                                    onClick={() => startDownload(m.id, provider, pendingDownload.pick)}
                                                >
                                                    {t('modelMenu.download')}
                                                </button>
                                                <button type="button" className="btn-secondary" onClick={() => setPendingDownload(null)}>
                                                    {t('modelMenu.cancel')}
                                                </button>
                                            </span>
                                        </div>
                                    )}
                                    {pendingCloud?.model === m.id && pendingCloud.provider.id === provider.id && (
                                        // Next to the clicked row, so a long list can't hide it.
                                        <div ref={consent} className="popover-message" role="alert">
                                            {providerNotice(t, pendingCloud.provider)}{' '}
                                            <button type="button" className="link-btn" onClick={() => choose(pendingCloud.model, pendingCloud.provider)}>
                                                {t('modelMenu.useModel', { name: displayModelName(pendingCloud.model) })}
                                            </button>
                                        </div>
                                    )}
                                </Fragment>
                            );
                        })}
                        {fireworksHasHiddenModels(provider, models) && (
                            <button
                                type="button"
                                className="popover-item"
                                {...rowProps(`showall:${provider.id}`)}
                                aria-selected={false}
                                onClick={() => {
                                    focusFirstShown.current = provider.id;
                                    setShowAllFireworksModels(true);
                                }}
                            >
                                <span className="popover-item-check" />
                                <span className="popover-item-body">
                                    <span className="popover-item-title">{t('settings.model.showAll')}</span>
                                </span>
                            </button>
                        )}
                    </div>
                    ))}
                    </div>
                    );
                })}
                </div>
                )}
                {unavailable > 0 && expanded.local && (
                    <button
                        type="button"
                        className="popover-item"
                        onClick={() => { setOpen(false); openSettings('model'); }}
                    >
                        <span className="popover-item-check" />
                        <span className="popover-item-body">
                            <span className="popover-item-note">{t.plural('modelMenu.unavailable', unavailable)}</span>
                        </span>
                    </button>
                )}
                <div className="popover-divider" />
                <button
                    type="button"
                    className="popover-item"
                    onClick={() => { setOpen(false); openSettings('model'); }}
                >
                    <span className="popover-item-check"><SlidersHorizontal size={13} aria-hidden="true" /></span>
                    <span className="popover-item-body">
                        <span className="popover-item-title">{t('runMode.customizeMenu')}</span>
                    </span>
                </button>
            </Popover>
        </div>
    );
}

/** Shortcuts to the actual settings panes, never a second copy of their switches. */
function AdvancedMenu() {
    const t = useT();
    const openSettings = useChatStore((s) => s.openSettings);
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const close = useCallback(() => setOpen(false), []);
    const label = t('settings.section.advanced');
    const choices = [
        { section: 'model', Icon: SlidersHorizontal, title: 'runMode.customize', target: 'run-mode' },
        { section: 'features', Icon: Sparkles, title: 'settings.section.features', target: null },
        { section: 'general', Icon: Keyboard, title: 'settings.shortcuts', target: 'shortcuts' },
        { section: 'advanced', Icon: Wrench, title: 'composer.advanced.server', target: null },
    ] as const;
    const move = (e: KeyboardEvent<HTMLButtonElement>) => {
        if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
        const item = e.currentTarget;
        let next: Element | null | undefined;
        switch (e.key) {
            case 'ArrowDown': next = item.nextElementSibling; break;
            case 'ArrowUp': next = item.previousElementSibling; break;
            case 'Home': next = item.parentElement?.firstElementChild; break;
            case 'End': next = item.parentElement?.lastElementChild; break;
            default: return;
        }
        e.preventDefault();
        if (next instanceof HTMLButtonElement) next.focus();
    };
    return (
        <div className="composer-chip-wrap composer-advanced">
            <button type="button" ref={anchor} className="composer-chip run-mode-customize"
                onClick={() => setOpen((v) => !v)} aria-haspopup="dialog" aria-expanded={open}
                aria-label={label} title={label}>
                <SlidersHorizontal size={13} aria-hidden="true" />
                <span className="run-mode-customize-word">{label}</span>
                <ChevronDown size={12} aria-hidden="true" />
            </button>
            <Popover open={open} onClose={close} anchor={anchor} label={label} placement="below" className="composer-options">
                {choices.map(({ section, Icon, title, target }) => (
                    <button key={section} type="button" className="popover-item" onKeyDown={move} onClick={() => {
                        close();
                        anchor.current?.focus();
                        if (target) jumpToSetting({ section, target: `[data-settings-target="${target}"]` });
                        else openSettings(section);
                    }}>
                        <Icon size={15} aria-hidden="true" />
                        <span className="popover-item-title">{t(title)}</span>
                    </button>
                ))}
            </Popover>
        </div>
    );
}
