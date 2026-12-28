// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { draftChoices, useChatStore } from '../stores/chatStore';
import { useModelStore } from '../stores/modelStore';
import { usePickedElementsStore } from '../stores/pickedElementsStore';
import { useWorkStore } from '../stores/workStore';
import type { MemoryState } from './useMemoryStatus';

// Re-indexing can replace a file under the same ID. Compare only the selected
// records, in selection order. A change in last access time is harmless.
function selectedVersions() {
    const { draftDocumentIds, documents } = useChatStore.getState();
    if (!draftDocumentIds.length) return '';
    const byId = new Map(documents.map(d => [d.id, d]));
    return JSON.stringify(draftDocumentIds.map(id => {
        const d = byId.get(id);
        return d && [id, d.filepath, d.filename, d.indexed_at, d.file_size, d.chunk_count, d.indexing_status];
    }));
}

type Press = { inputs: unknown[]; versions: string; memory: MemoryState; started: boolean };

/** A foreground click may straddle a file or Memory check. Hold just that
 * click, and only while the user is still looking at exactly the same draft. */
export function useCheckedSubmit(
    submit: (valid?: () => boolean) => Promise<void>, checking: boolean, blocked: boolean,
    text: string, uploads: readonly unknown[], focusRequest: number, memory: MemoryState, changed: () => void,
) {
    const press = useRef<Press | null>(null);
    const [preparing, setPreparing] = useState(false);
    const cancel = useCallback(() => { press.current = null; setPreparing(false); }, []);
    const inputs = () => {
        const model = useModelStore.getState().active;
        const chat = useChatStore.getState();
        return [
            text, uploads, focusRequest, chat.currentSessionId, chat.draftPrivate, ...Object.values(draftChoices()),
            model?.provider, model?.model, usePickedElementsStore.getState().chips, useWorkStore.getState().draftProject,
        ];
    };
    const onSubmit = () => {
        if (press.current || blocked) return;
        if (!checking) return void submit();
        press.current = { inputs: inputs(), versions: selectedVersions(), memory, started: false };
        setPreparing(true);
    };
    useLayoutEffect(() => {
        if (!preparing) return;
        const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') cancel(); };
        window.addEventListener('blur', cancel);
        window.addEventListener('keydown', escape);
        window.addEventListener('pointerdown', cancel, true);
        return () => {
            press.current = null;
            window.removeEventListener('blur', cancel);
            window.removeEventListener('keydown', escape);
            window.removeEventListener('pointerdown', cancel, true);
        };
    }, [preparing, cancel]);
    useLayoutEffect(() => {
        const held = press.current;
        if (!held) return;
        const sameDraft = () => inputs().every((value, i) => value === held.inputs[i]);
        if (blocked || !sameDraft() || document.hidden || (checking && held.started)) return cancel();
        if (memory !== held.memory || selectedVersions() !== held.versions) {
            changed();
            return cancel();
        }
        if (checking || held.started) return;
        held.started = true;
        // A slash command can still be waiting for the installed skill list.
        const valid = () => press.current === held && !document.hidden && sameDraft() &&
            selectedVersions() === held.versions;
        void submit(valid).finally(() => { if (press.current === held) cancel(); });
    });
    return { onSubmit, preparing };
}
