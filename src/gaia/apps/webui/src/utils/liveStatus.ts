// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { enMessages } from '../i18n/locales/en';
import { isMessageKey, ref, stripIsolates, type MessageKey, type MessageRef, type Param } from '../i18n/registry';
import type { Translate } from '../i18n/translator';
import { placeInLine } from './chatAlerts.core';

let toolActions: Map<string, MessageKey> | null = null;
let toolActionKeys: MessageKey[] | null = null;

// Two tools may share their English words and have distinct translations.
function allToolActionKeys(): MessageKey[] {
    return toolActionKeys ??= (Object.keys(enMessages) as MessageKey[]).filter((key) =>
        /^tool\..+\.active$/.test(key) && !enMessages[key].includes('{'));
}

/** A narration can name several tools. Without a tool ID the first matching label wins. */
export const TOOL_ACTION_ALIASES = new Map<MessageKey, string>([
    ['tool.search_web.active', 'Searching the web'],
    ['tool.web_search.active', 'Searching the web'],
    ['tool.query_documents.active', 'Searching your documents'],
    ['tool.search_indexed_chunks.active', 'Searching your documents'],
]);

function toolActionMap(): Map<string, MessageKey> {
    if (!toolActions) {
        toolActions = new Map();
        for (const [key, english] of TOOL_ACTION_ALIASES) {
            if (!toolActions.has(english)) toolActions.set(english, key);
        }
        for (const key of allToolActionKeys()) {
            const english = enMessages[key];
            if (!toolActions.has(english)) toolActions.set(english, key);
        }
    }
    return toolActions;
}

/** The tool label a backend narration opens with ("Writing file"), from its English. */
function toolAction(text: string, tool?: string): MessageKey | undefined {
    const key = `tool.${tool}.active` as MessageKey;
    if (tool && TOOL_ACTION_ALIASES.get(key) === text) return key;
    return toolActionMap().get(text);
}

/** A localized "action: detail" row as [action, detail]; null for any other line, even one with a colon. */
export function splitToolAction(t: Translate, line: string): [string, string] | null {
    const m = /^(.+?): (.+)$/s.exec(line);
    if (!m) return null;
    const action = stripIsolates(m[1]);
    for (const key of allToolActionKeys()) {
        // A finished row opens with the past tense ("Deleted from memory").
        const done = key.replace(/\.active$/, '.done') as MessageKey;
        if (stripIsolates(t(key)) === action || (done in enMessages && stripIsolates(t(done)) === action)) {
            return [m[1], m[2]];
        }
    }
    return null;
}

/** "Writing file: notes.txt" in each language; a narration GAIA has no label for stays as sent. */
function narrationParam(narration: string): Param {
    // A line carries no mark of who wrote it, so a name with spaces is not taken for GAIA's.
    const whole = toolAction(narration) ?? commandTitleRef(narration, true);
    if (whole) return typeof whole === 'string' ? ref(whole) : whole;
    const m = /^(.+?): (.+)$/s.exec(narration);
    const key = m ? toolAction(m[1]) : undefined;
    return m && key ? ref('live.toolAction', { action: ref(key), detail: m[2] }) : narration;
}

/** A tool row's narration in the chosen language, its detail kept once and as sent. */
export function localizeNarration(t: Translate, narration: string, tool?: string): string {
    const whole = toolAction(narration, tool);
    if (whole) return t(whole);
    const m = /^(.+?): (.+)$/s.exec(narration);
    const key = m ? toolAction(m[1], tool) : undefined;
    return m && key ? t.bare('live.toolAction', { action: t(key), detail: m[2] }) : narration;
}

interface CommandTitle {
    key: MessageKey;
    pattern: RegExp;
    names: string[];
}

let commandTitles: CommandTitle[] | null = null;

/** The `activity.cmd.*` English templates as patterns; fixed wording first, then the most specific. */
function commandTitleList(): CommandTitle[] {
    if (!commandTitles) {
        commandTitles = Object.entries(enMessages)
            .filter(([key]) => key.startsWith('activity.cmd.') && !key.startsWith('activity.cmd.more.'))
            .map(([key, english]) => {
                const names: string[] = [];
                const source = english.split(/(\{\w+\})/).map((part) => {
                    const name = /^\{(\w+)\}$/.exec(part)?.[1];
                    if (!name) return part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
                    names.push(name);
                    return '(.+?)';
                }).join('');
                return { key: key as MessageKey, pattern: new RegExp(`^${source}$`, 's'), names };
            })
            .sort((a, b) => a.names.length - b.names.length || b.pattern.source.length - a.pattern.source.length);
    }
    return commandTitles;
}

const MORE_STEPS = /^(.+) and (\d+) more steps?$/s;

/** Params GAIA fills with one word: a program, a git subcommand. */
const ONE_WORD_PARAMS = new Set(['program', 'sub']);

/**
 * A shell step's English title as a message, or null when it is not one of GAIA's.
 * `strict` also refuses a file or folder name with spaces, so "Reading the saved
 * chats", a model's own words, is not read as "Reading {target}".
 */
function commandTitleRef(title: string, strict = false): MessageRef | null {
    const more = MORE_STEPS.exec(title);
    if (more) {
        const first = commandTitleRef(more[1], strict);
        const n = Number(more[2]);
        // `.other` with a number: each language picks its own `.one` form.
        return first ? ref('activity.cmd.more.other', { title: first, n }) : null;
    }
    for (const { key, pattern, names } of commandTitleList()) {
        const m = pattern.exec(title);
        if (!m) continue;
        const params = Object.fromEntries(names.map((name, i) => [name, m[i + 1]]));
        const oneWord = (name: string) => ONE_WORD_PARAMS.has(name) || (strict && name === 'target');
        if (names.some((name) => oneWord(name) && /\s/.test(params[name]))) continue;
        return ref(key, params);
    }
    return null;
}

/**
 * "Listing files in src" in the chosen language, or once it ran (`done`) "Listed files in src";
 * null for a line that is no title of GAIA's.
 * Call it only for a title GAIA wrote: a model's "Reading the saved chats" fits "Reading {target}".
 */
export function localizeCommandTitle(t: Translate, title: string, done = false): string | null {
    const message = commandTitleRef(title);
    if (!message) return null;
    const said = done ? doneTitle(message) : message;
    return t(said.ref, said.params);
}

/** A title's past-tense form, `activity.cmdDone.*`, with the same params; "and 2 more steps" keeps its count. */
function doneTitle(message: MessageRef): MessageRef {
    const inner = message.params?.title;
    if (message.ref === 'activity.cmd.more.other' && inner && typeof inner === 'object') {
        return ref('activity.cmd.more.other', { ...message.params, title: doneTitle(inner as MessageRef) });
    }
    const key = message.ref.replace(/^activity\.cmd\./, 'activity.cmdDone.');
    if (!isMessageKey(key)) throw new Error(`liveStatus: ${message.ref} has no past-tense form ${key} in src/i18n/locales/en.ts.`);
    return ref(key, message.params);
}

/** Live status lines the backend and ChatView write in English, matched whole. */
const EXACT: Record<string, Parameters<Translate>[0]> = {
    'Thinking...': 'msg.thinking',
    'Reading your request': 'live.readingRequest',
    'Reading the prompt on the NPU': 'live.readingPromptNpu',
    'Going over what it found': 'live.readingResults',
    'Reading the tool results': 'live.readingResults',
    'Thinking it through': 'live.reasoning',
    'Reasoning': 'live.reasoning',
    'Checking whether this needs your OK…': 'live.autoChecking',
    'Reconnecting to the model server…': 'live.reconnectingServer',
    'Waiting for GAIA to start this answer…': 'live.waitingStart',
    'The model server stopped. GAIA is restarting it…': 'live.serverRestarting',
    'The model stopped working and is being loaded again. The request is then sent once more; this can take a few minutes.':
        'live.modelReloading',
    'Starting the model server…': 'live.serverStarting',
};

const SKILL_RELOAD_REASONS = new Map<string, Parameters<Translate>[0]>([
    ['its files could not be found', 'live.skillReloadMissing'],
    ['the current model does not offer the tools it needs', 'live.skillReloadModel'],
    ['the current settings do not permit it to load', 'live.skillReloadPermission'],
    ['it failed to load with the current settings', 'live.skillReloadFailed'],
]);

/** Why a chat has no context measurement, in the chosen language; an unknown reason stays as sent. */
export function localizeContextReason(t: Translate, reason: string): string {
    // Older sidecars described this per-turn result as a limitation of the whole agent.
    return reason === 'No context usage measurement was available for this turn.'
        || reason === "Not available yet: gaiacpp doesn't report what fills its context."
        ? t('ctx.nativeUnavailable')
        : reason;
}

const SPEED_REASONS = new Map<string, Parameters<Translate>[0]>([
    ['The reply was too short to time how fast it was written.', 'ctx.tooShortTitle'],
    ['Too few new tokens to give a reading speed; the rest came from the cache.', 'ctx.tooFewTitle'],
]);

/** Why a turn has no speed, in the chosen language, or undefined for a reason GAIA has no text for. */
export function knownSpeedReason(t: Translate, reason: string | undefined): string | undefined {
    const key = reason === undefined ? undefined : SPEED_REASONS.get(reason);
    return key && t(key);
}

/** Why a turn has no speed, in the chosen language; an unknown reason stays as sent. */
export function localizeSpeedReason(t: Translate, reason: string | undefined): string | undefined {
    return knownSpeedReason(t, reason) ?? reason;
}

/**
 * `label` in the chosen language when it is a status line GAIA knows; any other
 * line (a tool's progress, a retry notice) is shown as the backend wrote it.
 */
export function localizeLiveStatus(t: Translate, label: string): string {
    const key = EXACT[label];
    if (key) return t(key);
    const skill = /^Skill '([a-z0-9:-]+)' was not restored after settings changed: ([^.]+)\. Reload it if needed\.$/.exec(label);
    if (skill) {
        const reason = SKILL_RELOAD_REASONS.get(skill[2]);
        if (reason) return t(reason, { skill: skill[1] });
    }
    let m = /^(Full access|Accept edits|Auto mode|Workspace access) is on, so GAIA didn't ask first\. (.+)$/s.exec(label);
    if (m) {
        const key = m[1] === 'Full access' ? 'live.fullAccessAuto' : m[1] === 'Auto mode' ? 'live.autoModeAuto' : m[1] === 'Workspace access' ? 'live.workspaceAuto' : 'live.acceptEditsAuto';
        return t(key, { action: narrationParam(m[2]) });
    }
    m = /^(?:Thinking it through|Reasoning) — ([\d,]+) words? so far$/.exec(label);
    if (m) return m[1] === '1' ? t.plural('chat.reasoningWords', 1, { n: m[1] }) : t('live.reasoningWords', { n: m[1] });
    m = /^Connection lost\. Reconnecting \(attempt (\d+) of (\d+)\)…$/.exec(label);
    if (m) return t('live.reconnectingStream', { attempt: m[1], max: m[2] });
    // A model id has no spaces, so "Downloading the embedding model …" is not one of these.
    m = /^Loading (\S+) into memory$/.exec(label);
    if (m) return t('live.loadingModel', { model: m[1] });
    // `waitToSearch` in cpp/src/web_tools.cpp.
    m = /^DuckDuckGo is limiting searches\. Trying again in (\d+) s\.$/.exec(label);
    if (m) return t('live.searchLimited', { seconds: m[1] });
    m = /^DuckDuckGo refuses quick searches\. Searching in (\d+) s\.$/.exec(label);
    if (m) return t('live.searchSpaced', { seconds: m[1] });
    m = /^Reading page (\d+) of (\d+)…$/.exec(label);
    if (m) return t('live.readingPage', { page: m[1], total: m[2] });
    // `_queued_status_event` in _chat_helpers.py.
    m = /^Waiting for the GPU — (\d+)(?:st|nd|rd|th) in line$/.exec(label);
    if (m) return placeInLine(t, 'live.queued', Number(m[1]));
    m = /^Downloading the speech model, one time \(([\d.]+) GB\)$/.exec(label);
    if (m) return t('live.speechModelStart', { size: m[1] });
    m = /^Downloading the speech model, one time — (\d+)% of ([\d.]+) GB$/.exec(label);
    if (m) return t('live.speechModelPercent', { percent: m[1], size: m[2] });
    m = /^Downloading the speech model, one time — (\d+)% of ([\d.]+) GB, then ([\d.]+) GB for the NPU$/.exec(label);
    if (m) return t('live.speechModelPercentNpu', { percent: m[1], size: m[2], npu: m[3] });
    m = /^Downloading the speech model's NPU part \(([\d.]+) GB\), no progress shown$/.exec(label);
    if (m) return t('live.speechModelNpu', { size: m[1] });
    if (label === "Downloading the speech model's NPU part, no progress shown") return t('live.speechModelNpuNoSize');
    if (label === 'Loading the speech model') return t('live.speechModelLoading');
    m = /^Downloaded the speech model \(([\d.]+) GB\)$/.exec(label);
    if (m) return t('live.speechModelDone', { size: m[1] });
    // Lemonade's catalog doesn't always give a size.
    if (label === 'Downloading the speech model, one time') return t('live.speechModelStartNoSize');
    m = /^Downloading the speech model, one time — (\d+)%$/.exec(label);
    if (m) return t('live.speechModelPercentNoSize', { percent: m[1] });
    if (label === 'Downloaded the speech model') return t('live.speechModelDoneNoSize');
    m = /^Downloading (\S+)$/.exec(label);
    if (m) return t('live.downloadingModel', { model: m[1] });
    return label;
}
