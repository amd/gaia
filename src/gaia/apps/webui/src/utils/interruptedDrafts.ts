// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { DraftBrowser, DraftChoices } from '../stores/chatStore';
import type { UploadedAttachment } from '../types';
import { log } from './logger';
import { mayHoldToken } from './mayHoldToken';

const PREFIX = 'gaia:interrupted:v1:';

export type Interrupted = DraftBrowser & {
    text: string;
    privateChat: boolean;
    files: UploadedAttachment[];
    choices: DraftChoices;
    saved?: string;
};

/** Only ordinary drafts can outlive their window. Tabs and uploads are live resources. */
export function keepInterrupted(item: Interrupted): Interrupted {
    if (item.privateChat || item.files.length || item.elements || item.pane || !item.text || mayHoldToken(item.text)) return item;
    try {
        const key = PREFIX + crypto.randomUUID();
        localStorage.setItem(key, JSON.stringify({ text: item.text, choices: item.choices, at: Date.now() }));
        window.gaiaWindow?.draftsChanged?.();
        return { ...item, saved: key };
    } catch (err) {
        log.ui.warn('An interrupted message is only available in this window', err);
        return item;
    }
}

function validChoices(data: unknown): data is DraftChoices {
    if (!data || typeof data !== 'object') return false;
    const c = data as Partial<DraftChoices>;
    return typeof c.draftPermissionModeChosen === 'boolean' && typeof c.draftInternet === 'boolean' &&
        typeof c.researchOn === 'boolean' && Array.isArray(c.draftDocumentIds) &&
        c.draftDocumentIds.every((id) => typeof id === 'string') &&
        (c.draftFolder === null || typeof c.draftFolder === 'string') &&
        ['ask', 'auto', 'workspace', 'full_access'].includes(c.draftPermissionMode ?? '');
}

/** On restart every recovered message waits for review, even a plain one. */
export function interruptedDrafts(): Interrupted[] {
    let keys: string[];
    try {
        keys = Object.keys(localStorage).filter((key) => key.startsWith(PREFIX));
    } catch (err) {
        log.ui.warn('Could not list interrupted messages', err);
        return [];
    }
    const results: { item: Interrupted; at: number }[] = [];
    for (const saved of keys) {
        try {
            const value = localStorage.getItem(saved);
            if (!value) continue;
            const { text, choices, at } = JSON.parse(value);
            if (!text || typeof text !== 'string' || !validChoices(choices) || !Number.isFinite(at)) {
                throw new Error('Unreadable draft');
            }
            // Whitelist fields. Never spread stored objects into application state.
            const { draftFolder, draftInternet, draftPermissionMode, draftPermissionModeChosen, draftDocumentIds, researchOn } = choices;
            results.push({ at, item: {
                text, privateChat: false, files: [], saved,
                choices: { draftFolder, draftInternet, draftPermissionMode, draftPermissionModeChosen, draftDocumentIds, researchOn },
            } });
        } catch (err) {
            log.ui.warn('An interrupted message could not be read. It was left in place.', err instanceof Error ? err.name : 'invalid');
        }
    }
    return results.sort((a, b) => a.at - b.at).map(({ item }) => item);
}

let editing: Interrupted | undefined;

export function editingDraft() {
    return editing;
}

/** The existing recovery record stays the single owner until Send or Clear. */
export function editInterrupted(item: Interrupted) {
    if (item.saved) editing = item;
}

export function updateEditing(text: string, choices = editing?.choices): boolean {
    if (!editing?.saved || !choices) return true;
    if (!text) {
        const removed = forgetInterrupted(editing);
        editing = undefined;
        return removed;
    }
    editing = { ...editing, text, choices };
    // Off disk but still in the box; the next edit without a token is saved again.
    if (mayHoldToken(text)) return forgetInterrupted(editing);
    try {
        localStorage.setItem(editing.saved!, JSON.stringify({ text, choices, at: Date.now() }));
        window.gaiaWindow?.draftsChanged?.();
        return true;
    } catch (err) {
        log.ui.warn('Could not update an interrupted draft', err);
        return false;
    }
}

export function forgetInterrupted(item: Interrupted): boolean {
    if (!item.saved) return true;
    try {
        localStorage.removeItem(item.saved);
        window.gaiaWindow?.draftsChanged?.();
        return true;
    } catch (err) {
        log.ui.warn('Could not remove an interrupted message', err);
        return false;
    }
}
