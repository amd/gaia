// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Document } from '../types';
import type { WorkDesk, WorkLink, WorkProject } from '../types/api.gen';
import { linkKey, readyFile, sourceKey, stamp, watchState, type Sources } from './workModel';

/** Group by exact document identity. Use the same rules for the cards and
 * editor. The home screen counts matches without copying every chat link. */
export function proposedGroups(desk: WorkDesk, index: Sources, now: number, preview = false) {
    const used = new Set<string>(desk.dismissed);
    for (const p of desk.projects) for (const link of p.links) used.add(sourceKey(link));
    for (const w of desk.watches) {
        if (w.shelved && ['later', 'watching', 'checking', 'unchecked'].includes(watchState(w, index, now))) used.add(sourceKey(w));
    }
    const groups = new Map<string, { id: string; links: WorkLink[]; count: number; at: number }>();
    for (const s of index.chats.values()) {
        if (used.has('chat:' + s.id) || !s.message_count || !s.document_ids?.length) continue;
        for (const id of new Set(s.document_ids)) {
            if (!index.publicFiles.has(id) || used.has('document:' + id) || used.has('group:' + id)) continue;
            const file = index.docs.get(id);
            if (!file || !readyFile(file)) continue;
            let group = groups.get(id);
            if (!group) {
                group = { id, links: [], at: 0, count: 0 };
                groups.set(id, group);
            }
            group.at = Math.max(group.at, stamp(s.updated_at));
            group.count++;
            if (!preview && group.links.length < 499) group.links.push({ id: s.id, kind: 'chat', message_id: null });
        }
    }
    return [...groups.values()].filter((g) => g.count > 1).sort((a, b) => b.at - a.at || b.count - a.count);
}

export function shelvedProjects(desk: WorkDesk, index: Sources, now: number) {
    const ids = new Set<string>();
    for (const w of desk.watches) {
        if (w.kind !== 'project' || !w.shelved) continue;
        if (['later', 'watching', 'checking', 'unchecked'].includes(watchState(w, index, now))) ids.add(w.id);
    }
    return ids;
}

/** A private chat's file would hide the whole project from Tasks, search and Home. */
export function offerFile(doc: Document, index: Sources) {
    return (index.lastPublic ?? index.publicFiles).has(doc.id);
}

export function sourceChoices(index: Sources, links: WorkLink[]) {
    const selected = new Set(links.map(linkKey));
    const options = [...index.chats.values()].map((chat) => ({
        link: { id: chat.id, kind: 'chat', message_id: null } as WorkLink, at: stamp(chat.updated_at),
    }));
    for (const doc of index.docs.values()) if (offerFile(doc, index)) options.push({
        link: { id: doc.id, kind: 'document', message_id: null }, at: stamp(doc.last_accessed_at || doc.indexed_at),
    });
    return options.filter((item) => !selected.has(linkKey(item.link)))
        .sort((a, b) => b.at - a.at).map((item) => item.link);
}

export function counts(project: WorkProject) {
    const chats = new Set(project.links.filter((l) => l.kind === 'chat').map((l) => l.id)).size;
    return { chats, files: project.links.filter((l) => l.kind === 'document').length };
}
