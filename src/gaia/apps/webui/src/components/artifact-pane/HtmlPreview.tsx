// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A web page the chat wrote, rendered in a sandboxed frame. The page is
 * untrusted: it gets an opaque origin, never GAIA's token, and the web only
 * while the chat's Internet switch is on. It can keep data in GAIA's database
 * through one narrow channel: storage requests for its own keys, which this
 * component carries out against the page's own path and answers. Everything
 * else a page reports (blocked loads, script errors, scroll) is only shown.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ShieldCheck, WifiOff } from 'lucide-react';
import { getApiBase } from '../../utils/apiBase';
import { useT } from '../../i18n/useT';
import { clearPageData, readPageData, savePageData } from '../../services/artifactApi';
import { ApiError } from '../../services/api';
import { log } from '../../utils/logger';
import { useSessionEnvironment } from '../../hooks/useSessionEnvironment';

/** Distinct blocked addresses kept for the notice. */
const MAX_BLOCKED = 20;
/** Past this, a page's errors are counted as "this many or more". */
const MAX_ERRORS = 999;

/** What the frame allows; the backend's policy says the same. */
export const PAGE_SANDBOX = 'allow-scripts allow-forms allow-modals allow-popups allow-downloads';
/** Offline, a new window would be a way out no content policy covers. */
export const PAGE_SANDBOX_OFFLINE = 'allow-scripts allow-forms allow-modals allow-downloads';
/** The longest key and value a page may send in one request, checked before the backend sees it. */
const MAX_KEY = 512;
const MAX_VALUE = 5_000_000;

export function pageUrl(chat: string, path: string, version: string, scroll: number, reload = 0, online = true): string {
    const query = new URLSearchParams({ path, v: version });
    if (reload > 0) query.set('r', String(reload));
    if (!online) query.set('offline', '1');
    if (scroll > 0) query.set('scroll', String(scroll));
    return `${getApiBase()}/sessions/${encodeURIComponent(chat)}/artifacts/page?${query.toString()}`;
}

interface PageReport {
    gaiaArtifact: 1;
    type: 'blocked' | 'error' | 'scroll' | 'ready' | 'storage';
    uri?: unknown;
    message?: unknown;
    y?: unknown;
    op?: unknown;
    key?: unknown;
    value?: unknown;
    id?: unknown;
}

const REPORTS = new Set(['blocked', 'error', 'scroll', 'ready', 'storage']);

interface StorageRequest {
    op: 'set' | 'delete';
    key: string;
    value: string | null;
    id: number;
}

/** A storage request with the shape the page's bridge sends, or null. */
function storageRequest(report: PageReport): StorageRequest | null {
    const { op, key, value, id } = report;
    if (op !== 'set' && op !== 'delete') return null;
    if (typeof key !== 'string' || !key || key.length > MAX_KEY) return null;
    if (typeof id !== 'number' || !Number.isSafeInteger(id)) return null;
    if (op === 'set' && (typeof value !== 'string' || value.length > MAX_VALUE)) return null;
    return { op, key, value: op === 'set' ? (value as string) : null, id };
}

const isReport = (data: unknown): data is PageReport =>
    !!data && typeof data === 'object' && (data as PageReport).gaiaArtifact === 1 && REPORTS.has((data as PageReport).type);

/** Where a blocked load was headed, without the page's own long query strings. */
function blockedTarget(uri: unknown): string {
    const text = String(uri ?? '').slice(0, 200);
    if (!text || text === 'inline' || text === 'eval') return text || 'inline';
    try {
        const url = new URL(text);
        return url.host || url.protocol;
    } catch {
        return text;
    }
}

interface HtmlPreviewProps {
    chat: string;
    path: string;
    name: string;
    version: string;
    /** The chat's Internet switch when the page was read; the live switch wins once it is known. */
    online?: boolean;
}

export function HtmlPreview({ chat, path, name, version, online: onlineAtRead = true }: HtmlPreviewProps) {
    const t = useT();
    // Flipping the switch reloads the page under the new policy, so an open page can't keep the web.
    const { env } = useSessionEnvironment(chat);
    const online = env ? env.internet : onlineAtRead;
    const frame = useRef<HTMLIFrameElement>(null);
    // Saves run one at a time, in the order the page made them.
    const queue = useRef<Promise<void>>(Promise.resolve());
    const [hasData, setHasData] = useState(false);
    const [confirming, setConfirming] = useState(false);
    const [clearError, setClearError] = useState('');
    const [reload, setReload] = useState(0);
    // The reader's place, carried into each reload so a rewrite doesn't throw them to the top.
    const scrollY = useRef(0);
    const [blocked, setBlocked] = useState<string[]>([]);
    const [errors, setErrors] = useState<{ count: number; last: string }>({ count: 0, last: '' });

    useEffect(() => {
        setBlocked([]);
        setErrors({ count: 0, last: '' });
    }, [version]);

    useEffect(() => {
        let live = true;
        readPageData(chat, path)
            .then((saved) => { if (live) setHasData(Object.keys(saved.data).length > 0); })
            .catch((err) => log.api.warn(`Couldn't read what ${path} saved`, err));
        return () => { live = false; };
    }, [chat, path, version, reload]);

    const store = useCallback((request: StorageRequest, to: Window) => {
        const reply = (ok: boolean, error = '') => {
            // The page has an opaque origin, which no target origin but '*' can name; `to` is that frame.
            to.postMessage({ gaiaArtifactReply: 1, id: request.id, ok, error }, '*');
        };
        queue.current = queue.current.then(() =>
            savePageData(chat, path, request.key, request.value).then(
                () => {
                    if (request.op === 'set') setHasData(true);
                    reply(true);
                },
                (err: unknown) => {
                    log.api.warn(`A page's save failed for ${path}`, err);
                    reply(false, err instanceof ApiError ? err.detail || err.message : String(err));
                },
            ),
        );
    }, [chat, path]);

    useEffect(() => {
        // A page reporting in a loop must not flood the app: what it says is gathered and shown once a frame.
        const pending = { blocked: [] as string[], errors: 0, last: '' };
        let scheduled = 0;
        const flush = () => {
            scheduled = 0;
            const { blocked: fresh, errors: count, last } = pending;
            pending.blocked = [];
            pending.errors = 0;
            if (fresh.length) setBlocked((cur) => [...cur, ...fresh.filter((t) => !cur.includes(t))].slice(0, MAX_BLOCKED));
            if (count) setErrors((cur) => ({ count: Math.min(cur.count + count, MAX_ERRORS), last }));
        };
        const onMessage = (e: MessageEvent) => {
            // Only the sandboxed frame on screen (an opaque origin reports as "null"), and only
            // the report's own fields; nothing a page says is ever acted on, only shown.
            if (!frame.current || e.source !== frame.current.contentWindow || e.origin !== 'null' || !isReport(e.data)) return;
            const report = e.data;
            if (report.type === 'storage') {
                const request = storageRequest(report);
                if (request) store(request, e.source as Window);
                return;
            }
            if (report.type === 'scroll' && typeof report.y === 'number' && Number.isFinite(report.y)) {
                scrollY.current = Math.min(Math.max(0, Math.round(report.y)), 10_000_000);
                return;
            }
            if (report.type === 'blocked') {
                const target = blockedTarget(report.uri);
                if (!pending.blocked.includes(target) && pending.blocked.length < MAX_BLOCKED) pending.blocked.push(target);
            } else if (report.type === 'error') {
                pending.errors += 1;
                pending.last = String(report.message ?? '').slice(0, 300);
            } else {
                return;
            }
            if (!scheduled) scheduled = requestAnimationFrame(flush);
        };
        window.addEventListener('message', onMessage);
        return () => {
            window.removeEventListener('message', onMessage);
            if (scheduled) cancelAnimationFrame(scheduled);
        };
    }, [store]);

    const clear = async () => {
        setConfirming(false);
        setClearError('');
        try {
            await clearPageData(chat, path);
            setHasData(false);
            setReload((n) => n + 1);
        } catch (err) {
            setClearError(err instanceof ApiError ? err.detail || err.message : String(err));
        }
    };

    // Only a new version reloads the page; a re-render must never reset what it is doing.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the scroll is read once, as the version changes
    const src = useMemo(() => pageUrl(chat, path, version, scrollY.current, reload, online), [chat, path, version, reload, online]);
    return (
        <div className="dp-html">
            <div className="dp-html-note">
                {online ? <ShieldCheck size={13} aria-hidden="true" /> : <WifiOff size={13} aria-hidden="true" />}
                <span className="dp-html-note-text">{t(online ? 'docPane.html.sandboxed' : 'docPane.html.offline')}</span>
                {hasData && !confirming && (
                    <button type="button" className="dp-html-clear" onClick={() => setConfirming(true)}>
                        {t('docPane.html.clearData')}
                    </button>
                )}
            </div>
            {confirming && (
                <div className="dp-notice is-warn dp-html-confirm" role="group" aria-label={t('docPane.html.clearDataConfirm')}>
                    <span>{t('docPane.html.clearDataConfirm')}</span>
                    <button type="button" className="dp-html-clear is-danger" onClick={clear}>{t('docPane.html.clearDataYes')}</button>
                    <button type="button" className="dp-html-clear" onClick={() => setConfirming(false)} autoFocus>{t('docPane.html.clearDataNo')}</button>
                </div>
            )}
            {clearError && <p className="dp-notice is-warn" role="alert">{t('docPane.html.clearDataFailed', { error: clearError })}</p>}
            {blocked.length > 0 && (
                <details className="dp-notice dp-html-blocked" role="status">
                    <summary>{t.plural('docPane.html.blocked', blocked.length)}</summary>
                    <ul>{blocked.map((target) => <li key={target}><bdi dir="ltr">{target}</bdi></li>)}</ul>
                </details>
            )}
            {errors.count > 0 && (
                <p className="dp-notice is-warn" role="status">
                    {t.plural('docPane.html.errors', errors.count, { n: errors.count >= MAX_ERRORS ? `${MAX_ERRORS}+` : errors.count })} <bdi dir="ltr" className="dp-html-error">{errors.last}</bdi>
                </p>
            )}
            <iframe
                key={`${version}:${reload}:${online ? 'on' : 'off'}`}
                ref={frame}
                className="dp-html-frame"
                src={src}
                title={t('docPane.html.frameTitle', { name })}
                sandbox={online ? PAGE_SANDBOX : PAGE_SANDBOX_OFFLINE}
                allow="clipboard-write; fullscreen"
                referrerPolicy="no-referrer"
            />
        </div>
    );
}
