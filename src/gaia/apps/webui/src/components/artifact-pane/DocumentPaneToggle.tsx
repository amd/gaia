// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo } from 'react';
import { FileText } from 'lucide-react';
import { DOC_OVERLAY_QUERY, isDocumentPath, useArtifactStore, useChatDocuments } from '../../stores/artifactStore';
import { useChatStore } from '../../stores/chatStore';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { useT } from '../../i18n/useT';
import type { Message } from '../../types';

/** The newest document the chat's answers wrote, from what is already loaded. */
function newestDocument(messages: Message[]): string | null {
    for (let i = messages.length - 1; i >= 0; i--) {
        const files = messages[i].turnSummary?.files ?? [];
        for (let j = files.length - 1; j >= 0; j--) {
            if (isDocumentPath(files[j].path)) return files[j].path;
        }
    }
    return null;
}

/** The chat header's way back to the document pane; shown once the chat has a document. */
export function DocumentPaneToggle({ messages }: { messages: Message[] }) {
    const t = useT();
    const chat = useChatStore((s) => s.currentSessionId);
    const docs = useChatDocuments(chat);
    const overlay = useMediaQuery(DOC_OVERLAY_QUERY);
    const overlayOpen = useArtifactStore((s) => s.overlayOpen);
    const newest = useMemo(() => newestDocument(messages), [messages]);
    const target = docs.active ?? newest;
    if (!chat || target === null) return null;
    const open = docs.active !== null && (overlay ? overlayOpen : docs.open);
    const label = t(open ? 'docPane.hide' : 'docPane.show');
    return (
        <button
            type="button"
            className={`btn-icon-sm dp-toggle${open ? ' active' : ''}`}
            onClick={() => (open ? useArtifactStore.getState().close(chat) : useArtifactStore.getState().show(chat, target))}
            aria-label={label}
            aria-pressed={open}
            title={label}
        >
            <FileText size={15} />
        </button>
    );
}
