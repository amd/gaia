// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import { useWorkStore } from '../stores/workStore';
import type { WorkProject, WorkTask } from '../types/api.gen';
import { captureTask } from './taskModel';
import { searchableProject, sourceKey, type Sources } from './workModel';

export const days = ['someday', 'today', 'tomorrow'] as const;
export interface Line { title: string; day: typeof days[number]; picked?: string }
export const blankLine: Line = { title: '', day: 'someday' };

/** A change that never reached the disk. With `task`, it can be sent again. */
export interface Unsaved { id: string; title: string; project_id: string; task?: WorkTask; home?: string; hidden?: boolean }

interface LineState {
    /** Words on each quick line, by project. The agenda uses ''. */
    lines: Record<string, Line>;
    /** Projects My work could last show with every source checked. Unset until the first check. */
    known?: string[];
    unsaved: Unsaved[];
}

/** Lives for this app session only. The list can close, refresh or give way
 * to a search while someone types or a save is on its way. */
export const useQuickLine = create<LineState>(() => ({ lines: {}, known: undefined, unsaved: [] }));

export function writeLine(place: string, change: Partial<Line>) {
    useQuickLine.setState(({ lines }) => ({ lines: { ...lines, [place]: { ...(lines[place] ?? blankLine), ...change } } }));
}

export function forget(id: string) {
    useQuickLine.setState(({ unsaved }) => ({ unsaved: unsaved.filter(item => item.id !== id) }));
}

export function notSaved({ id, title, project_id, task, home, hidden }: Unsaved) {
    useQuickLine.setState(({ unsaved }) => ({ unsaved: [...unsaved.filter(other => other.id !== id), { id, title, project_id, task, home, hidden }] }));
}

/** May this project be named outside its own page? A routine check hides every
 * project with files for a moment, so one already shown stays until it is over. */
export function canShow(p: WorkProject, index: Sources): boolean {
    const { sessionsReady } = useWorkStore.getState();
    if (sessionsReady && searchableProject(p, index)) return true;
    return !(sessionsReady && index.library === 'ready') && !!useQuickLine.getState().known?.includes(p.id)
        && !p.links.some(link => index.restricted.has(sourceKey(link)));
}

/** `home` names the project that takes a task whose own project is gone. */
export async function addTask(task: WorkTask, home: string, index: Sources): Promise<boolean> {
    forget(task.id);
    if (await useWorkStore.getState().save(d => captureTask(d, task, home, p => canShow(p, index)), 'task')) return true;
    const place = useWorkStore.getState().desk?.projects.find(p => p.id === task.project_id);
    // Remember this now. The project can be deleted before the message is read.
    notSaved({ id: task.id, title: task.title, project_id: task.project_id, task, home, hidden: !!place && !canShow(place, index) });
    return false;
}
