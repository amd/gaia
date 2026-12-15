// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Stored user-role messages another session wrote, not the user. The formats
 * are built by `brief_message`, `followup_message` and `report_block` in
 * src/gaia/agents/tools/session_tools.py; the closing paragraph there speaks to
 * the model, so it is dropped here.
 */

export const SESSION_BRIEF_MARKER = '[session-brief]';
export const SESSION_REPORT_MARKER = '[session-report]';

export type SessionNoteKind = 'brief' | 'report';

export type ReportState = 'working' | 'waiting' | 'done' | 'failed' | 'stopped';

export interface SessionReport {
    /** The started chat's title when it reported. */
    title: string;
    state: ReportState;
    /** What it reported; null when it ended without an answer. */
    body: string | null;
}

export type SessionNote =
    | { kind: 'brief'; text: string }
    /** `reports` is null when the text is not in the report format; show `text` as written. */
    | { kind: 'report'; text: string; reports: SessionReport[] | null };

const NO_ANSWER = '(it ended without an answer)';
// "session" is what notes stored before the Agent UI wrote "chat" say.
const BRIEF_TRAILER = /^\(This (?:brief|message) came from (?:the GAIA (?:chat|session) ".*"|a GAIA (?:chat|session)), not from the user\.[\s\S]*\)$/;
const REPORT_TRAILER = /^\(These reports were written by (?:chats|sessions) you started, not by the user\.[\s\S]*\)$/;
const REPORT_HEADER = /^Report from (?:chat|session) "(.*)" \((working|waiting|done|failed|stopped)\):\r?$/;
const FENCE = /^\s*(```|~~~)/;

/** `text` without its last paragraph when that paragraph matches `trailer`. */
function dropTrailer(text: string, trailer: RegExp): string {
    const trimmed = text.trimEnd();
    const at = trimmed.lastIndexOf('\n\n');
    const last = at === -1 ? trimmed : trimmed.slice(at + 2);
    if (!trailer.test(last.trim())) return text;
    return at === -1 ? '' : trimmed.slice(0, at);
}

/**
 * The reports in `text`, or null when it does not start with a report header.
 * A header counts only after a blank line and outside a code fence, so a body
 * that quotes one keeps it.
 */
function splitReports(text: string): SessionReport[] | null {
    const lines = text.replace(/^\n+/, '').split('\n');
    const reports: { title: string; state: ReportState; lines: string[] }[] = [];
    let fenced = false;
    lines.forEach((line, i) => {
        const header = !fenced && (i === 0 || lines[i - 1].trim() === '') ? REPORT_HEADER.exec(line) : null;
        if (header) {
            reports.push({ title: header[1], state: header[2] as ReportState, lines: [] });
            return;
        }
        if (FENCE.test(line)) fenced = !fenced;
        reports[reports.length - 1]?.lines.push(line);
    });
    if (reports.length === 0 || !REPORT_HEADER.test(lines[0])) return null;
    return reports.map(({ title, state, lines: body }) => {
        const joined = body.join('\n').trim();
        return { title, state, body: joined === NO_ANSWER ? null : joined };
    });
}

/** The note in `content`, or null when it is something the user typed. */
export function parseSessionNote(content: string): SessionNote | null {
    const end = content.indexOf('\n');
    const first = (end === -1 ? content : content.slice(0, end)).replace(/\r$/, '');
    const rest = end === -1 ? '' : content.slice(end + 1);
    if (first === SESSION_BRIEF_MARKER) return { kind: 'brief', text: dropTrailer(rest, BRIEF_TRAILER) };
    if (first !== SESSION_REPORT_MARKER) return null;
    const stripped = dropTrailer(rest, REPORT_TRAILER);
    const reports = stripped === rest ? null : splitReports(stripped);
    return { kind: 'report', text: reports ? stripped.replace(/^\n+/, '') : rest, reports };
}

export function isSessionNote(content: string): boolean {
    return parseSessionNote(content) !== null;
}
