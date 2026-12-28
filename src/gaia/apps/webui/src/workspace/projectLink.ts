// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { editingDraft, editInterrupted } from '../utils/interruptedDrafts';
import { updateDraftChoices } from '../utils/savedDraft';
import { useChatStore } from '../stores/chatStore';
import { useWorkStore } from '../stores/workStore';
import { useScheduleStore } from '../stores/scheduleStore';
import { withProject, workSources } from './workModel';

/** A draft link is a window-local choice. Snapshot it before starting the chat. */
export function takeDraftProject() {
    const { draftProject } = useWorkStore.getState();
    if (draftProject) useWorkStore.setState({ draftProject: null });
    return draftProject ?? undefined;
}

/** Only the user's explicit unlink edits a stored recovery record. The
 * handoff at Send still needs its link if creating the chat fails. */
export function unlinkDraftProject() {
    const draft = editingDraft();
    if (draft?.project) {
        editInterrupted({ ...draft, project: undefined });
        updateDraftChoices(draft.choices);
    }
    takeDraftProject();
}

export function restoreProject(id?: string) {
    const state = useWorkStore.getState();
    const project = id ? state.desk?.projects.find(p => p.id === id && !p.archived) : undefined;
    useWorkStore.setState({ draftProject: project?.id ?? null });
    return project?.id;
}

export async function collectNewChat(project: string, id: string) {
    const { save } = useWorkStore.getState();
    return save((desk) => {
        const p = desk.projects.find((item) => item.id === project && !item.archived);
        if (!p) throw new Error('Project no longer available');
        if (p.links.some((l) => l.kind === 'chat' && l.id === id && !l.message_id)) return desk;
        const { sessions, documents } = useChatStore.getState();
        const index = workSources(sessions, documents, useScheduleStore.getState().schedules, desk.projects);
        return withProject(desk, {
            ...p,
            updated: Date.now(),
            links: [...p.links, { kind: 'chat', id, message_id: null }],
        }, index);
    });
}
