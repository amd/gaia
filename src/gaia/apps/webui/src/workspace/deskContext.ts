// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useContext } from 'react';
import type { WorkDesk, WorkLink } from '../types/api.gen';
import type { WorkJump, WorkTab } from '../stores/workStore';
import type { Activity, Source, Sources } from './workModel';

export type Page =
    | { view: 'list'; tab: WorkTab }
    | { view: 'project'; id: string }
    | { view: 'edit'; id?: string; add?: WorkLink; group?: string }
    | { view: 'choose'; link: WorkLink }
    | { view: 'watch'; source: Source; shelve?: boolean }
    | { view: 'brief'; project?: string; file?: string }
    | { view: 'options' };

export interface DeskActions {
    desk: WorkDesk;
    index: Sources;
    active: Activity;
    now: number;
    query: string;
    save: (edit: (d: WorkDesk) => WorkDesk) => Promise<boolean>;
    saving: boolean;
    navigate: (next: Page, replace?: boolean) => void;
    dirty: (changed: boolean) => void;
    cancel: () => void;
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
