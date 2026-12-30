// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The one fetch wrapper every Agent UI client module sends requests through. */

import { getApiBase } from '../utils/apiBase';
import { localizeDiskFull } from '../utils/diskFull.core';
import { translator } from '../i18n/translator';
import { log } from '../utils/logger';
import { noteBackendAnswer } from '../stores/uiAuthStore';

import { markExplained, reportUnexpected } from '../utils/unexpectedErrors';
import { ApiError, getFriendlyError, isBareInternalError, parseErrorBody, parseErrorDetail, parseErrorFields, parseErrorStatus } from './apiErrors';

export { ApiError, getFriendlyError, isBareInternalError, parseErrorBody, parseErrorDetail, parseErrorFields, parseErrorStatus } from './apiErrors';

/**
 * CSRF marker required by the backend on every mutating request.
 *
 * A cross-origin page cannot set a custom header without a CORS
 * preflight, and the backend approves preflights only from its own
 * origins — so this is what stops a page the user visits from driving
 * the Agent UI. Sent on reads too: a few read routes require it, and one
 * unconditional rule is one fewer thing to forget.
 */
export const UI_HEADER = { 'x-gaia-ui': '1', 'x-gaia-client': 'agent-ui' };

const SECRET_FIELD = /key|token|secret|password/i;

/** A copy of a request body safe to log: credential-looking fields are masked. */
export function redactSecrets(body: unknown): unknown {
    if (!body || typeof body !== 'object' || Array.isArray(body)) return body;
    return Object.fromEntries(
        Object.entries(body as Record<string, unknown>).map(([k, v]) =>
            [k, SECRET_FIELD.test(k) && typeof v === 'string' && v ? '***' : v]),
    );
}

/** The backend's reason in a failed answer, with a full disk worded in the app's language. */
export function shownErrorDetail(errorText: string): string {
    // The page's language, not getT(): the chat store behind it imports this module.
    return localizeDiskFull(translator(document.documentElement.lang), parseErrorDetail(errorText));
}

/** *path* without its query or the ids, names and folders in it. */
function routeOf(path: string): string {
    return path.split('?')[0].split('/').map((part) => (/^[a-z][a-z_-]*$/.test(part) || !part ? part : ':id')).join('/');
}

/** Fetch wrapper with logging, timing, and error handling. */
export async function apiFetch<T>(
    method: string,
    path: string,
    body?: unknown,
    extraHeaders?: Record<string, string>,
    signal?: AbortSignal,
    keepalive?: boolean,
): Promise<T> {
    const url = `${getApiBase()}${path}`;
    const t = log.api.time();

    // A workspace contains personal notes and file paths, including in validation errors.
    const personal = path.startsWith('/my-work');
    log.api.info(`${method} ${url}`, body !== undefined && !personal ? { body: redactSecrets(body) } : '');

    const baseHeaders: Record<string, string> = body !== undefined
        ? { 'Content-Type': 'application/json' }
        : {};
    const init: RequestInit = {
        method,
        // UI_HEADER first so no caller can drop it; extraHeaders next so
        // Content-Type cannot be accidentally overridden for body requests.
        headers: { ...UI_HEADER, ...extraHeaders, ...baseHeaders },
        body: body !== undefined ? JSON.stringify(body) : undefined,
        signal,
        // A delete flushed while the page unloads must outlive the page.
        keepalive: keepalive || undefined,
    };

    let res: Response;
    try {
        res = await fetch(url, init);
    } catch (err) {
        log.api.error(`${method} ${url} - network error`, err);
        markExplained(err);
        throw err;
    }

    if (!res.ok) {
        const errorText = await res.text().catch(() => '');
        log.api.error(`${method} ${url} - HTTP ${res.status}`, personal ? '' : { errorText });
        noteBackendAnswer(res.status, errorText);
        const detail = shownErrorDetail(errorText);
        // The backend's answer for an exception no route handled.
        if (res.status === 500 && isBareInternalError(detail) && !path.startsWith('/feedback')) {
            reportUnexpected(`${method} ${routeOf(path)}: HTTP 500 ${detail}`);
        }
        throw new ApiError(getFriendlyError(res.status, detail), res.status, detail, parseErrorStatus(errorText), parseErrorFields(errorText), parseErrorBody(errorText));
    }
    noteBackendAnswer(res.status);

    // Some endpoints (DELETE, fire-and-forget POSTs) intentionally return no
    // body, so there is no JSON to parse. A non-JSON response *with* content,
    // however, means the request never reached the intended handler — e.g. an
    // HTML error page or the SPA index.html served with a 200 because the route
    // wasn't mounted. Surface that loudly instead of silently casting to
    // `undefined`, which turns every such backend regression into an opaque
    // "Cannot destructure ..." at the callsite (#983).
    const contentType = res.headers.get('content-type') || '';
    // A 204 has no body, whatever its content-type says.
    if (res.status === 204 || !contentType.includes('application/json')) {
        const text = await res.text().catch(() => '');
        if (res.status === 204 || text.trim() === '') {
            log.api.timed(`${method} ${url} -> ${res.status} (no body)`, t);
            return undefined as T;
        }
        log.api.error(`${method} ${url} -> ${res.status} (non-JSON body)`, {
            contentType,
            preview: personal ? '' : text.slice(0, 200),
        });
        throw new Error(
            `${method} ${path}: expected JSON, got ${contentType || 'no Content-Type'} ` +
            `(HTTP ${res.status}${personal ? '' : ': ' + text.slice(0, 120)})`,
        );
    }

    const data = await res.json();
    log.api.timed(`${method} ${url} -> ${res.status}`, t, personal ? undefined : data);
    return data;
}
