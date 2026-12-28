// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { draftChoices, useChatStore } from '../stores/chatStore';
import { useModelStore } from '../stores/modelStore';
import { usePickedElementsStore } from '../stores/pickedElementsStore';
import { useWorkStore } from '../stores/workStore';
import type { MemoryState } from './useMemoryStatus';
import type { Document } from '../types';

// Compare only the attachments the user picked. A new access time or
// another chat using a file doesn't mean the file itself changed.
export function sameFile(a: Document, b: Document) {
    return a.filepath === b.filepath && a.filename === b.filename &&
        a.indexed_at === b.indexed_at && a.file_size === b.file_size &&
        a.chunk_count === b.chunk_count && a.indexing_status === b.indexing_status;
}

function selectedVersions() {
    const { draftDocumentIds, documents } = useChatStore.getState();
    const files = new Map<string, Document>();
    if (!draftDocumentIds.length) return files;
    const selected = new Set(draftDocumentIds);
    for (const file of documents) if (selected.has(file.id)) files.set(file.id, file);
    return files;
}

function sameFiles(versions: FileReview['versions']) {
    if (!versions.size) return true;
    const current = selectedVersions();
    if (current.size !== versions.size) return false;
    for (const [id, before] of versions) {
        const after = current.get(id);
        if (!after || !sameFile(before, after)) return false;
    }
    return true;
}

export type FileReview = { versions: ReadonlyMap<string, Document>; memory: MemoryState };
type Snapshot = FileReview & { inputs: unknown[] };
type Press = Snapshot & { started: boolean };

interface Options {
    submit: (valid?: () => boolean) => Promise<void>;
    checking: boolean;
    blocked: boolean;
    text: string;
    uploads: readonly unknown[];
    focusRequest: number;
    memory: MemoryState;
    review: (original: FileReview | null) => void;
}

/** A foreground click may straddle a file or Memory check. Hold just that
 * click, and only while the user is still looking at exactly the same draft. */
export function useCheckedSubmit({ submit, checking, blocked, text, uploads, focusRequest, memory, review }: Options) {
    const down = useRef<Snapshot | 'cancelled' | null>(null);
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
    const snapshot = (): Snapshot => ({ inputs: inputs(), versions: selectedVersions(), memory });
    const sameDraft = (held: Snapshot) => inputs().every((value, i) => value === held.inputs[i]);
    const needsReview = (held: Snapshot) => memory !== held.memory || !sameFiles(held.versions);
    // Keep the original attachment references only. A warning must never retain the draft text.
    const showChanges = ({ versions, memory }: Snapshot) => review({ versions, memory });
    // Focus and the whole recheck can finish before pointerup. Keyboard
    // activations (zero detail) never reuse a previous, abandoned gesture.
    const onSubmitStart = () => { down.current = snapshot(); };
    const onSubmit = (event?: { detail: number }) => {
        const initial = event?.detail ? down.current : null;
        down.current = null;
        if (initial === 'cancelled' || press.current || blocked || (initial && !sameDraft(initial))) return;
        if (initial && needsReview(initial)) return showChanges(initial);
        review(null);
        if (!checking) return void submit();
        press.current = { ...(initial ?? snapshot()), started: false };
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
        // One failed attachment can disable the button before click. Keep
        // the old selection for comparison with changes to the other files.
        if (blocked && down.current && down.current !== 'cancelled') {
            const initial = down.current;
            // Indexing can finish before pointerup and re-enable the button.
            // Ignore that click even then, without retaining the draft text.
            down.current = 'cancelled';
            if (sameDraft(initial)) showChanges(initial);
        }
        const held = press.current;
        if (!held) return;
        if (!sameDraft(held) || document.hidden || (checking && held.started)) return cancel();
        if (blocked || needsReview(held)) {
            showChanges(held);
            return cancel();
        }
        if (checking || held.started) return;
        held.started = true;
        // A slash command can still be waiting for the installed skill list.
        const valid = () => press.current === held && !document.hidden && sameDraft(held) &&
            sameFiles(held.versions);
        void submit(valid).finally(() => { if (press.current === held) cancel(); });
    });
    return { onSubmitStart, onSubmit, preparing };
}
