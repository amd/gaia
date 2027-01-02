// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import { useWorkStore } from '../stores/workStore';
import type { WorkDesk, WorkProject, WorkTask } from '../types/api.gen';
import { captureTask } from './taskModel';
import { searchableProject, sourceKey, type Sources } from './workModel';

export const days = ['someday', 'today', 'tomorrow'] as const;
export interface Line { title: string; day: typeof days[number]; picked?: string }
export const blankLine: Line = { title: '', day: 'someday' };

/** A change that never reached the disk. With `task`, it can be sent again.
 * `edit` changed a task that was already on the list. `loose` was written
 * before its project was made, so it can still go to any list. */
export interface Unsaved { id: string; title: string; project_id: string; task?: WorkTask; home?: string; hidden?: boolean; edit?: boolean; loose?: boolean; /** What an edit was meant to leave the task as. */ status?: WorkTask['status'] }

interface LineState {
    /** Words on each quick line, by project. The agenda uses ''. */
    lines: Record<string, Line>;
    /** Projects My work could last show with every source checked. Unset until the first check. */
    known?: string[];
    unsaved: Unsaved[];
    /** New tasks on their way to the disk. */
    saving: Unsaved[];
    /** Just completed from its own page, for the list to offer Undo. */
    finished?: { before: WorkTask; after: WorkTask; at: number };
}

/** Lives for this app session only. The list can close, refresh or give way
 * to a search while someone types or a save is on its way. */
export const useQuickLine = create<LineState>(() => ({ lines: {}, known: undefined, unsaved: [], saving: [] }));

export function writeLine(place: string, change: Partial<Line>) {
    useQuickLine.setState(({ lines }) => ({ lines: { ...lines, [place]: { ...(lines[place] ?? blankLine), ...change } } }));
}

export function forget(id: string) {
    useQuickLine.setState(({ unsaved }) => ({ unsaved: unsaved.filter(item => item.id !== id) }));
}

/** A lost reply can still have reached the disk. A reload shows that. */
export function landed(item: Unsaved, tasks: WorkTask[] | undefined): boolean {
    return !!tasks?.some(task => task.id === item.id && (item.task || (item.status && item.status === task.status)));
}

export function notSaved(item: Unsaved) {
    useQuickLine.setState(({ unsaved }) => ({ unsaved: [...unsaved.filter(other => other.id !== item.id), item] }));
}

/** May this project be named outside its own page? A routine check hides every
 * project with files for a moment, so one already shown stays until it is over. */
export function canShow(p: WorkProject, index: Sources): boolean {
    if (!p.links.length) return true;
    const { sessionsReady } = useWorkStore.getState();
    if (sessionsReady && searchableProject(p, index)) return true;
    return !(sessionsReady && index.library === 'ready') && !!useQuickLine.getState().known?.includes(p.id)
        && !p.links.some(link => index.restricted.has(sourceKey(link)));
}

/** The list for tasks with no project of their own. */
export interface Home { id: string; name: string; project?: WorkProject; /** It may be private. Nobody can tell yet. */ checking?: boolean }

const homeId = /^my-tasks(-\d+)?$/;

/** Its id is fixed, so a new name, another language or a second window still
 * finds the same list. One that turned private is left alone for the next id. */
export function homeList(projects: WorkProject[], name: string, index: Sources): Home {
    const checked = useWorkStore.getState().sessionsReady && index.library === 'ready';
    const open = projects.filter(p => canShow(p, index)
        || (!checked && !p.links.some(link => index.restricted.has(sourceKey(link)))));
    const own = open.filter(p => homeId.test(p.id)).sort((a, b) => Number(canShow(b, index)) - Number(canShow(a, index)) || a.id.localeCompare(b.id));
    // Someone may have made a project by this name already. An archived list comes back before another is made.
    const project = own.find(p => !p.archived) ?? open.find(p => !p.archived && p.name === name) ?? own[0];
    if (project) return { id: project.id, name: project.name, project, checking: !canShow(project, index) };
    const { unsaved, saving } = useQuickLine.getState();
    for (let n = 1; ; n++) {
        const id = n === 1 ? 'my-tasks' : `my-tasks-${n}`;
        if (!projects.some(p => p.id === id) && ![...unsaved, ...saving].some(item => item.hidden && item.project_id === id)) return { id, name };
    }
}

/** File a new task whose project is gone, private or not made yet, against the newest copy of the desk. */
export function fileTask(desk: WorkDesk, task: WorkTask, name: string, index: Sources): WorkDesk {
    if (desk.projects.some(p => p.id === task.project_id && !p.archived && canShow(p, index))) return captureTask(desk, task);
    const home = homeList(desk.projects, name, index);
    if (home.checking) throw new Error('My tasks is being checked');
    return captureTask(desk, { ...task, project_id: home.id }, home);
}

/** Ask this before a save. Afterwards the project can be gone, and with it the reason to stay quiet. */
export function isHidden(project: string, index: Sources): boolean {
    const place = useWorkStore.getState().desk?.projects.find(p => p.id === project);
    return !!place && !canShow(place, index);
}

/** The list a save made or restored, as it left it, so that Undo can put it back. */
export interface Filed { list?: { made: boolean; project: WorkProject } }

/** `home` names the project that takes a task whose own project is gone.
 * A task written in a hidden project never moves to one that shows. */
export async function addTask(task: WorkTask, home: string, index: Sources, before?: Unsaved): Promise<Filed | false> {
    // Another window can make a private list under the id this task was going to use.
    const loose = before ? before.loose : !useWorkStore.getState().desk?.projects.some(p => p.id === task.project_id);
    const isPrivate = () => !loose && (!!before?.hidden || isHidden(task.project_id, index));
    const hidden = isPrivate();
    const item: Unsaved = { id: task.id, title: task.title, project_id: task.project_id, task, home, hidden, loose };
    const settle = () => useQuickLine.setState(({ saving }) => ({ saving: saving.filter(other => other.id !== task.id) }));
    forget(task.id);
    settle();
    useQuickLine.setState(({ saving }) => ({ saving: [...saving, item] }));
    let filed: Filed = {};
    const saved = await useWorkStore.getState().save(d => {
        const own = d.projects.find(p => p.id === task.project_id);
        const next = hidden || (!loose && own && !canShow(own, index)) ? captureTask(d, task) : fileTask(d, task, home, index);
        const place = next.tasks!.find(other => other.id === task.id)!.project_id;
        const was = d.projects.find(p => p.id === place);
        filed = !was || was.archived ? { list: { made: !was, project: next.projects.find(p => p.id === place)! } } : {};
        return next;
    }, 'task');
    settle();
    if (saved) return filed;
    notSaved({ ...item, hidden: hidden || isPrivate() });
    return false;
}
