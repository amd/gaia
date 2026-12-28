// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName } from '../utils/calendarApproval.core';
import type { WorkDesk } from '../types/api.gen';
import { chatDraftKey } from '../utils/savedDraft';
import { proposedGroups } from './groups';
import {
    changedLinks, completedKey, DAY, distinguish, folderOf, readyFile, sourceKey, stamp, titleOf, topic, watchState,
    type Activity, type Print, type Sources, type Suggestion,
} from './workModel';

function filePrint(doc: { filename: string; filepath: string }): Print {
    const subject = topic(doc.filename);
    if (subject !== 'document-brief' && subject !== 'conversation') return subject;
    // A generic May.pdf can be an invoice when its folder says so. Don't
    // infer from arbitrary ancestors such as a user's home directory.
    const parts = doc.filepath.split(/[\\/]/);
    const folder = parts[parts.length - 2];
    const context = folder && topic(folder);
    return context && context !== 'conversation' ? context : subject;
}

export const canRepeat = (print: Print) =>
    ['invoice', 'deck', 'code', 'travel', 'family', 'ski', 'climb', 'inbox-triage', 'product'].includes(print);

/** Ranking is explainable, bounded and local. No file or message reads, even
 * for large accounts. No automatic return is allowed to preempt a real ask. */
export function suggestions(index: Sources, desk: WorkDesk, activity: Activity, now: number): Suggestion[] {
    if (desk.mode !== 'personal') return [];
    const hidden = new Set(desk.dismissed);
    const completed = (kind: 'project' | 'document' | 'chat', id: string) =>
        hidden.size > 0 && hidden.has(completedKey({ kind, id }, index) ?? '');
    const away = new Set<string>();
    const inherited = new Set<string>();
    const attached = new Set<string>();
    const active = new Set<string>();
    const watching = new Set<string>();
    const habits = new Map<Print, { days: Set<string>; weekly: number }>();
    const today = new Date(now);
    const groups = new Map(proposedGroups(desk, index, now, true).map((g) => [g.id, g]));
    const recent = new Map<string, number>();
    desk.choices.slice(0, 20).forEach((key, i) => recent.set(key, (recent.get(key) ?? 0) + (i < 6 ? 3 : 1)));

    // Keep just the next few deals, independent of the total number of sessions.
    const ideas: Suggestion[] = [];
    function offer(item: Suggestion) {
        if (hidden.has(item.key) && !['input', 'changed', 'due'].includes(item.reason)) return;
        const age = Math.max(0, now - item.at);
        const rank = item.rank + Math.min(8, recent.get(item.print) ?? 0) + Math.max(0, 10 - age / DAY);
        if (ideas.length >= 30 && rank < ideas[29].rank) return;
        item.rank = rank;
        const before = ideas.findIndex((x) => rank > x.rank || (rank === x.rank && item.at > x.at));
        if (before === -1) ideas.push(item);
        else ideas.splice(before, 0, item);
        if (ideas.length > 30) ideas.pop();
    }

    // A later privacy change also applies to saved follow-ups and projects.
    // Unknown files are ineligible until both the library and owner list arrive.
    const hiddenFile = (id: string) => !index.publicFiles.has(id);
    const hiddenProjects = new Set<string>();
    for (const p of index.projects.values()) {
        if (p.links.some(l => l.kind === 'document' ? hiddenFile(l.id) : !index.chats.has(l.id))) hiddenProjects.add(p.id);
    }
    for (const watch of desk.watches) {
        if ((watch.kind === 'document' && hiddenFile(watch.id)) ||
            (watch.kind === 'project' && hiddenProjects.has(watch.id))) {
            if (watch.shelved && !watch.paused) away.add(sourceKey(watch));
            continue;
        }
        const state = watchState(watch, index, now);
        if (state === 'due' || state === 'changed') {
            const title = titleOf(watch, index);
            if (!title) continue;
            const changes = changedLinks(watch, index);
            const link = changes[0];
            const project = watch.kind === 'project' ? index.projects.get(watch.id) : undefined;
            if (watch.kind === 'chat' && activity.awaiting[watch.id]) continue;
            for (const source of changes) watching.add(sourceKey(source));
            const detail = [distinguish(watch, index), (link && titleOf(link, index)) || watch.note || project?.next_step]
                .filter(Boolean).join(' · ');
            const key = sourceKey(watch);
            watching.add(key);
            offer({ kind: 'watch', id: key, key: 'watch:' + key, reason: state,
                title, detail, print: watch.kind === 'document' ? filePrint(index.docs.get(watch.id)!)
                    : topic(title, watch.kind === 'chat' ? index.chats.get(watch.id)?.icon : undefined),
                count: changes.length, rank: 112, at: watch.due ?? now });
        } else if (watch.shelved && !watch.paused && state !== 'missing') away.add(sourceKey(watch));
    }

    for (const p of index.projects.values()) {
        const key = 'project:' + p.id;
        const shelved = p.archived || away.has(key);
        for (const link of p.links) {
            if (shelved) inherited.add(sourceKey(link));
            else active.add(sourceKey(link));
            if (link.kind === 'document') attached.add(link.id);
        }
        if (shelved || watching.has(key) || hiddenProjects.has(p.id) || completed('project', p.id)) continue;
        if (now - p.updated > 45 * DAY && !p.next_step) continue;
        offer({ key, kind: 'project', id: p.id, title: p.name, print: topic(p.name),
            reason: p.next_step ? 'next' : 'continueProject', detail: p.next_step,
            count: p.links.length, at: p.updated, rank: p.next_step ? 79 : 52 });
    }
    // A second active project can lift a project-wide snooze. It cannot
    // override a reminder the user set directly on a chat or document.
    for (const key of inherited) if (!active.has(key)) away.add(key);

    for (const s of index.chats.values()) {
        const key = 'chat:' + s.id;
        const input = !!activity.awaiting[s.id];
        if (!input && (away.has(key) || watching.has(key))) continue;
        const draft = activity.drafts.has(chatDraftKey(s.id));
        if (!input && !draft && !s.message_count && !activity.busy.has(s.id)) continue;
        const at = stamp(s.updated_at);
        const age = now - at;
        const busy = activity.busy.has(s.id);
        const reason = input ? 'input' : busy ? 'running' : draft ? 'draft' :
            s.unread && s.last_run_status === 'failed' ? 'failed' :
            s.unread && s.last_run_status === 'done' ? 'finished' : s.pinned ? 'pinned' : 'resume';
        if ((reason === 'resume' || reason === 'pinned') && completed('chat', s.id)) continue;
        const print = topic(s.title, s.icon);
        if (!hidden.has(key) && age >= 0 && age < 56 * DAY && s.message_count > 0 && canRepeat(print)) {
            // A hundred threads on one afternoon do not make a weekly routine.
            const date = new Date(at);
            const day = date.toDateString();
            let habit = habits.get(print);
            if (!habit) {
                habit = { days: new Set<string>(), weekly: 0 };
                habits.set(print, habit);
            }
            if (!habit.days.has(day) && date.getDay() === today.getDay() && day !== today.toDateString()) habit.weekly++;
            habit.days.add(day);
        }
        if (reason === 'resume' && age > 21 * DAY) continue;
        if (reason === 'resume' && active.has(key)) continue;
        const rank = { input: 145, running: 63, draft: 91, failed: 88, finished: 83, pinned: 48, resume: 35 }[reason];
        offer({ key, kind: 'chat', id: s.id, title: s.title, print, reason, at, rank });
    }

    for (const [id, doc] of index.docs) {
        const key = 'document:' + id;
        if (!index.publicFiles.has(id) || !readyFile(doc) || away.has(key) || watching.has(key)) continue;
        if (completed('document', id)) continue;
        const at = stamp(doc.last_accessed_at || doc.indexed_at);
        const group = groups.get(id);
        if (group && now - group.at <= 60 * DAY) {
            offer({ key: 'group:' + id, kind: 'group', id, title: visibleName(doc.filename), count: group.count,
                print: filePrint(doc), reason: 'group', at: group.at, rank: 65 });
        } else if (now - at < 30 * DAY && !attached.has(id)) {
            offer({ key, kind: 'document', id, title: visibleName(doc.filename), print: filePrint(doc),
                reason: 'file', at, rank: 40, detail: folderOf(doc.filepath) });
        }
    }
    for (const [print, habit] of habits) {
        if (habit.days.size < 2 || habit.days.has(today.toDateString())) continue;
        const weekly = habit.weekly >= 2;
        const count = weekly ? habit.weekly : habit.days.size;
        offer({ key: 'repeat:' + print, kind: 'repeat', id: print, title: '', count, print, weekly,
            reason: 'repeat', at: now, rank: weekly ? 71 : Math.min(57, 44 + count) });
    }
    if (ideas.some(s => s.kind === 'document' || s.kind === 'group')) {
        const labels = index.folders;
        for (const s of ideas) {
            if ((s.kind === 'document' || s.kind === 'group') && labels.has(s.id)) s.detail = labels.get(s.id);
        }
    }
    return ideas;
}
