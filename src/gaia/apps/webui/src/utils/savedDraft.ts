// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { editingDraft, updateEditing } from './interruptedDrafts';
import { log } from './logger';
import type { DraftChoices, PendingPrompt } from '../stores/chatStore';

/** A browser send can't be replayed in the background. Its text can still survive a restart. */
export function browserOpening(pending: PendingPrompt | null): string {
    return pending?.browser ? [pending.text, ...(pending.followUps ?? [])].join('\n\n') : '';
}

/** Text typed but not sent, kept so a restart (an update, a crash) doesn't lose it. */

const PREFIX = 'gaia:draft:';
// Per renderer, only for nonempty private drafts. Leaving a chat keeps its
// text in this window. Sending, clearing or deleting it releases the entry.
const temporary = new Map<string, string>();
// Quota failures keep the latest edit in its window and show a warning.
const unsaved = new Map<string, string>();
const warnings = new Set<() => void>();
export const hasUnsavedDrafts = () => unsaved.size > 0;
export function watchUnsavedDrafts(listener: () => void) {
    warnings.add(listener);
    return () => { warnings.delete(listener); };
}

function retain(key: string, value: string) {
    const before = hasUnsavedDrafts();
    if (value) unsaved.set(key, value);
    else unsaved.delete(key);
    if (before !== hasUnsavedDrafts()) for (const listener of warnings) listener();
}
const listeners = new Set<() => void>();
let keys: Set<string> | null = null;
let sessionKeys: ReadonlySet<string> | null = null;

/** The draft key for a chat's input. */
export const chatDraftKey = (sessionId: string) => `chat:${sessionId}`;
export const NEW_CHAT_DRAFT_KEY = 'new-chat';
export const isTemporaryDraft = (key: string) => temporary.has(key);

/** The sidebar only needs keys. Never read the text of every draft to draw it. */
export function draftKeys(): ReadonlySet<string> {
    if (keys) return keys;
    keys = new Set([...temporary.keys(), ...unsaved.keys()]);
    try {
        for (const name of Object.keys(localStorage)) {
            if (name.startsWith(PREFIX)) keys.add(name.slice(PREFIX.length));
        }
    } catch (err) {
        log.ui.warn('Could not list saved drafts', err);
    }
    return keys;
}

/** A new message has no session until it is sent. Editing it must not
 * re-rank every existing chat or rebuild the sidebar history. */
export function sessionDraftKeys(): ReadonlySet<string> {
    const all = draftKeys();
    if (sessionKeys) return sessionKeys;
    sessionKeys = all.has(NEW_CHAT_DRAFT_KEY)
        ? new Set([...all].filter(key => key !== NEW_CHAT_DRAFT_KEY))
        : all;
    return sessionKeys;
}

// Keep recency separate from text. A restored draft may belong to a chat
// whose last message is months old. The home screen only reads these times.
const EDITED = 'gaia:draft-edited:';
let latest: { key: string; at: number } | undefined;
// Home and My work share the session snapshot. A new snapshot on every
// membership or edit change lets both views reuse a single storage pass.
const editTimes = new WeakMap<ReadonlySet<string>, ReadonlyMap<string, number>>();
export function draftEditTimes(drafts: ReadonlySet<string>): ReadonlyMap<string, number> {
    const cached = editTimes.get(drafts);
    if (cached) return cached;
    const times = new Map<string, number>();
    try {
        for (const key of drafts) {
            if (!key.startsWith('chat:') || temporary.has(key)) continue;
            const at = Number(localStorage.getItem(EDITED + key));
            if (Number.isFinite(at) && at > 0) times.set(key, at);
        }
        if (drafts === sessionKeys) editTimes.set(drafts, times);
    } catch (err) {
        log.ui.warn('Could not read draft edit times', err);
    }
    return times;
}

function notifyEdit(key: string) {
    if (!sessionKeys?.has(key)) return;
    sessionKeys = new Set(sessionKeys);
    for (const listener of listeners) listener();
}

/** Only on a real edit. No extra storage traffic as typing continues. */
export function markDraftEdited(key: string) {
    if (!key.startsWith('chat:') || temporary.has(key) || unsaved.has(key)) return;
    const at = Date.now();
    if (latest?.key === key && at >= latest.at && at - latest.at < 3600000) return;
    latest = { key, at };
    try {
        localStorage.setItem(EDITED + key, String(at));
    } catch (err) {
        // The words were saved first. A missing time must not block a send.
        log.ui.warn('Could not record the draft edit time', err);
        return;
    }
    notifyEdit(key);
}

function forgetEdit(key: string) {
    if (!key.startsWith('chat:')) return;
    if (latest?.key === key) latest = undefined;
    try {
        localStorage.removeItem(EDITED + key);
    } catch (err) {
        log.ui.warn('Could not clear the draft edit time', err);
    }
}

function notifyDraft(key: string, present: boolean) {
    // No sidebar updates as the user keeps typing.
    if (!keys || keys.has(key) === present) return;
    keys = new Set(keys);
    if (present) keys.add(key);
    else keys.delete(key);
    if (key !== NEW_CHAT_DRAFT_KEY) sessionKeys = null;
    for (const listener of listeners) listener();
}

function onStorage(event: StorageEvent) {
    if (event.key?.startsWith(EDITED)) {
        const key = event.key.slice(EDITED.length);
        if (latest?.key === key) latest = undefined;
        return notifyEdit(key);
    }
    if (event.key === null) latest = undefined;
    if (event.key !== null && !event.key.startsWith(PREFIX)) return;
    // Another window may be typing. Key membership changes on creation or removal only.
    if (event.key !== null && event.oldValue !== null && event.newValue !== null) return;
    keys = null;
    if (event.key !== PREFIX + NEW_CHAT_DRAFT_KEY) sessionKeys = null;
    for (const listener of listeners) listener();
}

export function watchDraftKeys(listener: () => void) {
    if (!listeners.size) window.addEventListener('storage', onStorage);
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
        if (listeners.size) return;
        window.removeEventListener('storage', onStorage);
        keys = null;
        sessionKeys = null;
    };
}

/** The composer's current text, including edits that must stay off disk. */
export function readDraft(key: string): string {
    if (key === NEW_CHAT_DRAFT_KEY && editingDraft()) return editingDraft()!.text;
    return temporary.get(key) ?? unsaved.get(key) ?? readSavedDraft(key);
}

/** Reserve the follow-up for its pending chat before another composer uses this key. */
export function takeNewChatDraft() {
    const draft = { text: readDraft(NEW_CHAT_DRAFT_KEY), memoryOnly: temporary.has(NEW_CHAT_DRAFT_KEY) };
    clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    return draft;
}

/** Carry the text entered during chat creation with its original storage policy. */
export function moveNewChatDraft(sessionId: string, privateChat: boolean, refused = '', departed?: ReturnType<typeof takeNewChatDraft>): void {
    const followUp = departed?.text ?? readDraft(NEW_CHAT_DRAFT_KEY);
    const memoryOnly = departed?.memoryOnly ?? temporary.has(NEW_CHAT_DRAFT_KEY);
    const text = [refused, followUp].filter(Boolean).join('\n\n');
    if (text) keepDraft(chatDraftKey(sessionId), text, privateChat || memoryOnly);
    if (!departed) clearSavedDraft(NEW_CHAT_DRAFT_KEY);
}

export function readSavedDraft(key: string): string {
    try {
        return localStorage.getItem(PREFIX + key) ?? '';
    } catch (err) {
        log.ui.warn(`Couldn't read the saved draft for ${key}`, err);
        return '';
    }
}

/** A settings-only change can hit quota too. Keep the same warning as an edit. */
export function updateDraftChoices(choices: DraftChoices) {
    const draft = editingDraft();
    if (draft) retain(NEW_CHAT_DRAFT_KEY, updateEditing(draft.text, choices) ? '' : draft.text);
}

/** Queue operations need a disk write guarantee. Editors can also retain edits in this window. */
export function keepDraft(key: string, value: string, privateChat = false) {
    if (!writeSavedDraft(key, value, privateChat) && value && !privateChat) {
        retain(key, value);
        notifyDraft(key, true);
    }
}

export function writeSavedDraft(key: string, value: string, privateChat = false): boolean {
    if (key === NEW_CHAT_DRAFT_KEY && editingDraft()) {
        if (!privateChat && value) {
            if (!updateEditing(value)) return false;
            // A retry can leave a follow-up under the ordinary key. Once
            // both parts are saved together, only the recovery copy owns it.
            try {
                localStorage.removeItem(PREFIX + key);
            } catch (err) {
                log.ui.warn('Could not remove the earlier draft after recovery', err);
                return false;
            }
            retain(key, '');
            notifyDraft(key, true);
            return true;
        }
        updateEditing('');
    }
    // Switching Private off must not write earlier private edits to disk.
    // The next draft may autosave once this one is sent or cleared.
    if (value && temporary.has(key)) {
        temporary.set(key, value);
        return true;
    }
    if (privateChat && value) temporary.set(key, value);
    if (privateChat || !value) {
        retain(key, '');
        forgetEdit(key);
        // Going private removes a time even when the draft stays in this window.
        if (value) notifyEdit(key);
    }
    if (!value) temporary.delete(key);
    try {
        if (value && !privateChat) localStorage.setItem(PREFIX + key, value);
        else localStorage.removeItem(PREFIX + key);
        window.gaiaWindow?.draftsChanged?.();
    } catch (err) {
        log.ui.warn(`Couldn't save the draft for ${key}`, err);
        if (privateChat && value) notifyDraft(key, true);
        return false;
    }
    retain(key, '');
    notifyDraft(key, !!value);
    return true;
}

export function clearSavedDraft(key: string): void {
    writeSavedDraft(key, '');
}
