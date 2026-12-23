// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Bot, ChevronDown, Download, Loader2 } from 'lucide-react';
import { BusyChatLinks } from '../BusyChatLinks';
import { RadioGroup } from '../RadioGroup';
import { useT } from '../../i18n/useT';
import { ref, type MessageKey, type Param } from '../../i18n/registry';
import * as api from '../../services/api';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useChatStore } from '../../stores/chatStore';
import type { AgentProgram, AgentPrograms, FlagshipAgent } from '../../types';
import { agentName, AgentDownloadRow, useAgentDownload } from './AgentDownload';
import { formatBytes } from './format';
import './setup.css';

interface Option {
    id: FlagshipAgent;
    label: MessageKey;
    more: MessageKey;
}

const OPTIONS: Option[] = [
    { id: 'gaiacpp', label: 'setup.agent.gaiacpp', more: 'setup.agent.gaiacppMore' },
    { id: 'gaiapy', label: 'setup.agent.gaiapy', more: 'setup.agent.gaiapyMore' },
];

/** What changes for the user on gaiacpp, each checked against the sidecar (docs/cpp/gaia-agent.mdx). */
const DIFFERENCES: MessageKey[] = [
    'setup.agent.diff.undo',
    'setup.agent.diff.search',
    'setup.agent.diff.media',
    'setup.agent.diff.context',
];

/** Why gaiacpp can't be downloaded, in the UI's words rather than the server's English. */
export const WHY: Record<NonNullable<AgentProgram['unavailable_code']>, MessageKey> = {
    no_release: 'setup.agent.why.noRelease',
    custom_build: 'setup.agent.why.customBuild',
    unreachable: 'setup.agent.why.unreachable',
    unverifiable: 'setup.agent.why.unverifiable',
};

const SAVE_ERRORS: Record<string, MessageKey> = {
    agent_switch_chat_busy: 'setup.agent.error.chatBusy',
    agent_switch_setup_busy: 'setup.agent.error.setupBusy',
    agent_switch_terminal_busy: 'setup.agent.error.terminalBusy',
    gaiacpp_not_installed: 'setup.agent.error.notInstalled',
};

const messageOf = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** A chat with a turn in flight, which a switch would cut off. */
export interface BusyChat {
    id: string;
    title: string;
    /** Paused on an approval or a question only the person can answer. */
    waiting: boolean;
}

/** The chats a refused switch names, none when the server named none. */
export function busyChats(err: unknown): BusyChat[] {
    const chats = err instanceof api.ApiError && err.reason === 'agent_switch_chat_busy' ? err.body?.chats : null;
    if (!Array.isArray(chats)) return [];
    return chats.flatMap((c: Record<string, unknown>) => (
        typeof c?.id === 'string'
            ? [{ id: c.id, title: typeof c.title === 'string' ? c.title : '', waiting: c.waiting === true }]
            : []
    ));
}

export function saveErrorParam(err: unknown): Param {
    if (err instanceof api.ApiError && err.reason) {
        const key = SAVE_ERRORS[err.reason];
        const chats = busyChats(err);
        if (key && chats.length > 0 && chats.every((c) => c.waiting)) {
            return ref('setup.agent.error.chatWaiting.other', { n: chats.length });
        }
        if (key) return ref(key, { name: agentName('gaiacpp') });
        if (
            err.reason === 'agent_stop_failed'
            && typeof err.body?.agent === 'string'
            && typeof err.body?.error === 'string'
        ) {
            return ref('setup.agent.error.stopFailed', { agent: err.body.agent, error: err.body.error });
        }
    }
    return messageOf(err);
}

/** Setup's pick: saved on Continue, and downloaded first when `download` is set. */
export interface AgentPick {
    id: FlagshipAgent;
    download: boolean;
    /** The agent saved now (possibly one this version can't run), which setup carries on with if the pick can't be had. */
    current: string;
    /** The pick's size, for setup's download total; null when it couldn't be read. */
    sizeBytes?: number | null;
}

interface Props {
    /** In Settings: a settings card; a gaiacpp not on this PC has a Download button, and switches once that finishes. */
    inSettings?: boolean;
    disabled?: boolean;
    /** Setup: the agent picked here, held until Continue; null keeps the one in use. */
    pending?: FlagshipAgent | null;
    onPending?: (pick: AgentPick | null) => void;
    /** Gives the title this id and lets it take focus, so setup can open Customize at the agent. */
    headingId?: string;
}

/** Which program runs the GAIA agent: the Python one or the native C++ one. */
export function AgentChoice({ inSettings = false, disabled = false, pending = null, onPending, headingId }: Props) {
    const t = useT();
    const ids = useId();
    const titleId = headingId ?? `${ids}-title`;
    const moreId = `${ids}-more`;
    const offId = `${ids}-off`;
    const oldId = `${ids}-old`;
    const [listing, setListing] = useState<AgentPrograms | null>(null);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [saveError, setSaveError] = useState<Param | null>(null);
    const [busy, setBusy] = useState<BusyChat[]>([]);
    const [saving, setSaving] = useState(false);
    const [open, setOpen] = useState(false);
    const mounted = useRef(true);

    const save = useCallback(async (id: FlagshipAgent, previous: string) => {
        setSaving(true);
        setSaveError(null);
        setBusy([]);
        setListing((l) => (l ? { ...l, current: id } : l));
        try {
            const updated = await api.updateSettings({ flagship_agent: id });
            // The switch stopped the running agent; the next message starts the saved one.
            useActiveAgentStore.getState().setCurrent(updated.flagship_agent);
            if (mounted.current) setListing((l) => (l ? { ...l, current: updated.flagship_agent, running: null } : l));
        } catch (err) {
            if (!mounted.current) return;
            setSaveError(saveErrorParam(err));
            setBusy(busyChats(err));
            // A 422 or 409 saved nothing; any other failure may have saved it, so read back what the server holds.
            const refused = err instanceof api.ApiError && (err.httpStatus === 422 || err.httpStatus === 409);
            const back = refused ? null : await api.getAgentPrograms().catch(() => null);
            if (mounted.current) setListing((l) => back ?? (l ? { ...l, current: previous } : l));
        } finally {
            if (mounted.current) setSaving(false);
        }
    }, []);

    const currentRef = useRef<string>('gaiacpp');
    currentRef.current = listing?.current ?? 'gaiacpp';
    // Switch only after a first download the user started here with Download; an update, or one followed in, never switches.
    const switchAfter = useRef(false);
    const { job, start, follow, interrupted } = useAgentDownload((startedHere) => {
        const before = currentRef.current;
        void api.getAgentPrograms()
            .then((l) => { if (mounted.current) setListing(l); }, (err: unknown) => console.warn('[AgentChoice] could not re-read the agents after the download', err))
            .then(() => { if (mounted.current && startedHere && switchAfter.current) void save('gaiacpp', before); });
    });
    const download = (thenSwitch: boolean) => {
        switchAfter.current = thenSwitch;
        void start();
    };

    useEffect(() => {
        mounted.current = true;
        api.getAgentPrograms()
            .then((l) => {
                if (!mounted.current) return;
                setListing(l);
                if (inSettings) follow(l.download);
            })
            .catch((err: unknown) => { if (mounted.current) setLoadError(messageOf(err)); });
        return () => { mounted.current = false; };
    }, [inSettings, follow]);

    const program = (id: FlagshipAgent): AgentProgram | undefined => listing?.programs.find((p) => p.id === id);
    // gaiapy is always selectable, whatever the listing says, so nobody is locked out of switching back.
    const installed = (p: AgentProgram) => p.id === 'gaiapy' || p.installed;
    const off = (p: AgentProgram | undefined) => !!p && !installed(p) && !p.can_download;
    // In Settings a gaiacpp that isn't here is had through its Download button, never by selecting it.
    const needsDownload = (p: AgentProgram | undefined) => !!p && inSettings && !installed(p) && p.can_download;
    // A copy from another GAIA release still runs and can still be picked; Update replaces it with this release's.
    const outdated = (p: AgentProgram | undefined) => !!p && p.id === 'gaiacpp' && p.installed && p.update_available === true && p.can_download;
    const downloading = job?.state === 'downloading';
    const selected = pending ?? listing?.current;
    // A terminal session can start the other program than the one saved here.
    const otherRuns = !!listing?.running && listing.running !== listing.current;

    const choose = (id: FlagshipAgent) => {
        const p = program(id);
        if (!listing || !p || disabled || off(p)) return;
        // Setup saves nothing here: Continue gets the agent and saves it before setup's own test runs.
        if (!inSettings) {
            onPending?.(id === listing.current ? null : { id, download: !installed(p), current: listing.current, sizeBytes: p.size_bytes });
            return;
        }
        if (saving || downloading || needsDownload(p)) return;
        if (id !== listing.current || otherRuns) void save(id, listing.current);
    };

    const cpp = program('gaiacpp');
    // The default where this release has no gaiacpp to offer is gaiapy, so that is the one recommended.
    const recommended: FlagshipAgent = off(cpp) ? 'gaiapy' : 'gaiacpp';
    const oldNote = !outdated(cpp) ? null
        : cpp?.version && cpp.release_version ? t('setup.agent.outdated', { name: 'gaiacpp', found: cpp.version, expected: cpp.release_version })
            : t('setup.agent.outdatedNoVersion', { name: 'gaiacpp' });
    const why = cpp?.unavailable_code ? t(WHY[cpp.unavailable_code]) : cpp?.unavailable_reason;
    const cppNote: string | null = !cpp || installed(cpp) ? null
        : cpp.can_download ? t(inSettings ? 'setup.agent.downloadsOnButton' : 'setup.agent.downloadsLater')
            : why ? t('setup.agent.cantDownload', { reason: why })
                : t('setup.agent.notInstalledMore');

    return (
        <section className={`agent-choice${inSettings ? ' settings-card' : ''}`} aria-labelledby={titleId} aria-busy={saving || downloading || (!listing && !loadError)}>
            <h3 className={`agent-choice-title ${inSettings ? 'settings-label' : 'mc-job-title'}`} id={titleId} tabIndex={headingId ? -1 : undefined}>
                {!inSettings && <Bot size={18} className="duo" data-hue="moss" aria-hidden="true" />}
                {t('setup.agent.title')}
                {saving && <Loader2 size={13} className="spin" aria-hidden="true" />}
            </h3>
            {loadError && <p className="agent-choice-error" role="alert">{t('setup.agent.loadFailed', { error: loadError })}</p>}
            {listing && (
                <>
                    <RadioGroup className="setup-choices" aria-labelledby={titleId}>
                        {OPTIONS.map((o) => {
                            const p = program(o.id);
                            const unavailable = off(p);
                            const getIt = needsDownload(p);
                            const old = outdated(p);
                            // With Update beside it and the reason under it, the row needs no tag of its own.
                            const updateShown = old && !downloading && job?.state !== 'failed';
                            const row = (
                                <button
                                    key={o.id}
                                    type="button"
                                    role="radio"
                                    aria-checked={selected === o.id}
                                    aria-disabled={unavailable || getIt || disabled || undefined}
                                    aria-describedby={unavailable || getIt ? offId : old ? oldId : undefined}
                                    className={`setup-choice agent-choice-row${selected === o.id ? ' is-active' : ''}${unavailable ? ' is-disabled' : ''}${getIt ? ' is-pending' : ''}`}
                                    onClick={() => choose(o.id)}
                                >
                                    <span className="agent-choice-what">
                                        <span className="agent-choice-label">{t(o.label)}</span>
                                        <bdi dir="ltr" className="agent-choice-name">{o.id}</bdi>
                                        {p?.size_bytes != null && <bdi dir="ltr" className="agent-choice-size">{formatBytes(p.size_bytes)}</bdi>}
                                    </span>
                                    {o.id === recommended && <span className="setup-choice-tag">{t('setup.offer.recommended')}</span>}
                                    {unavailable && <span className="setup-choice-tag agent-choice-off">{t('setup.agent.notInstalled')}</span>}
                                    {p?.from_checkout && <span className="setup-choice-tag agent-choice-off is-quiet">{t('setup.agent.fromCheckout')}</span>}
                                    {old && !updateShown && <span className="setup-choice-tag agent-choice-off">{t('setup.agent.outOfDate')}</span>}
                                    {p && !installed(p) && !unavailable && !inSettings && (
                                        <span className="setup-choice-tag agent-choice-off is-quiet">{t('settings.model.notDownloaded')}</span>
                                    )}
                                </button>
                            );
                            // In view under the row: a greyed-out row that doesn't say why reads as broken.
                            if (unavailable) {
                                return (
                                    <div key={o.id} className="agent-choice-blocked">
                                        {row}
                                        <p id={offId} className="agent-choice-why" dir="auto">{cppNote}</p>
                                    </div>
                                );
                            }
                            // Out of date: said under the row, with Update beside it; the row itself still picks the agent.
                            if (old) {
                                const idle = !downloading && job?.state !== 'failed';
                                return (
                                    <div key={o.id} className="agent-choice-blocked">
                                        <div className={idle ? 'agent-choice-item' : undefined}>
                                            {row}
                                            {idle && (
                                                <button
                                                    type="button"
                                                    className="btn-secondary agent-choice-download"
                                                    onClick={() => download(false)}
                                                    disabled={saving || disabled}
                                                    aria-label={t('setup.agent.updateNamed', { name: o.id })}
                                                >
                                                    <Download size={13} aria-hidden="true" /> {t('setup.agent.update')}
                                                </button>
                                            )}
                                        </div>
                                        <p id={oldId} className="agent-choice-why">{oldNote}</p>
                                    </div>
                                );
                            }
                            // While its download runs, or after it failed, the card below has the bar or Retry instead.
                            if (!getIt || downloading || job?.state === 'failed') return row;
                            // Beside the radio, not inside it: a control inside a radio can't be reached.
                            return (
                                <div key={o.id} className="agent-choice-item">
                                    {row}
                                    <button
                                        type="button"
                                        className="btn-secondary agent-choice-download"
                                        onClick={() => download(true)}
                                        disabled={saving || disabled}
                                        aria-label={t('setup.agent.downloadNamed', { name: o.id })}
                                    >
                                        <Download size={13} aria-hidden="true" /> {t('setup.agent.download')}
                                    </button>
                                </div>
                            );
                        })}
                    </RadioGroup>
                    {inSettings && otherRuns && !saving && (
                        <p className="agent-choice-why" role="status">
                            {t('settings.agent.runningOther', { running: listing.running ?? '', current: listing.current })}
                        </p>
                    )}
                    {job && (job.state === 'downloading' || job.state === 'failed') && (
                        <AgentDownloadRow
                            job={job}
                            name="gaiacpp"
                            onRetry={() => void start()}
                            failedNote={t('setup.agent.stays', { name: agentName(listing.current) })}
                            interrupted={interrupted}
                        />
                    )}
                    <button type="button" className="agent-choice-more" aria-expanded={open} aria-controls={moreId} onClick={() => setOpen((v) => !v)}>
                        <ChevronDown size={13} className={`agent-choice-chevron${open ? ' is-open' : ''}`} aria-hidden="true" /> {t('setup.agent.compare')}
                    </button>
                    {/* Kept mounted while hidden: the row waiting on Download is described by its note here. */}
                    <div id={moreId} className="agent-choice-detail" hidden={!open}>
                        {OPTIONS.map((o) => (
                            <p key={o.id}>{t(o.more, { name: o.id })}</p>
                        ))}
                        <ul className="agent-choice-diffs">
                            {DIFFERENCES.map((key) => <li key={key}>{t(key, { name: 'gaiacpp', other: 'gaiapy' })}</li>)}
                        </ul>
                        {cppNote && !off(cpp) && <p id={offId}>{cppNote}</p>}
                        <p>{t(inSettings ? 'settings.agent.nextMessage' : 'setup.agent.hint')}</p>
                    </div>
                </>
            )}
            {saveError && (
                <div className="agent-choice-error" role="alert">
                    <p>{t('setup.agent.saveFailed', { error: saveError })}</p>
                    {inSettings && <BusyChatLinks chats={busy} onOpened={() => useChatStore.getState().closeSettings()} />}
                </div>
            )}
        </section>
    );
}
