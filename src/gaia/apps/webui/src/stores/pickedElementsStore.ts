// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Elements the user picked in the browser pane, as chips in the composer
 * until that chat's next message takes them. The window keeps inactive
 * chips in memory only. Each chip's crop uploads as soon as it
 * arrives and travels like any image attachment.
 */

import { create } from 'zustand';
import { onSessionRemoved, useChatStore } from './chatStore';
import * as api from '../services/api';
import { log } from '../utils/logger';
import type { PageElementWire, PickEvent, PickedElement } from '../../services/browser-pane/contract';

export type ChipPart = 'html' | 'styles' | 'screenshot';

/** The most one message carries; the UI server refuses more (`MAX_ELEMENTS` in gaia/browser/picked.py). */
export const MAX_PICKED_ELEMENTS = 8;

export interface ElementChipState {
    element: PickedElement;
    /** The picking run that made it; a later event of that run replaces the run's chips. */
    run: number;
    include: Record<ChipPart, boolean>;
    cropUrl: string | null;
    uploading: boolean;
    error: string | null;
}

interface PickedElementsStore {
    /** A first send owns the draft until a chat is assigned or the user moves on. */
    opening: boolean;
    chips: ElementChipState[];
    /** Refs the user removed; a later event of the run that picked them must not bring them back. */
    dismissed: string[];
    applyPick: (event: PickEvent) => void;
    toggle: (ref: string, part: ChipPart) => void;
    remove: (ref: string) => void;
    /** The chips as the next chat request carries them; clears the composer. */
    take: () => PageElementWire[] | undefined;
    detach: () => ElementChipState[] | undefined;
    restore: (chat: string | null, chips: ElementChipState[]) => void;
}

function cropFile(element: PickedElement): File {
    const bytes = Uint8Array.from(atob(element.crop as string), (c) => c.charCodeAt(0));
    return new File([bytes], `picked-${element.ref}.png`, { type: 'image/png' });
}

export function toWire(chip: ElementChipState): PageElementWire {
    const { crop: _crop, outerHTML, styles, ...rest } = chip.element;
    return {
        ...rest,
        outerHTML: chip.include.html ? outerHTML : null,
        styles: chip.include.styles ? styles : null,
        cropUrl: chip.include.screenshot ? chip.cropUrl : null,
    };
}

const waiting = new Map<string | null, ElementChipState[]>();

/** New chat selections stay in the original window when its pane is closed. */
export function hasPickedElements(chat: string | null) {
    if (chat === useChatStore.getState().currentSessionId) return usePickedElementsStore.getState().chips.length > 0;
    return !!waiting.get(chat)?.length;
}

export const usePickedElementsStore = create<PickedElementsStore>((set, get) => {
    const update = (chat: string | null, ref: string, change: Partial<ElementChipState>) => {
        const active = chat === useChatStore.getState().currentSessionId;
        const chips = active ? get().chips : waiting.get(chat);
        if (!chips) return;
        const next = chips.map((c) => (c.element.ref === ref ? { ...c, ...change } : c));
        if (active) set({ chips: next });
        else waiting.set(chat, next);
    };

    const upload = (element: PickedElement) => {
        const chat = useChatStore.getState().currentSessionId;
        api.uploadFile(cropFile(element))
            .then((res) => update(chat, element.ref, { uploading: false, cropUrl: res.url }))
            .catch((err) => {
                log.chat.error(`Could not upload the picture of picked element ${element.ref}`, err);
                update(chat, element.ref, { uploading: false, error: err instanceof Error ? err.message : String(err) });
            });
    };

    return {
        chips: [],
        opening: false,
        dismissed: [],
        applyPick: ({ chat, run, elements }) => {
            const { currentSessionId, pendingPrompt } = useChatStore.getState();
            if (chat !== undefined && chat !== currentSessionId) return;
            if (get().opening || (pendingPrompt?.browser && pendingPrompt.sessionId === currentSessionId)) return;
            const before = new Map(get().chips.map((c) => [c.element.ref, c]));
            const fresh: PickedElement[] = [];
            const mine = elements.filter((e) => !get().dismissed.includes(e.ref)).map((element): ElementChipState => {
                const kept = before.get(element.ref);
                if (kept) return { ...kept, element, run };
                fresh.push(element);
                return {
                    element,
                    run,
                    // Off by default: a crop makes the agent look at it, which costs minutes per reply.
                    include: { html: true, styles: true, screenshot: false },
                    cropUrl: null,
                    uploading: element.crop !== null,
                    error: null,
                };
            });
            set((s) => ({ chips: [...s.chips.filter((c) => c.run !== run), ...mine] }));
            fresh.filter((e) => e.crop !== null).forEach(upload);
        },
        toggle: (ref, part) =>
            set((s) => ({
                chips: s.chips.map((c) =>
                    c.element.ref === ref ? { ...c, include: { ...c.include, [part]: !c.include[part] } } : c,
                ),
            })),
        remove: (ref) =>
            set((s) => ({ chips: s.chips.filter((c) => c.element.ref !== ref), dismissed: [...s.dismissed, ref] })),
        take: () => get().detach()?.map(toWire),
        detach: () => {
            const { chips } = get();
            if (chips.length === 0) return undefined;
            set({ chips: [] });
            return chips;
        },
        restore: (chat, chips) => {
            if (chat === useChatStore.getState().currentSessionId) set((s) => ({ chips: [...chips, ...s.chips] }));
            else waiting.set(chat, [...chips, ...(waiting.get(chat) ?? [])]);
        },
    };
});

useChatStore.subscribe(({ currentSessionId: next }, { currentSessionId: previous }) => {
    if (next === previous) return;
    const { chips } = usePickedElementsStore.getState();
    if (chips.length) waiting.set(previous, chips);
    const incoming = waiting.get(next);
    waiting.delete(next);
    if (chips.length || incoming) usePickedElementsStore.setState({ chips: incoming ?? [] });
});

onSessionRemoved((id) => waiting.delete(id));
