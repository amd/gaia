// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Wording for work a turn ran that GAIA could not copy for undo (#5225), in the step list's own words. */

import { stepsSummary, type ActivityRow } from '../components/AgentActivity';
import { isMessageKey } from '../i18n/registry';
import { plainTranslator, tEn, type Translate } from '../i18n/useT';
import type { UntrackedWork } from '../types/changes';
import { bareToolName } from './agentActivity.core';

/** Recorded kinds that aren't the step list's name for the tool. */
const TOOL_OF_KIND: Record<string, string> = {
    shell: 'run_shell_command',
    late_write: 'write_file',
    run_skill_tool: 'skill_tool',
};

const SKILL_TOOL = /^[\w.-]+\/[\w.-]+$/;
const MAX_LABEL = 120;

function truncate(text: string): string {
    const flat = text.replace(/\s+/g, ' ').trim();
    return flat.length > MAX_LABEL ? `${flat.slice(0, MAX_LABEL - 1).trimEnd()}…` : flat;
}

export interface UntrackedEntry {
    /** The entry's description, cut to one short line; '' when it has none. */
    label: string;
    /** Its full text, for a tooltip. */
    detail: string;
    count: number;
}

export interface UntrackedGroup {
    tool: string;
    /** "Ran 7 commands", or "Ran 1 command: npm test" for one entry. */
    title: string;
    count: number;
    /** Distinct entries, identical ones counted once. */
    entries: UntrackedEntry[];
}

/** Chats saved before a skill call was one entry hold two: "python" naming the tool, then "run_skill_tool". */
function oneEntryPerCall(list: UntrackedWork[]): UntrackedWork[] {
    const named = list.map((u) => (u.kind === 'python' && SKILL_TOOL.test(u.detail) ? { ...u, kind: u.detail, detail: '' } : u));
    const skillNamed = named.some((u) => u.kind.includes('/'));
    return named
        .filter((u) => u.kind !== 'run_skill_tool' || !skillNamed)
        .map((u) => (u.detail === `Changes made by ${u.kind} are outside file undo.` ? { ...u, detail: '' } : u));
}

/** The step list's name for the tool; one without words of its own gets a plain phrase, never its internal name. */
function wordedTool(kind: string): string {
    const tool = TOOL_OF_KIND[kind] ?? kind;
    if (isMessageKey(`tool.${bareToolName(tool)}.done`)) return tool;
    return tool.includes('/') ? 'skill_tool' : 'other_tool';
}

function rowOf(u: UntrackedWork, id: number): ActivityRow {
    const row = { id, type: 'tool' as const, label: '', active: false, success: true, timestamp: 0, uncertain: !!u.uncertain };
    if (u.kind !== 'mcp') return { ...row, tool: wordedTool(u.kind) };
    const server = u.detail.split(': ')[0];
    return server ? { ...row, tool: 'mcp_call', mcpServerLabel: server } : { ...row, tool: 'other_tool' };
}

function summary(list: UntrackedWork[], t: Translate, maxKinds?: number): string {
    return stepsSummary(list.map(rowOf), t, false, maxKinds);
}

/** What nothing can bring back is named first, so a long list never folds it into "and 2 more". */
const GONE_FOR_GOOD = ['forget_everything', 'forget'];
const goneFirst = (list: UntrackedWork[]) => [
    ...GONE_FOR_GOOD.flatMap((kind) => list.filter((u) => u.kind === kind)),
    ...list.filter((u) => !GONE_FOR_GOOD.includes(u.kind)),
];

/** Where the person can still change it: only for work that has such a place. */
const WAYS_BACK = [
    { say: 'untracked.back.memory', kinds: ['remember', 'update_memory'] },
    { say: 'untracked.back.automations', kinds: ['create_automation', 'edit_automation', 'pause_automation', 'resume_automation'] },
] as const;

/** Untracked work by what it did, in the order it ran, identical entries merged. */
export function groupUntracked(list: UntrackedWork[], t: Translate = tEn): UntrackedGroup[] {
    const groups = new Map<string, UntrackedWork[]>();
    for (const u of oneEntryPerCall(list)) {
        const key = summary([u], t);
        groups.set(key, [...(groups.get(key) ?? []), u]);
    }
    return [...groups.values()].map((works) => {
        const entries = new Map<string, UntrackedEntry>();
        for (const u of works) {
            // The connector is already in the title.
            const detail = (u.kind === 'mcp' ? u.detail.split(': ').slice(1).join(': ').replace(/_/g, ' ') : u.detail).trim();
            const entry = entries.get(detail);
            if (entry) entry.count += 1;
            else entries.set(detail, { label: truncate(detail), detail, count: 1 });
        }
        const distinct = [...entries.values()];
        const title = summary(works, t);
        const only = distinct.length === 1 ? distinct[0].label : '';
        return {
            tool: rowOf(works[0], 0).tool!, count: works.length, entries: distinct,
            title: only ? t.bare('live.toolAction', { action: title, detail: only }) : title,
        };
    });
}

/** "Saved a draft in your mailbox", "Ran 2 commands, clicked on page". */
export function describeUntracked(list: UntrackedWork[], t: Translate = tEn, maxKinds?: number): string {
    return summary(goneFirst(oneEntryPerCall(list)), t, maxKinds);
}

/** "Undo doesn't cover this: …", the whole line written once per language. */
export function untrackedChip(list: UntrackedWork[], t: Translate = tEn): string {
    return t.compose((say, code) => say('untracked.chip', { work: describeUntracked(list, plainTranslator(code)) }));
}

/** The warning under a turn, or (`inChat`) under a whole chat: all the work GAIA could not copy, and what can still be changed. */
export function untrackedWarning(
    list: UntrackedWork[],
    { inChat = false }: { inChat?: boolean } = {},
    t: Translate = tEn,
): string {
    return t.compose((say, code) => [
        say(inChat ? 'untracked.warningChat' : 'untracked.warning', { work: describeUntracked(list, plainTranslator(code), Infinity) }),
        ...WAYS_BACK.filter(({ kinds }) => list.some((u) => (kinds as readonly string[]).includes(u.kind))).map((way) => say(way.say, {
            memory: say('mem.title'), settings: say('settings.title'), abilities: say('settings.group.abilities'),
            automations: say('settings.section.automations'),
        })),
    ].join(' '));
}
