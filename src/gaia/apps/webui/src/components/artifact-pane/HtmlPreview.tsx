// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A web page the chat wrote, rendered in a sandboxed frame. The page is
 * untrusted: the backend serves it with an opaque origin and no network, and
 * the frame adds the same sandbox. What the page reports back (blocked loads,
 * script errors, scroll) is only ever shown, never acted on.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { getApiBase } from '../../utils/apiBase';
import { useT } from '../../i18n/useT';

/** Distinct blocked addresses kept for the notice. */
const MAX_BLOCKED = 20;
/** Past this, a page's errors are counted as "this many or more". */
const MAX_ERRORS = 999;

export function pageUrl(chat: string, path: string, version: string, scroll: number): string {
    const query = new URLSearchParams({ path, v: version });
    if (scroll > 0) query.set('scroll', String(scroll));
    return `${getApiBase()}/sessions/${encodeURIComponent(chat)}/artifacts/page?${query.toString()}`;
}

interface PageReport {
    gaiaArtifact: 1;
    type: 'blocked' | 'error' | 'scroll' | 'ready';
    uri?: unknown;
    message?: unknown;
    y?: unknown;
}

const REPORTS = new Set(['blocked', 'error', 'scroll', 'ready']);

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

export function HtmlPreview({ chat, path, name, version }: { chat: string; path: string; name: string; version: string }) {
    const t = useT();
    const frame = useRef<HTMLIFrameElement>(null);
    // The reader's place, carried into each reload so a rewrite doesn't throw them to the top.
    const scrollY = useRef(0);
    const [blocked, setBlocked] = useState<string[]>([]);
    const [errors, setErrors] = useState<{ count: number; last: string }>({ count: 0, last: '' });

    useEffect(() => {
        setBlocked([]);
        setErrors({ count: 0, last: '' });
    }, [version]);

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
    }, []);

    // Only a new version reloads the page; a re-render must never reset what it is doing.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the scroll is read once, as the version changes
    const src = useMemo(() => pageUrl(chat, path, version, scrollY.current), [chat, path, version]);
    return (
        <div className="dp-html">
            <p className="dp-html-note">
                <ShieldCheck size={13} aria-hidden="true" />
                <span>{t('docPane.html.sandboxed')}</span>
            </p>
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
                key={version}
                ref={frame}
                className="dp-html-frame"
                src={src}
                title={t('docPane.html.frameTitle', { name })}
                sandbox="allow-scripts"
                referrerPolicy="no-referrer"
            />
        </div>
    );
}
