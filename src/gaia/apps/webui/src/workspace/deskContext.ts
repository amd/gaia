// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useContext } from 'react';
import type { WorkDesk, WorkLink } from '../types/api.gen';
import type { Background, WorkJump, WorkTab } from '../stores/workStore';
import type { Activity, Source, Sources } from './workModel';

export type Page =
    | { view: 'list'; tab: WorkTab }
    | { view: 'project'; id: string }
    | { view: 'task'; project?: string; id?: string; draft?: { title: string; plan: string; project: string } }
    | { view: 'edit'; id?: string; add?: WorkLink; group?: string }
    | { view: 'choose'; link: WorkLink }
    | { view: 'watch'; source: Source; shelve?: boolean }
    | { view: 'brief'; project?: string; file?: string }
    | { view: 'options' };

/** Saved only while a detail screen is open. A row is identified by its
 * source, never by a position that could now belong to another customer. */
export interface ListPlace {
    id: string;
    action: string;
    filter?: string;
    /** The same exchange can produce several files. Keep only its key and
     * the number of history pages the user chose to load. */
    creation?: { key: string; messageId: number; pages: number };
}

export interface DeskActions {
    returnTo?: ListPlace;
    returnFilter?: string;
    finishReturn: () => void;
    remember: (place: ListPlace) => void;
    desk: WorkDesk;
    index: Sources;
    active: Activity;
    now: number;
    query: string;
    /** A background save leaves the screen usable while it is on its way. */
    save: (edit: (d: WorkDesk) => WorkDesk, background?: Background) => Promise<boolean>;
    saving: boolean;
    navigate: (next: Page, replace?: boolean) => void;
    dirty: (changed: boolean) => void;
    cancel: () => void;
    finish: () => void;
    openChat: (link: WorkJump) => void;
    prepare: (text: string, docs: string[], project?: string) => void;
    schedule: (prompt?: string, name?: string) => void;
    notice: (message: string) => void;
    learn: boolean;
}
export const DeskContext = createContext<DeskActions | null>(null);
export function useDesk() {
    const actions = useContext(DeskContext);
    if (!actions) throw new Error('My work control outside its dialog');
    return actions;
}
