// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Stored user-role messages another session wrote, not the user. */

export const SESSION_BRIEF_MARKER = '[session-brief]';
export const SESSION_REPORT_MARKER = '[session-report]';

export type SessionNoteKind = 'brief' | 'report';

export interface SessionNote {
    kind: SessionNoteKind;
    /** The message after its marker line. */
    text: string;
}

const MARKERS: ReadonlyArray<[string, SessionNoteKind]> = [
    [SESSION_BRIEF_MARKER, 'brief'],
    [SESSION_REPORT_MARKER, 'report'],
];

/** The note in `content`, or null when it is something the user typed. */
export function parseSessionNote(content: string): SessionNote | null {
    const end = content.indexOf('\n');
    const first = (end === -1 ? content : content.slice(0, end)).replace(/\r$/, '');
    for (const [marker, kind] of MARKERS) {
        if (first === marker) return { kind, text: end === -1 ? '' : content.slice(end + 1) };
    }
    return null;
}

export function isSessionNote(content: string): boolean {
    return parseSessionNote(content) !== null;
}
