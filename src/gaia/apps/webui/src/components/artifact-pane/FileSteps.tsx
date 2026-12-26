// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Previous and next through the files of the answer the open file came from. */

import { useMemo } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { samePath, useArtifactStore } from '../../stores/artifactStore';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import type { Message } from '../../types';

const NONE: readonly string[] = [];

/** The newest answer that wrote *path*, as its list of files; the same array while nothing changed. */
function answerFiles(messages: readonly Message[], path: string) {
    for (let i = messages.length - 1; i >= 0; i--) {
        const files = messages[i].turnSummary?.files;
        if (files?.some((f) => samePath(f.path, path))) return files;
    }
    return undefined;
}

/** Every file of the answer *path* belongs to, in its order; empty for a file no answer wrote. */
export function useAnswerFiles(chat: string, path: string | null): readonly string[] {
    const turn = useArtifactStore((s) => s.turn[chat]);
    const files = useChatStore((s) => (path === null ? undefined : answerFiles(s.messages, path)));
    return useMemo(() => {
        const live = turn?.filter((d) => d.status === 'ready').map((d) => d.path) ?? NONE;
        if (path !== null && live.some((p) => samePath(p, path))) return live;
        return files?.map((f) => f.path) ?? NONE;
    }, [turn, files, path]);
}

/** Show the file *by* places along, going round at the ends. */
export function stepFile(chat: string, files: readonly string[], path: string, by: number): void {
    const at = files.findIndex((p) => samePath(p, path));
    if (files.length < 2 || at === -1) return;
    useArtifactStore.getState().show(chat, files[(at + by + files.length) % files.length]);
}

export function FileSteps({ chat, path, files }: { chat: string; path: string; files: readonly string[] }) {
    const t = useT();
    const at = files.findIndex((p) => samePath(p, path));
    if (files.length < 2 || at === -1) return null;
    return (
        <span className="dp-steps" role="group" aria-label={t('filePreview.steps')}>
            <button type="button" className="btn-icon-sm" onClick={() => stepFile(chat, files, path, -1)} aria-label={t('filePreview.previous')} title={t('filePreview.previous')}>
                <ChevronLeft size={15} aria-hidden="true" />
            </button>
            <span className="dp-steps-count">{t('imageViewer.count', { n: at + 1, total: files.length })}</span>
            <button type="button" className="btn-icon-sm" onClick={() => stepFile(chat, files, path, 1)} aria-label={t('filePreview.next')} title={t('filePreview.next')}>
                <ChevronRight size={15} aria-hidden="true" />
            </button>
        </span>
    );
}
