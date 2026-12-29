// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName } from '../utils/calendarApproval.core';
import type { WorkDesk } from '../types/api.gen';
import { chatDraftKey } from '../utils/savedDraft';
import { isPlaceholderTitle } from '../utils/sessionTitle';
import { byAgenda, taskTiming, type TimedTask } from './taskModel';
import { proposedGroups } from './groups';
import {
    sourceGone,
    changedLinks, searchableProject, chatActivity, chatFileLabel, chatTag, completedKey, DAY, distinguish, engineeringPrint, filePrint, folderOf, iconPrint, readyFile, sourceKey, stamp, titleOf, topic, watchState,
    type Activity, type Print, type Sources, type Suggestion,
} from './workModel';

export const canRepeat = (print: Print) =>
    ['invoice', 'deck', 'code', 'travel', 'family', 'ski', 'climb', 'inbox-triage', 'product'].includes(print);

// A website and a code review are both coding work but doing one of
// each is no evidence for a weekly code review.
function routine(print: Print, title: string) {
    if (print !== 'code') return print;
    const task = engineeringPrint(title);
    return task === 'patch' ? print : task;
}

// Look at local calendar dates. A week containing a clock change is not
// necessarily 168 hours long.
function dayStartWeeksAgo(today: Date, weeks: number) {
    const earlier = new Date(today);
    earlier.setDate(earlier.getDate() - 7 * weeks);
    return earlier.setHours(0, 0, 0, 0);
}

interface Pair { last?: Suggestion; earlier?: string }

/** Dismissing "on your plan" must not hide the same task on the day it is due, or once it is late. */
const taskKey = ({ task, late, todayDue }: TimedTask) =>
    ['task', task.id, task.updated, ...(late ? ['late'] : todayDue ? ['today'] : [])].join(':');

/** Ranking is explainable, bounded and local. No file or message reads, even
 * for large accounts. No automatic return is allowed to preempt a real ask. */
export function suggestions(
    index: Sources, desk: WorkDesk, activity: Activity, now: number, surface: 'home' | 'project' = 'home',
): Suggestion[] {
    if (desk.mode !== 'personal') return [];
    const hidden = new Set(desk.dismissed);
    const completed = (kind: 'project' | 'document' | 'chat', id: string) =>
        hidden.size > 0 && hidden.has(completedKey({ kind, id }, index) ?? '');
    const away = new Set<string>();
    const inherited = new Set<string>();
    const attached = new Set<string>();
    const active = new Set<string>();
    const watching = new Set<string>();
    type Visit = { id: string; at: number; sameWeekday: boolean };
    const habits = new Map<string, { print: Print; visits: Map<string, Visit> }>();
    const today = new Date(now);
    const midnight = dayStartWeeksAgo(today, 0);
    const lastWeek = dayStartWeeksAgo(today, 1);
    const priorWeek = dayStartWeeksAgo(today, 2);
    const cutoff = dayStartWeeksAgo(today, 3);
    const handled = new Set<string>();
    const pairs = new Map<string, Pair | null>();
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
    const hiddenFile = (id: string) => index.library !== 'ready' || !index.publicFiles.has(id);
    const hiddenProjects = new Set<string>();
    for (const p of index.projects.values()) if (!searchableProject(p, index)) hiddenProjects.add(p.id);
    for (const watch of desk.watches) {
        const gone = sourceGone(watch, index);
        if ((watch.kind === 'document' && hiddenFile(watch.id) && !gone) ||
            (watch.kind === 'project' && hiddenProjects.has(watch.id))) {
            if (watch.shelved && !watch.paused) away.add(sourceKey(watch));
            continue;
        }
        const state = watchState(watch, index, now);
        if (state === 'due' || state === 'changed') {
            // The note is the reminder once its chat or file is gone.
            const title = titleOf(watch, index) ?? (gone ? watch.note : undefined);
            if (title === undefined) continue;
            const changes = changedLinks(watch, index);
            const link = changes[0];
            const project = watch.kind === 'project' ? index.projects.get(watch.id) : undefined;
            if (watch.kind === 'chat' && activity.awaiting[watch.id]) continue;
            for (const source of changes) watching.add(sourceKey(source));
            const detail = [watch.kind !== 'chat' && distinguish(watch, index), (link && titleOf(link, index)) || (!gone && watch.note) || project?.next_step]
                .filter(Boolean).join(' · ');
            const key = sourceKey(watch);
            watching.add(key);
            offer({ kind: 'watch', id: key, key: 'watch:' + key, reason: state,
                title, detail, print: watch.kind === 'document' && !gone ? filePrint(index.docs.get(watch.id)!)
                    : topic(title, watch.kind === 'chat' ? index.chats.get(watch.id)?.icon : undefined),
                count: changes.length, rank: 112, at: watch.due ?? now });
        } else if (watch.shelved && !watch.paused && state !== 'missing') away.add(sourceKey(watch));
    }

    // Offer a single agenda item. A watch, private link, archived project or
    // a project set aside also applies to its tasks. Dismissing the project's
    // own card doesn't: a deadline has to be dismissed by itself.
    let nextTask: TimedTask | undefined;
    for (const task of desk.tasks ?? []) {
        if (task.status === 'done') continue;
        const p = index.projects.get(task.project_id);
        const key = 'project:' + task.project_id;
        if (!p || p.archived || hiddenProjects.has(p.id) || away.has(key) || watching.has(key)) continue;
        const item = taskTiming(task, now);
        if (hidden.has(taskKey(item))) continue;
        if (item.group <= 2 && (!nextTask || byAgenda(item, nextTask) < 0)) nextTask = item;
    }
    for (const p of index.projects.values()) {
        const key = 'project:' + p.id;
        const shelved = p.archived || away.has(key);
        for (const link of p.links) {
            if (shelved) inherited.add(sourceKey(link));
            else active.add(sourceKey(link));
            if (link.kind === 'document') attached.add(link.id);
        }
        if (shelved || watching.has(key) || hiddenProjects.has(p.id)) continue;
        if (nextTask?.task.project_id === p.id) {
            const { task, late, todayDue } = nextTask;
            offer({ key: taskKey(nextTask), kind: 'project', id: p.id, title: task.title,
                detail: p.name, taskId: task.id, print: topic(task.title + ' ' + p.name), reason: 'task', at: now, rank: 100,
                agenda: late ? 'late' : todayDue ? 'today' : 'plan', deadline: task.due_at ?? undefined });
            continue;
        }
        if (completed('project', p.id) || (now - p.updated > 45 * DAY && !p.next_step)) continue;
        offer({ key, kind: 'project', id: p.id, title: p.name, print: topic(p.name),
            reason: p.next_step ? 'next' : 'continueProject', detail: p.next_step,
            count: p.links.length, at: p.updated, rank: p.next_step ? 79 : 52 });
    }
    // A second active project can lift a project-wide snooze. It cannot
    // override a reminder the user set directly on a chat or document.
    for (const key of inherited) if (!active.has(key)) away.add(key);

    // A chat can need attention even if its file is put away. Resolve
    // labels only after *all* watches and projects have been considered.
    function chatLabel(id: string) {
        const label = index.chatLabels.get(id);
        if (!label) return;
        const key = 'document:' + label.file;
        if (!away.has(key) && !hidden.has(key) && !completed('document', label.file)) return chatFileLabel(id, index);
    }
    for (const item of ideas) {
        if (item.kind !== 'watch' || !item.id.startsWith('chat:')) continue;
        const id = item.id.slice('chat:'.length);
        item.detail = [chatLabel(id) ?? chatTag(id, index), item.detail].filter(Boolean).join(' · ');
    }

    for (const s of index.chats.values()) {
        const key = 'chat:' + s.id;
        // Dismissing one result must not hide the next.
        const result = 'result:' + s.id + ':' + s.message_count;
        const input = !!activity.awaiting[s.id];
        const draft = activity.drafts.has(chatDraftKey(s.id));
        if (!input && !draft && !s.message_count && !activity.busy.has(s.id)) continue;
        const at = chatActivity(s, activity, now);
        const age = now - at;
        // Today's public work can retire a routine even if it already
        // belongs to a project, reminder or a card the user dismissed.
        const todayWork = surface === 'home' && at >= midnight && age >= 0 && s.message_count > 0;
        const current = todayWork ? topic(s.title) : undefined;
        if (current) {
            const task = canRepeat(current) && routine(current, s.title);
            if (task) handled.add(task);
            if (index.repeatedTitles.has(s.id)) pairs.set(s.title.trim().toLowerCase(), null);
        }
        if (!input && (away.has(key) || watching.has(key))) continue;
        const busy = activity.busy.has(s.id);
        // A read flag stays with the conversation. It shouldn't label a
        // result new forever or crowd a current project off the first page.
        const fresh = at >= cutoff;
        const reason = input ? 'input' : busy ? 'running' : draft ? 'draft' :
            fresh && s.unread && s.last_run_status === 'failed' ? 'failed' :
            fresh && s.unread && s.last_run_status === 'done' ? 'finished' : s.pinned ? 'pinned' : 'resume';
        if ((reason === 'resume' || reason === 'pinned') && (completed('chat', s.id) || hidden.has(result))) continue;
        if (reason === 'resume' && (!fresh || active.has(key))) continue;
        if (reason === 'draft' && !s.pinned && age > 56 * DAY) continue;
        // A generic work icon can decorate a chat but cannot prove a launch.
        const subject = current ?? topic(s.title);
        const print = subject === 'conversation' ? iconPrint(s.icon) : subject;
        const task = canRepeat(subject) && routine(subject, s.title);
        const eligible = surface === 'home' && !hidden.has(key) && at < midnight && s.message_count > 0;
        if (eligible && task && reason === 'resume') {
            // Only one public example per local date.
            const date = new Date(at);
            const day = date.toDateString();
            let habit = habits.get(task);
            if (!habit) {
                habit = { print, visits: new Map() };
                habits.set(task, habit);
            }
            const latest = habit.visits.get(day);
            if (!latest || at > latest.at) {
                habit.visits.set(day, { id: s.id, at, sameWeekday: date.getDay() === today.getDay() });
            }
        }
        const draftRank = s.pinned ? 91 : 91 - 2 * Math.max(0, age / DAY - 21);
        const rank = { input: 145, running: 63, draft: draftRank, failed: 88, finished: 83, pinned: 48, resume: 35 }[reason];
        const idea: Suggestion = { key: reason === 'finished' || reason === 'failed' ? result : key, kind: 'chat', id: s.id, title: s.title, print, reason, at, rank, detail: chatLabel(s.id) };
        offer(idea);

        // A real pair of dates can be useful even when GAIA doesn't know
        // the subject. Never write a prompt or guess which customer it is.
        if (!eligible || task || at < priorWeek || !index.repeatedTitles.has(s.id) || isPlaceholderTitle(s.title)) continue;
        const title = s.title.trim().toLowerCase();
        if (title.length < 12 || title.split(/\s+/).filter(word => /\p{L}/u.test(word)).length < 2) continue;
        const pair = pairs.get(title);
        if (pair === null) continue;
        const day = new Date(at).setHours(0, 0, 0, 0);
        if (reason !== 'resume' || s.document_ids?.length) pairs.set(title, null);
        else if (day === lastWeek && !pair?.last) pairs.set(title, { ...pair, last: idea });
        else if (day === priorWeek && !pair?.earlier) pairs.set(title, { ...pair, earlier: s.id });
        else pairs.set(title, null);
    }

    for (const pair of pairs.values()) {
        if (!pair?.last || !pair.earlier) continue;
        const { last, earlier } = pair;
        offer({ ...last, previous: [last.id, earlier], weekly: true, rank: 71 });
    }

    for (const [id, doc] of index.docs) {
        const key = 'document:' + id;
        if (hiddenFile(id) || !readyFile(doc) || away.has(key) || watching.has(key)) continue;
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
    for (const [task, { print, visits }] of habits) {
        if (visits.size < 2 || handled.has(task) || hidden.has('repeat:' + print)) continue;
        const days = [...visits.values()];
        const matching = days.filter(v => v.sameWeekday);
        const weekly = matching.length >= 2;
        const previous = weekly ? matching : days;
        const count = previous.length;
        const recent = previous.sort((a, b) => b.at - a.at).slice(0, 2).map(v => v.id);
        // Legacy repeat:code dismissals apply to the whole family. A new
        // review dismissal must leave other software routines available.
        const key = task === 'code' ? 'repeat:review' : 'repeat:' + task;
        offer({ key, kind: 'repeat', id: task, title: '', count, print, weekly,
            reason: 'repeat', at: now, rank: weekly ? 71 : Math.min(57, 44 + count), previous: recent });
    }
    if (ideas.some(s => s.kind === 'document' || s.kind === 'group')) {
        const labels = index.folders;
        for (const s of ideas) {
            if ((s.kind === 'document' || s.kind === 'group') && labels.has(s.id)) s.detail = labels.get(s.id);
        }
    }
    if (surface === 'project') return ideas;

    // Two past Fridays and the suggestion they explain should only take
    // one slot. A dismissal or a rank cutoff keeps the original chats.
    const grouped = new Set<string>();
    for (const s of ideas) if (s.weekly) s.previous?.forEach(id => grouped.add(id));
    // Make space for a different task in the first three places. Only
    // ordinary continuations can wait. Keep their relative order afterward.
    const seen = new Set<string>();
    const first: Suggestion[] = [];
    const others: Suggestion[] = [];
    for (const s of ideas) {
        if (s.reason === 'resume' && !s.weekly && grouped.has(s.id)) continue;
        if (first.length < 3) {
            const task = s.kind === 'repeat' ? s.id : routine(s.print, s.title);
            if (s.reason !== 'resume' || !task || !canRepeat(s.print) || !seen.has(task)) {
                first.push(s);
                if (task) seen.add(task);
                continue;
            }
        }
        others.push(s);
    }
    return first.concat(others);
}
