// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';
import { useT } from '../i18n/useT';
import { addDroppedFiles } from '../utils/chatDocuments';
import { CHAT_FAILURE_TITLES } from '../utils/documentFailure';
import { ensureSearchModel } from '../utils/ensureSearchModel';
import { isMediaFile } from '../utils/mediaFiles';
import { requestErrorParam } from '../utils/requestErrors';

/** Files dropped anywhere on an open chat. Spread `dropTarget` on its outermost element. */
export function useFileDrop(sessionId: string, addFiles: (files: File[]) => unknown, onError: (message: string | null) => void) {
    const t = useT();
    const [isDragOver, setIsDragOver] = useState(false);

    const handleDrop = useCallback(async (e: React.DragEvent) => {
        e.preventDefault();
        e.stopPropagation();
        setIsDragOver(false);
        if (e.dataTransfer.files.length === 0) return;

        const dropped = Array.from(e.dataTransfer.files);
        // Recordings and photos ride with the message, as on the message box; the rest are indexed.
        const isAttachment = (file: File) => isMediaFile(file.name) || file.type.startsWith('image/');
        const attachments = dropped.filter(isAttachment);
        if (attachments.length > 0) addFiles(attachments);
        const documents = dropped.filter((file) => !isAttachment(file));
        if (documents.length === 0) return;

        if (!(await ensureSearchModel())) return;
        onError(null);
        const failures = await addDroppedFiles(sessionId, documents);
        if (failures.length > 0) {
            onError(failures.map(({ name, stage, error }) => (stage === 'attach' || stage === 'upload'
                ? t(
                    stage === 'attach' ? 'chat.dropAttachFailed' : 'chat.dropUploadFailed',
                    { name, error: requestErrorParam(error) },
                )
                : t(CHAT_FAILURE_TITLES[stage], { name }))).join(' '));
        }
    }, [sessionId, addFiles, onError, t]);

    const handleDragOver = (e: React.DragEvent) => {
        // Dragged text is not a drop target for files.
        if (!e.dataTransfer?.types?.includes('Files')) return;
        e.preventDefault();
        e.stopPropagation();
        setIsDragOver(true);
    };
    const handleDragLeave = (e: React.DragEvent) => { e.preventDefault(); e.stopPropagation(); setIsDragOver(false); };

    return {
        isDragOver,
        dropTarget: {
            onDrop: handleDrop,
            // The composer handles its own drops and stops them, so clear the overlay on the way down.
            onDropCapture: () => setIsDragOver(false),
            onDragOver: handleDragOver,
            onDragLeave: handleDragLeave,
        },
    };
}
