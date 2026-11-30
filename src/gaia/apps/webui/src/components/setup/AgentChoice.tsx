// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { ChevronDown, Download, Loader2 } from 'lucide-react';
import { RadioGroup } from '../RadioGroup';
import { useT } from '../../i18n/useT';
import { ref, type MessageKey, type Param } from '../../i18n/registry';
import * as api from '../../services/api';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import type { AgentProgram, AgentPrograms, DownloadableAgent, FlagshipAgent } from '../../types';
import { AgentDownloadRow, runningDownload, useAgentDownload } from './AgentDownload';
import { formatBytes } from './format';
import './setup.css';

interface Option {
    id: FlagshipAgent;
    label: MessageKey;
    more: MessageKey;
    tag: MessageKey;
}

const OPTIONS: Option[] = [
    { id: 'gaiapy', label: 'setup.agent.gaiapy', more: 'setup.agent.gaiapyMore', tag: 'setup.offer.recommended' },
    { id: 'gaiacpp', label: 'setup.agent.gaiacpp', more: 'setup.agent.gaiacppMore', tag: 'setup.agent.beta' },
    { id: 'gaiacode', label: 'setup.agent.gaiacode', more: 'setup.agent.gaiacodeMore', tag: 'setup.agent.beta' },
];

/** What changes for the user on gaiacpp, each checked against the sidecar (docs/cpp/gaia-agent.mdx). */
const DIFFERENCES: MessageKey[] = [
    'setup.agent.diff.memory',
    'setup.agent.diff.undo',
    'setup.agent.diff.search',
    'setup.agent.diff.media',
    'setup.agent.diff.context',
];

/** Why a program can't be downloaded, in the UI's words rather than the server's English. */
export const WHY: Record<NonNullable<AgentProgram['unavailable_code']>, MessageKey> = {
    no_release: 'setup.agent.why.noRelease',
    unreachable: 'setup.agent.why.unreachable',
    unverifiable: 'setup.agent.why.unverifiable',
};

const SAVE_ERRORS: Record<string, MessageKey> = {
    agent_switch_chat_busy: 'setup.agent.error.chatBusy',
    agent_switch_setup_busy: 'setup.agent.error.setupBusy',
    gaiacpp_not_installed: 'setup.agent.error.notInstalled',
    agent_program_not_installed: 'setup.agent.error.programNotInstalled',
};

const messageOf = (err: unknown) => (err instanceof Error ? err.message : String(err));

export function saveErrorParam(err: unknown): Param {
    if (err instanceof api.ApiError && err.reason) {
        const key = SAVE_ERRORS[err.reason];
        if (key) return ref(key);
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
}

interface Props {
    /** In Settings: a settings card; a native program not on this PC has a Download button, and switches once that finishes. */
    inSettings?: boolean;
    disabled?: boolean;
    /** Setup: the agent picked here, held until Continue; null keeps the one in use. */
    pending?: FlagshipAgent | null;
    onPending?: (pick: AgentPick | null) => void;
    /** Gives the title this id and lets it take focus, so setup can open Customize at the agent. */
    headingId?: string;
}

/** Which program runs the GAIA agent: the Python one, the native assistant, or the native coding agent. */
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
    const [saving, setSaving] = useState(false);
    const [open, setOpen] = useState(false);
    const mounted = useRef(true);

    const save = useCallback(async (id: FlagshipAgent, previous: string) => {
        setSaving(true);
        setSaveError(null);
        setListing((l) => (l ? { ...l, current: id } : l));
        try {
            const updated = await api.updateSettings({ flagship_agent: id });
            useActiveAgentStore.getState().setCurrent(updated.flagship_agent);
            if (mounted.current) setListing((l) => (l ? { ...l, current: updated.flagship_agent } : l));
        } catch (err) {
            if (!mounted.current) return;
            setSaveError(saveErrorParam(err));
            // A 422 or 409 saved nothing; any other failure may have saved it, so read back what the server holds.
            const refused = err instanceof api.ApiError && (err.httpStatus === 422 || err.httpStatus === 409);
            const back = refused ? null : await api.getAgentPrograms().catch(() => null);
            if (mounted.current) setListing((l) => back ?? (l ? { ...l, current: previous } : l));
        } finally {
            if (mounted.current) setSaving(false);
        }
    }, []);

    const currentRef = useRef<string>('gaiapy');
    currentRef.current = listing?.current ?? 'gaiapy';
    // Switch only after a first download the user started here with Download; an update, or one followed in, never switches.
    const switchAfter = useRef(false);
    const { job, start, follow, interrupted, program: downloadName } = useAgentDownload((startedHere, id) => {
        const before = currentRef.current;
        void api.getAgentPrograms()
            .then((l) => { if (mounted.current) setListing(l); }, (err: unknown) => console.warn('[AgentChoice] could not re-read the agents after the download', err))
            .then(() => { if (mounted.current && startedHere && switchAfter.current) void save(id, before); });
    });
    const download = (id: DownloadableAgent, thenSwitch: boolean) => {
        switchAfter.current = thenSwitch;
        void start(id);
    };

    useEffect(() => {
        mounted.current = true;
        api.getAgentPrograms()
            .then((l) => {
                if (!mounted.current) return;
                setListing(l);
                const running = runningDownload(l);
                if (inSettings && running) follow(running.job, running.id);
            })
            .catch((err: unknown) => { if (mounted.current) setLoadError(messageOf(err)); });
        return () => { mounted.current = false; };
    }, [inSettings, follow]);

    const program = (id: FlagshipAgent): AgentProgram | undefined => listing?.programs.find((p) => p.id === id);
    // gaiapy is always selectable, whatever the listing says, so nobody is locked out of switching back.
    const installed = (p: AgentProgram) => p.id === 'gaiapy' || p.installed;
    const off = (p: AgentProgram | undefined) => !!p && !installed(p) && !p.can_download;
    // In Settings a program that isn't here is had through its Download button, never by selecting it.
    const needsDownload = (p: AgentProgram | undefined) => !!p && inSettings && !installed(p) && p.can_download;
    // A copy from another GAIA release still runs and can still be picked; Update replaces it with this release's.
    const outdated = (p: AgentProgram | undefined) => !!p && p.id !== 'gaiapy' && p.installed && p.update_available === true && p.can_download;
    const downloading = job?.state === 'downloading';
    // A failed download hides only its own program's button: the card below has Retry for it.
    const failed = (id: FlagshipAgent) => job?.state === 'failed' && downloadName === id;
    const selected = pending ?? listing?.current;

    const choose = (id: FlagshipAgent) => {
        const p = program(id);
        if (!listing || !p || disabled || off(p)) return;
        // Setup saves nothing here: Continue gets the agent and saves it before setup's own test runs.
        if (!inSettings) {
            onPending?.(id === listing.current ? null : { id, download: !installed(p), current: listing.current });
            return;
        }
        if (saving || downloading || needsDownload(p)) return;
        if (id !== listing.current) void save(id, listing.current);
    };

    const oldNoteFor = (id: FlagshipAgent): string | null => {
        const p = program(id);
        if (!p || !outdated(p)) return null;
        return p.version && p.release_version
            ? t('setup.agent.outdated', { name: id, found: p.version, expected: p.release_version })
            : t('setup.agent.outdatedNoVersion', { name: id });
    };
    /** Under a program that isn't on this PC: how it is had, or why it can't be. */
    const noteFor = (id: FlagshipAgent): string | null => {
        const p = program(id);
        if (!p || installed(p)) return null;
        if (p.can_download) return t(inSettings ? 'setup.agent.downloadsOnButton' : 'setup.agent.downloadsLater');
        const why = p.unavailable_code ? t(WHY[p.unavailable_code], { name: id }) : p.unavailable_reason;
        return why ? t('setup.agent.cantDownload', { reason: why }) : t('setup.agent.notInstalledMore');
    };

    // How a program that isn't here is had, under its own description; a row that is off says why under itself instead.
    const inDetail = (id: DownloadableAgent) => {
        const note = noteFor(id);
        return note && !off(program(id)) ? <p id={`${offId}-${id}`}>{note}</p> : null;
    };

    return (
        <section className={`agent-choice${inSettings ? ' settings-card' : ''}`} aria-labelledby={titleId} aria-busy={saving || downloading || (!listing && !loadError)}>
            <h3 className={`agent-choice-title ${inSettings ? 'settings-label' : 'mc-job-title'}`} id={titleId} tabIndex={headingId ? -1 : undefined}>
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
                            const updateShown = old && !downloading && !failed(o.id);
                            const row = (
                                <button
                                    key={o.id}
                                    type="button"
                                    role="radio"
                                    aria-checked={selected === o.id}
                                    aria-disabled={unavailable || getIt || disabled || undefined}
                                    aria-describedby={unavailable || getIt ? `${offId}-${o.id}` : old ? `${oldId}-${o.id}` : undefined}
                                    className={`setup-choice agent-choice-row${selected === o.id ? ' is-active' : ''}${unavailable ? ' is-disabled' : ''}${getIt ? ' is-pending' : ''}`}
                                    onClick={() => choose(o.id)}
                                >
                                    <span className="agent-choice-what">
                                        <span className="agent-choice-label">{t(o.label)}</span>
                                        <bdi dir="ltr" className="agent-choice-name">{o.id}</bdi>
                                        {p?.size_bytes != null && <bdi dir="ltr" className="agent-choice-size">{formatBytes(p.size_bytes)}</bdi>}
                                    </span>
                                    <span className="setup-choice-tag">{t(o.tag)}</span>
                                    {unavailable && <span className="setup-choice-tag agent-choice-off">{t('setup.agent.notInstalled')}</span>}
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
                                        <p id={`${offId}-${o.id}`} className="agent-choice-why" dir="auto">{noteFor(o.id)}</p>
                                    </div>
                                );
                            }
                            // Out of date: said under the row, with Update beside it; the row itself still picks the agent.
                            if (old) {
                                const idle = !downloading && !failed(o.id);
                                return (
                                    <div key={o.id} className="agent-choice-blocked">
                                        <div className={idle ? 'agent-choice-item' : undefined}>
                                            {row}
                                            {idle && (
                                                <button
                                                    type="button"
                                                    className="btn-secondary agent-choice-download"
                                                    onClick={() => download(o.id as DownloadableAgent, false)}
                                                    disabled={saving || disabled}
                                                    aria-label={t('setup.agent.updateNamed', { name: o.id })}
                                                >
                                                    <Download size={13} aria-hidden="true" /> {t('setup.agent.update')}
                                                </button>
                                            )}
                                        </div>
                                        <p id={`${oldId}-${o.id}`} className="agent-choice-why">{oldNoteFor(o.id)}</p>
                                    </div>
                                );
                            }
                            // While its download runs, or after it failed, the card below has the bar or Retry instead.
                            if (!getIt || downloading || failed(o.id)) return row;
                            // Beside the radio, not inside it: a control inside a radio can't be reached.
                            return (
                                <div key={o.id} className="agent-choice-item">
                                    {row}
                                    <button
                                        type="button"
                                        className="btn-secondary agent-choice-download"
                                        onClick={() => download(o.id as DownloadableAgent, true)}
                                        disabled={saving || disabled}
                                        aria-label={t('setup.agent.downloadNamed', { name: o.id })}
                                    >
                                        <Download size={13} aria-hidden="true" /> {t('setup.agent.download')}
                                    </button>
                                </div>
                            );
                        })}
                    </RadioGroup>
                    {job && (job.state === 'downloading' || job.state === 'failed') && (
                        <AgentDownloadRow
                            job={job}
                            name={downloadName}
                            onRetry={() => void start()}
                            failedNote={t('setup.agent.stays', { name: listing.current })}
                            interrupted={interrupted}
                        />
                    )}
                    <button type="button" className="agent-choice-more" aria-expanded={open} aria-controls={moreId} onClick={() => setOpen((v) => !v)}>
                        <ChevronDown size={13} className={`agent-choice-chevron${open ? ' is-open' : ''}`} aria-hidden="true" /> {t('setup.agent.compare')}
                    </button>
                    {/* Kept mounted while hidden: the row waiting on Download is described by its note here. */}
                    <div id={moreId} className="agent-choice-detail" hidden={!open}>
                        <p>{t('setup.agent.gaiapyMore', { name: 'gaiapy' })}</p>
                        <p>{t('setup.agent.gaiacppMore', { name: 'gaiacpp' })}</p>
                        <ul className="agent-choice-diffs">
                            {DIFFERENCES.map((key) => <li key={key}>{t(key, { name: 'gaiacpp', other: 'gaiapy' })}</li>)}
                        </ul>
                        {inDetail('gaiacpp')}
                        <p>{t('setup.agent.gaiacodeMore', { name: 'gaiacode' })}</p>
                        {inDetail('gaiacode')}
                        <p>{t(inSettings ? 'settings.agent.nextMessage' : 'setup.agent.hint')}</p>
                    </div>
                </>
            )}
            {saveError && <p className="agent-choice-error" role="alert">{t('setup.agent.saveFailed', { error: saveError })}</p>}
        </section>
    );
}
