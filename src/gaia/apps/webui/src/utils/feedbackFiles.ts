// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Files added to feedback: what the dialog takes, before the backend and the inbox check again. */

import type { MessageKey } from '../i18n/registry';
import { formatSize } from './format';
import { dataUrlBytes, encodeJpeg } from './feedbackImages';
import { log } from './logger';

/** The backend's limits (src/gaia/feedback_files.py). */
export const MAX_FILES = 4;
export const MAX_FILE_BYTES = 1_500_000;
export const MAX_FILES_BYTES = 3_000_000;

const IMAGES = ['png', 'jpg', 'jpeg', 'webp'];
const TEXT = ['txt', 'md', 'log', 'csv'];
const DOCUMENTS = ['pdf', 'docx', 'pptx', 'xlsx', ...TEXT];
/** What the file picker offers. */
export const ACCEPT = [...IMAGES, ...DOCUMENTS].map((e) => `.${e}`).join(',');

/** Held in memory only, until it is sent, removed or GAIA closes. */
export interface FeedbackAttachment {
    id: string;
    name: string;
    size: number;
    /** The content, base64. */
    data: string;
    /** A data URL to show, for an image. */
    url?: string;
}

/** The window's screenshot, among the files once it is ticked. */
export const SHOT_ID = 'screenshot';

/** A file the dialog can't take, with the reason in the app's words. */
export class FileRefusal extends Error {
    constructor(readonly key: MessageKey, readonly params: Record<string, string | number>) {
        super(key);
        this.name = 'FileRefusal';
    }
}

let count = 0;

/** An image attachment from a data URL. */
export function imageAttachment(id: string, name: string, url: string): FeedbackAttachment {
    return { id, name, size: dataUrlBytes(url), data: url.slice(url.indexOf(',') + 1), url };
}

function readBase64(file: File): Promise<string> {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => { const url = String(reader.result); resolve(url.slice(url.indexOf(',') + 1)); };
        reader.onerror = () => reject(reader.error ?? new Error('The file could not be read.'));
        reader.readAsDataURL(file);
    });
}

function isUtf8(base64: string): boolean {
    try {
        const text = new TextDecoder('utf-8', { fatal: true }).decode(Uint8Array.from(atob(base64), (c) => c.charCodeAt(0)));
        return !text.includes('\0');
    } catch {
        return false;
    }
}

/** Refuse *item* when the report, already holding *others*, has no room for it. */
export function checkRoom(item: Pick<FeedbackAttachment, 'name' | 'size'>, others: readonly FeedbackAttachment[]): void {
    if (others.length >= MAX_FILES) throw new FileRefusal('feedback.files.tooMany', { count: MAX_FILES, name: item.name });
    const total = others.reduce((sum, f) => sum + f.size, item.size);
    if (item.size > MAX_FILE_BYTES || total > MAX_FILES_BYTES) {
        throw new FileRefusal('feedback.files.tooBig', { name: item.name, size: formatSize(MAX_FILE_BYTES), total: formatSize(MAX_FILES_BYTES) });
    }
}

/** *file* ready to send beside *others*; throws a FileRefusal that says why not. */
export async function prepareFile(file: File, others: readonly FeedbackAttachment[]): Promise<FeedbackAttachment> {
    const { name } = file;
    const dot = name.lastIndexOf('.');
    const ext = dot < 0 ? '' : name.slice(dot + 1).toLowerCase();
    const image = IMAGES.includes(ext);
    if (!image && !DOCUMENTS.includes(ext)) throw new FileRefusal('feedback.files.type', { name });
    // An image shrinks when it is redrawn, so only its place counts here.
    checkRoom({ name, size: image ? 0 : file.size }, others);
    const id = `file-${++count}`;
    let item: FeedbackAttachment;
    try {
        if (!file.size) throw new Error('The file is empty.');
        if (image) {
            item = imageAttachment(id, `${name.slice(0, dot)}.jpg`, await encodeJpeg(file));
        } else {
            const data = await readBase64(file);
            if (TEXT.includes(ext) && !isUtf8(data)) throw new FileRefusal('feedback.files.type', { name });
            item = { id, name, size: file.size, data };
        }
    } catch (err) {
        if (err instanceof FileRefusal) throw err;
        log.ui.warn(`Could not read ${name} for feedback`, err);
        throw new FileRefusal('feedback.files.unreadable', { name });
    }
    checkRoom(item, others);
    return item;
}
