// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo, useMemo } from 'react';
import { Eye, EyeOff, FileClock } from 'lucide-react';
import { type FileReview, sameFile } from '../hooks/useCheckedSubmit';
import type { MemoryState } from '../hooks/useMemoryStatus';
import { useT } from '../i18n/useT';
import { dateLocale } from '../i18n/translator';
import { readyFile } from '../workspace/workModel';
import { useChatStore } from '../stores/chatStore';
import { visibleName } from '../utils/calendarApproval.core';
import { formatSize } from '../utils/format';

/** The draft stays editable. Show exactly what changed under the user's
 * original Send, including both locations when two clients use the same name. */
export const DraftReview = memo(function DraftReview({ original, memory, makePrivate }: {
    original: FileReview;
    memory: MemoryState;
    makePrivate: () => void;
}) {
    const t = useT();
    const ids = useChatStore(s => s.draftDocumentIds);
    const documents = useChatStore(s => s.documents);
    const changes = useMemo(() => {
        const selected = new Set(ids);
        return documents.flatMap(after => {
            const before = original.versions.get(after.id);
            return before && selected.has(after.id) && readyFile(after) && !sameFile(before, after) ? [{ before, after }] : [];
        });
    }, [ids, documents, original]);
    const changedMemory = memory !== null && memory !== original.memory;
    if (!changes.length && !changedMemory) return null;
    return <div className="draft-review" role="alert">
        {changedMemory && <div className="draft-check">
            {memory === 'off' ? <EyeOff size={16} /> : <Eye size={16} />}
            <span>{t(memory === 'off' ? 'work.memoryNowOff' : memory === 'on' ?
                'work.memoryNowOn' : 'composer.memoryUnknownTitle')}</span>
            {memory !== 'off' && <button type="button" className="link-btn" onClick={makePrivate}>
                {t('work.makePrivate')}
            </button>}
        </div>}
        {!!changes.length && <>
            <div className="draft-check">
                <FileClock size={16} />
                <span>{t(changes.length === 1 ? 'work.reviewBeforeSend' : 'work.reviewSeveral')}</span>
            </div>
            <ul>
                {changes.map(({ before, after }) => {
                    const moved = before.filepath !== after.filepath || before.filename !== after.filename;
                    const resized = before.file_size !== after.file_size;
                    // Both versions can round to the same value, even after a real edit.
                    const exact = resized && formatSize(before.file_size) === formatSize(after.file_size);
                    const size = (bytes: number) => exact ? bytes.toLocaleString(dateLocale(t)) + ' B' : formatSize(bytes);
                    return <li key={after.id}>
                        {(moved || resized) && <div>
                            <span>{t('work.fileBefore')}</span>
                            <bdi dir="ltr">{visibleName(before.filepath || before.filename)}</bdi>
                            {resized && <bdi dir="ltr">{size(before.file_size)}</bdi>}
                        </div>}
                        <div>
                            <span>{t(moved || resized ? 'work.fileNow' : 'work.updated')}</span>
                            <bdi dir="ltr">{visibleName(after.filepath || after.filename)}</bdi>
                            {resized && <bdi dir="ltr">{size(after.file_size)}</bdi>}
                        </div>
                    </li>;
                })}
            </ul>
        </>}
    </div>;
});
