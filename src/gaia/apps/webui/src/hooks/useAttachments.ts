// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import type { Translate } from '../i18n/useT';
import { useT } from '../i18n/useT';
import * as api from '../services/api';
import { log } from '../utils/logger';
import { composeWithLinks } from '../utils/attachmentLinks';
import { usePickedElementsStore } from '../stores/pickedElementsStore';
import { holdUndo } from '../stores/undoStore';
import { isolate } from '../i18n/registry';
import { isMediaFile } from '../utils/mediaFiles';
import { uploadRefusalText } from '../utils/uploadErrors';
import type { Attachment } from '../types';
import type { PageElementWire } from '../../services/browser-pane/contract';

/** Files attached to the message being composed, uploaded as soon as they are added. */
export interface UseAttachments {
    attachments: Attachment[];
    addFiles: (files: File[]) => void;
    /** Takes pasted files of any type; returns true when it consumed the paste. */
    handlePaste: (e: React.ClipboardEvent) => boolean;
    remove: (id: string) => void;
    clear: () => void;
    /** True when at least one attachment has uploaded. */
    hasUploaded: boolean;
    hasImage: boolean;
    uploading: boolean;
    /** The message text with markdown links to the uploaded files appended. */
    compose: (text: string) => string;
    /** The chips picked in the browser pane, for the request being sent; clears them. */
    takeElements: () => PageElementWire[] | undefined;
}

/** The upload refusal in the chosen language; a refusal this build doesn't know shows the server's own words. */
function uploadErrorText(err: unknown, t: Translate): string {
    if (!(err instanceof api.ApiError)) return err instanceof Error ? err.message : t('composer.uploadFailed');
    return uploadRefusalText(err.reason, err.body, err.message, t);
}

function screenshotName(): string {
    return `screenshot-${new Date().toISOString().slice(0, 19).replace(/[T:]/g, '-')}.png`;
}

export function useAttachments(): UseAttachments {
    const t = useT();
    const [attachments, setAttachments] = useState<Attachment[]>([]);
    const mounted = useRef(true);
    const current = useRef<Attachment[]>([]);
    current.current = attachments;
    const uploads = useRef(new Map<string, AbortController>());
    // Removed chips waiting out their Undo; an upload that ends meanwhile still lands on them.
    const held = useRef(new Map<string, Attachment>());
    // Bumped when the message is sent or cleared, so an Undo for an earlier one restores nothing.
    const generation = useRef(0);
    const patch = useCallback((id: string, update: (a: Attachment) => Attachment) => {
        setAttachments((prev) => prev.map((a) => (a.id === id ? update(a) : a)));
        const gone = held.current.get(id);
        if (gone) held.current.set(id, update(gone));
    }, []);
    useEffect(() => {
        mounted.current = true;
        return () => { mounted.current = false; };
    }, []);

    const upload = useCallback(async (attachment: Attachment) => {
        const controller = new AbortController();
        uploads.current.set(attachment.id, controller);
        try {
            const result = attachment.isMedia
                ? await api.uploadMedia(attachment.file, (progress) => {
                    if (!mounted.current) return;
                    patch(attachment.id, (a) => ({ ...a, progress }));
                }, controller.signal)
                : await api.uploadFile(attachment.file);
            if (!mounted.current) return;
            patch(attachment.id, (a) => ({ ...a, uploading: false, uploaded: true, serverUrl: result.url }));
        } catch (err) {
            if (controller.signal.aborted) return;
            log.chat.error(`Upload failed: ${attachment.name}`, err);
            if (!mounted.current) return;
            const message = uploadErrorText(err, t);
            patch(attachment.id, (a) => ({ ...a, uploading: false, error: message }));
        } finally {
            uploads.current.delete(attachment.id);
        }
    }, [t, patch]);

    const addFiles = useCallback((files: File[]) => {
        const taken = [...current.current];
        for (const file of files) {
            // The same file picked twice is one chip; a refused one may be retried.
            if (taken.some((a) => !a.error && a.file.name === file.name && a.file.size === file.size
                && a.file.lastModified === file.lastModified)) continue;
            const isImage = file.type.startsWith('image/');
            const attachment: Attachment = {
                id: `attach-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
                file,
                name: file.name || (isImage ? screenshotName() : 'file'),
                url: isImage ? URL.createObjectURL(file) : '',
                uploading: true,
                uploaded: false,
                isImage,
                isMedia: isMediaFile(file.name),
            };
            taken.push(attachment);
            setAttachments((prev) => [...prev, attachment]);
            void upload(attachment);
        }
    }, [upload]);

    const handlePaste = useCallback((e: React.ClipboardEvent): boolean => {
        // Files win over text: apps often put the file's name on the clipboard beside it.
        const files = Array.from(e.clipboardData?.items ?? [])
            .filter((item) => item.kind === 'file')
            .map((item) => item.getAsFile())
            .filter((f): f is File => f !== null);
        if (files.length === 0) return false;
        e.preventDefault();
        addFiles(files);
        return true;
    }, [addFiles]);

    const remove = useCallback((id: string) => {
        const at = current.current.findIndex((a) => a.id === id);
        if (at < 0) return;
        const gone = current.current[at];
        const made = generation.current;
        held.current.set(id, gone);
        setAttachments((prev) => prev.filter((a) => a.id !== id));
        holdUndo({
            message: { key: 'undo.attachmentRemoved', params: { name: isolate(gone.name, 'ltr') } },
            onUndo: () => {
                const back = held.current.get(id);
                held.current.delete(id);
                if (!back || made !== generation.current || !mounted.current) return;
                setAttachments((prev) => {
                    if (prev.some((a) => a.id === id)) return prev;
                    const next = [...prev];
                    next.splice(Math.min(at, next.length), 0, back);
                    return next;
                });
            },
            onCommit: () => {
                const done = held.current.get(id) ?? gone;
                held.current.delete(id);
                uploads.current.get(id)?.abort();
                if (done.url) URL.revokeObjectURL(done.url);
            },
        });
    }, []);

    const clear = useCallback(() => {
        generation.current += 1;
        setAttachments((prev) => {
            prev.forEach((a) => { if (a.url) URL.revokeObjectURL(a.url); });
            return [];
        });
    }, []);

    const compose = useCallback((text: string) => {
        const uploaded = attachments.filter((a): a is Attachment & { serverUrl: string } => a.uploaded && !!a.serverUrl);
        return composeWithLinks(text, uploaded, t('composer.mediaPrompt'));
    }, [attachments, t]);

    return {
        attachments,
        addFiles,
        handlePaste,
        remove,
        clear,
        hasUploaded: attachments.some((a) => a.uploaded),
        hasImage: attachments.some((a) => a.uploaded && a.isImage),
        uploading: attachments.some((a) => a.uploading),
        compose,
        takeElements: usePickedElementsStore.getState().take,
    };
}
