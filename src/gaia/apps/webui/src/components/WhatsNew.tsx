// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { isModalOpen, useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import { useT } from '../i18n/useT';
import { ApiError } from '../services/api';
import { getWhatsNew, markWhatsNewShown, type WhatsNewHighlights, type WhatsNewStatus } from '../services/whatsNewApi';
import { useChatStore } from '../stores/chatStore';
import { log } from '../utils/logger';
import './WhatsNew.css';

/** Let the app settle after it opens before asking. */
export const FIRST_CHECK_MS = 5_000;
/** Busy right now: look again shortly. */
export const BUSY_RETRY_MS = 15_000;
/** Someone who typed this recently is in the middle of something. */
export const TYPING_QUIET_MS = 10_000;

let pending = false;

/**
 * True from the moment a due list is found until it is closed. Any other
 * once-only ask waits for it, so What's new always goes first.
 */
export function isWhatsNewPending(): boolean {
    return pending;
}

/** What a due status shows: each release since the last version run, newest first. */
type Note = Pick<WhatsNewStatus, 'version' | 'earlier' | 'releases_url'> & { releases: WhatsNewHighlights[] };

/**
 * The few things new and fixed in the release the user just updated to (and
 * any releases the update skipped), once, at a quiet moment after the first
 * start on it. Recorded before it is shown, so a failure can only skip it,
 * never show it twice.
 */
export function WhatsNew({ ready }: { ready: boolean }) {
    const t = useT();
    const [list, setList] = useState<Note | null>(null);
    const panel = useRef<HTMLDivElement>(null);
    const showing = useRef(false);

    // A setup re-check flips `ready` off and on; the server says not due once shown.
    useEffect(() => {
        if (!ready) return;
        let stopped = false;
        let timer: ReturnType<typeof setTimeout> | undefined;
        let lastKey = 0;
        const onKey = () => { lastKey = Date.now(); };
        window.addEventListener('keydown', onKey, true);

        const schedule = (ms: number, step: () => Promise<void>) => { timer = setTimeout(() => void step(), ms); };
        const quiet = () => {
            const chat = useChatStore.getState();
            return document.visibilityState === 'visible'
                && chat.runningSessionIds.length === 0
                && chat.settingsSection === null
                && !isModalOpen()
                && Date.now() - lastKey > TYPING_QUIET_MS;
        };

        const show = async (note: Note): Promise<void> => {
            if (stopped) return;
            if (!quiet()) return schedule(BUSY_RETRY_MS, () => show(note));
            try {
                await markWhatsNewShown();
            } catch (err) {
                pending = false;
                // Another window showed it first; this one stays quiet.
                if (err instanceof ApiError && err.httpStatus === 409) return;
                log.ui.warn("Could not record the What's new list as shown; not showing it this session", err);
                return;
            }
            if (stopped) {
                pending = false;
                return;
            }
            showing.current = true;
            setList(note);
        };

        const check = async (): Promise<void> => {
            if (stopped) return;
            try {
                const status = await getWhatsNew();
                if (stopped || !status.due || !status.releases?.length) return;
                pending = true;
                await show({ ...status, releases: status.releases });
            } catch (err) {
                log.ui.warn("Could not check for a What's new list; not showing it this session", err);
            }
        };

        schedule(FIRST_CHECK_MS, check);
        return () => {
            stopped = true;
            if (!showing.current) pending = false;
            clearTimeout(timer);
            window.removeEventListener('keydown', onKey, true);
        };
    }, [ready]);

    useEffect(() => () => { pending = false; }, []);

    const close = useCallback(() => {
        showing.current = false;
        pending = false;
        setList(null);
    }, []);
    useEscapeToClose(!!list, close);
    useFocusTrap(panel, !!list);

    if (!list) return null;
    const notEnglish = t.locale !== 'en';
    const grouped = list.releases.length > 1;
    const more = list.earlier > 0 || list.releases.some((r) => r.more > 0);
    const section = (Heading: 'h3' | 'h4', heading: string, items: string[]) => items.length > 0 && (
        <section className="whats-new-section">
            <Heading className="whats-new-heading">{heading}</Heading>
            <ul className="whats-new-list">
                {items.map((item) => <li key={item}><bdi lang="en">{item}</bdi></li>)}
            </ul>
        </section>
    );
    return createPortal(
        <div className="whats-new-overlay">
            <div ref={panel} className="whats-new" role="dialog" aria-modal="true" aria-labelledby="whats-new-title" aria-describedby="whats-new-version">
                <h2 id="whats-new-title" className="whats-new-title">{t('whatsNew.title')}</h2>
                <p id="whats-new-version" className="whats-new-version"><bdi dir="ltr">GAIA {list.version}</bdi></p>
                {list.releases.map((release) => grouped ? (
                    <div key={release.version} className="whats-new-release">
                        <h3 className="whats-new-release-title"><bdi dir="ltr">GAIA {release.version}</bdi></h3>
                        {section('h4', t('whatsNew.new'), release.new)}
                        {section('h4', t('whatsNew.fixed'), release.fixed)}
                    </div>
                ) : (
                    <div key={release.version} className="whats-new-release">
                        {section('h3', t('whatsNew.new'), release.new)}
                        {section('h3', t('whatsNew.fixed'), release.fixed)}
                    </div>
                ))}
                {list.earlier > 0 && (
                    <p className="whats-new-note">
                        <a className="whats-new-link" href={list.releases_url} target="_blank" rel="noopener noreferrer">
                            <bdi>{t.plural('whatsNew.earlier', list.earlier)}</bdi>
                        </a>
                    </p>
                )}
                {notEnglish && <p className="whats-new-note">{t('whatsNew.inEnglish')}</p>}
                <div className="whats-new-actions">
                    <a className="btn-secondary whats-new-link" href={list.releases[0].url} target="_blank" rel="noopener noreferrer">
                        {more ? t('whatsNew.moreNotes') : t('whatsNew.notes')}
                    </a>
                    <button type="button" className="btn-primary" onClick={close}>{t('whatsNew.close')}</button>
                </div>
            </div>
        </div>,
        document.body,
    );
}
