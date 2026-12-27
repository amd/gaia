// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The files one permission card asks about, with no DOM, so the phone app can import it. */

import type { GaiaNotification } from '../types/agent';
import type { Translate } from '../i18n/translator';
import { fileUnseen } from './permissionChange.core';

/** gaiacpp's one card for several new files in one folder (`kWriteFilesPrompt`). */
export const WRITE_FILES_TOOL = 'write_files';

/** Files a card lists before "Show all". */
export const FILES_SHOWN = 3;

/** gaiacpp's notes on a write outside the chat's folders (cpp `kOutsideNewNote`, `kOutsideExistingNote`). */
const OUTSIDE_NEW = "This is outside this chat's folders. Allowing it once covers only what is shown here, and reading it back.";
const OUTSIDE_EXISTING = "This file is already there, outside this chat's folders. Allowing it once covers only this change.";

export interface AskedFile {
    path: string;
    name: string;
    content: string;
    append: boolean;
}

export interface AskedFiles {
    folder: string;
    files: AskedFile[];
    /** Outside the chat's folders, so the answer also opens the place. */
    outside: boolean;
    /** The file was there before; saving changes the user's own file. */
    exists: boolean;
}

const leaf = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;
const parent = (path: string) => path.replace(/[\\/][^\\/]*$/, '') || path;

function askedFile(value: unknown): AskedFile | null {
    const { path, file_path, content, append } = (value ?? {}) as Record<string, unknown>;
    const at = typeof file_path === 'string' ? file_path : path;
    if (typeof at !== 'string' || !at.trim() || typeof content !== 'string') return null;
    return { path: at, name: leaf(at), content, append: append === true };
}

/**
 * What a card for a list of new files, or for one write outside the chat's folders, asks.
 * Null for every other card, and for a list with an entry it can't show: that card
 * then falls back to the agent's whole summary, so nothing on it goes unseen.
 */
export function askedFiles(n: Pick<GaiaNotification, 'tool' | 'toolArgs'>): AskedFiles | null {
    const args = n.toolArgs ?? {};
    const note = typeof args._risk_note === 'string' ? args._risk_note.trim() : '';
    const outside = note === OUTSIDE_NEW || note === OUTSIDE_EXISTING;
    // A note this doesn't know is shown by the ordinary card.
    if (note && !outside) return null;
    if (n.tool === WRITE_FILES_TOOL) {
        if (!Array.isArray(args.files) || !args.files.length || typeof args.folder !== 'string') return null;
        const files = args.files.map(askedFile);
        if (files.some((f) => f === null)) return null;
        return { folder: args.folder, files: files as AskedFile[], outside, exists: false };
    }
    if (n.tool !== 'write_file' || !outside) return null;
    const file = askedFile(args);
    return file && { folder: parent(file.path), files: [file], outside, exists: note === OUTSIDE_EXISTING };
}

/** The card's strong line, and its main button in the same words. */
export function askedFilesText(asked: AskedFiles, t: Translate, mark: (s: string) => string): { heading: string; save: string } {
    const n = asked.files.length;
    if (n > 1) return { heading: t.plural('prompt.files.title', n), save: t.plural('prompt.files.save', n) };
    const [file] = asked.files;
    const name = mark(file.name);
    if (asked.exists && file.append) return { heading: t('prompt.files.titleAdd', { name }), save: t('prompt.files.saveAdd') };
    if (asked.exists) return { heading: t('prompt.files.titleReplace', { name }), save: t('prompt.files.saveReplace') };
    return { heading: t('prompt.files.titleOne', { name }), save: t('prompt.files.saveOne') };
}

/** Whether any listed file holds characters that don't show, folded away or not. */
export const askedFilesUnseen = (asked: AskedFiles): boolean => asked.files.some((f) => fileUnseen(f.content));

/** The files a folder card names, when it asks to read several (`kind: "files"`). */
export function askedPaths(args: Record<string, unknown> | undefined): string[] {
    const paths = args?.kind === 'files' ? args.paths : args?._places;
    return Array.isArray(paths) ? paths.filter((p): p is string => typeof p === 'string') : [];
}
