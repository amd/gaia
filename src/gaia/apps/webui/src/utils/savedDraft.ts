// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { editingDraft, updateEditing } from './interruptedDrafts';
import { log } from './logger';
import { mayHoldToken } from './mayHoldToken';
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
// Drafts that may hold a token: kept in this window, never on disk.
const withToken = new Map<string, string>();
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

/** The draft key for a chat's input. */
export const chatDraftKey = (sessionId: string) => `chat:${sessionId}`;
export const NEW_CHAT_DRAFT_KEY = 'new-chat';
export const isTemporaryDraft = (key: string) => temporary.has(key);

/** The sidebar only needs keys. Never read the text of every draft to draw it. */
export function draftKeys(): ReadonlySet<string> {
    if (keys) return keys;
    keys = new Set([...temporary.keys(), ...unsaved.keys(), ...withToken.keys()]);
    try {
        for (const name of Object.keys(localStorage)) {
            if (name.startsWith(PREFIX)) keys.add(name.slice(PREFIX.length));
        }
    } catch (err) {
        log.ui.warn('Could not list saved drafts', err);
    }
    return keys;
}

function notifyDraft(key: string, present: boolean) {
    // No sidebar updates as the user keeps typing.
    if (!keys || keys.has(key) === present) return;
    keys = new Set(keys);
    if (present) keys.add(key);
    else keys.delete(key);
    for (const listener of listeners) listener();
}

function onStorage(event: StorageEvent) {
    if (event.key !== null && !event.key.startsWith(PREFIX)) return;
    keys = null;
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
    const kept = withToken.get(key);
    if (kept !== undefined) return kept;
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
            withToken.delete(key);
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
    const secret = !privateChat && mayHoldToken(value);
    if (privateChat && value) temporary.set(key, value);
    if (secret) withToken.set(key, value);
    else if (privateChat || !value) withToken.delete(key);
    if (privateChat || secret || !value) retain(key, '');
    if (!value) temporary.delete(key);
    try {
        if (value && !privateChat && !secret) localStorage.setItem(PREFIX + key, value);
        else localStorage.removeItem(PREFIX + key);
        window.gaiaWindow?.draftsChanged?.();
    } catch (err) {
        log.ui.warn(`Couldn't save the draft for ${key}`, err);
        if ((privateChat || secret) && value) notifyDraft(key, true);
        return false;
    }
    if (!secret) withToken.delete(key);
    retain(key, '');
    notifyDraft(key, !!value);
    return true;
}

export function clearSavedDraft(key: string): void {
    writeSavedDraft(key, '');
}
