// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The one fetch wrapper every Agent UI client module sends requests through. */

import { getApiBase } from '../utils/apiBase';
import { log } from '../utils/logger';
import { noteBackendAnswer } from '../stores/uiAuthStore';

// -- Helpers -------------------------------------------------------------------

/**
 * Pull a human-readable message out of an error response body.
 *
 * FastAPI's `detail` is a plain string for `HTTPException`, but a *list of
 * error objects* for request-validation failures (422) — interpolating one of
 * those into a message renders "[object Object]" in the UI.
 */
export function parseErrorDetail(errorText: string): string {
    try {
        const parsed = JSON.parse(errorText).detail;
        if (Array.isArray(parsed)) {
            return parsed.map((e) => e?.msg ?? JSON.stringify(e)).join('; ') || errorText;
        }
        if (parsed && typeof parsed === 'object' && typeof parsed.message === 'string') return parsed.message;
        if (parsed && typeof parsed !== 'string') return JSON.stringify(parsed);
        return parsed || errorText;
    } catch {
        // Body isn't JSON (proxy HTML, empty response) — the raw text is the useful thing.
        return errorText;
    }
}

/** `detail.status` from a structured error body, e.g. `needs_key`; null otherwise. */
export function parseErrorStatus(errorText: string): string | null {
    try {
        const status = JSON.parse(errorText).detail?.status;
        return typeof status === 'string' ? status : null;
    } catch {
        return null;
    }
}

/** Request fields a 422 names, from the last part of each error's `loc` (e.g. `retention_days`). */
export function parseErrorFields(errorText: string): string[] {
    try {
        const parsed = JSON.parse(errorText).detail;
        if (!Array.isArray(parsed)) return [];
        return parsed
            .map((e) => (Array.isArray(e?.loc) ? e.loc[e.loc.length - 1] : undefined))
            .filter((f): f is string => typeof f === 'string');
    } catch {
        return [];
    }
}

/** `detail` when the backend sent an object (e.g. a 409 asking to confirm), else null. */
export function parseErrorBody(errorText: string): Record<string, unknown> | null {
    try {
        const parsed = JSON.parse(errorText).detail;
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null;
    } catch {
        return null;
    }
}

/** A non-2xx answer: the message to show, the backend's own words, and its machine-readable reason. */
export class ApiError extends Error {
    readonly httpStatus: number;
    readonly detail: string;
    readonly reason: string | null;
    readonly fields: string[];
    /** The structured `detail` object, when the backend sent one. */
    readonly body: Record<string, unknown> | null;

    constructor(message: string, httpStatus: number, detail: string, reason: string | null, fields: string[] = [], body: Record<string, unknown> | null = null) {
        super(message);
        this.name = 'ApiError';
        this.httpStatus = httpStatus;
        this.detail = detail;
        this.reason = reason;
        this.fields = fields;
        this.body = body;
    }
}

/** Starlette's bare body or the UI server's catch-all ("Internal server error") — no cause. */
export function isBareInternalError(detail: string): boolean {
    return detail.trim().toLowerCase() === 'internal server error';
}

/**
 * False when a 500 carries no real cause: a bare "Internal Server Error",
 * a proxy HTML page, or a raw JSON body with an empty or missing `detail`.
 */
function hasUsefulServerDetail(detail: string): boolean {
    const text = detail.trim();
    return text !== '' && !isBareInternalError(text) && !/^[<{[]/.test(text);
}

export function getFriendlyError(status: number, detail: string): string {
    switch (status) {
        case 403: return detail || 'Access denied.';
        // The backend's detail first: a canned "moved or deleted" hid a malformed path (#728).
        case 404: return detail || 'The requested item was not found.';
        case 413: return detail || 'File too large to process.';
        case 500: return hasUsefulServerDetail(detail) ? detail : 'Server error. Please try again.';
        // GAIA's own 502 says what the model server did; a proxy's carries no sentence.
        case 502: return hasUsefulServerDetail(detail) && !/^(502\s+)?bad gateway\.?$/i.test(detail.trim())
            ? detail : 'Service unavailable. Is the backend running?';
        case 503: return detail || 'Service unavailable.';
        default: return detail || `Request failed (HTTP ${status})`;
    }
}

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

/** Fetch wrapper with logging, timing, and error handling. */
export async function apiFetch<T>(
    method: string,
    path: string,
    body?: unknown,
    extraHeaders?: Record<string, string>,
    signal?: AbortSignal,
): Promise<T> {
    const url = `${getApiBase()}${path}`;
    const t = log.api.time();

    log.api.info(`${method} ${url}`, body !== undefined ? { body: redactSecrets(body) } : '');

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
    };

    let res: Response;
    try {
        res = await fetch(url, init);
    } catch (err) {
        log.api.error(`${method} ${url} - network error`, err);
        throw err;
    }

    if (!res.ok) {
        const errorText = await res.text().catch(() => '');
        log.api.error(`${method} ${url} - HTTP ${res.status}`, { errorText });
        noteBackendAnswer(res.status, errorText);
        const detail = parseErrorDetail(errorText);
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
            preview: text.slice(0, 200),
        });
        throw new Error(
            `${method} ${path}: expected JSON, got ${contentType || 'no Content-Type'} ` +
            `(HTTP ${res.status}: ${text.slice(0, 120)})`,
        );
    }

    const data = await res.json();
    log.api.timed(`${method} ${url} -> ${res.status}`, t, data);
    return data;
}
