// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { MessageKey } from '../i18n/registry';
import type { Translate } from '../i18n/useT';
import type { SettingsSection } from '../stores/chatStore';
import type { Message } from '../types';
import { cloudProviderName } from './contextPanel.core';
import { diskFullRef, localizeDiskFull } from './diskFull.core';
import { failureRecordId } from './streamErrors.core';

/** The relay names only refusals Lemonade reports inside a hosted model's stream. */
export const PROVIDER_FAILURES: readonly string[] = ['provider_model_missing', 'provider_refused', 'provider_rate_limited'];

/** The backend's note that it saved a problem report, in the app's language; null for any other text. */
function savedReportText(t: Translate, text: string): string | null {
    const id = failureRecordId(text);
    return id && text === `A problem report for this was saved on this PC as ${id}; nothing was sent anywhere.`
        ? t('chatError.savedReport', { id }) : null;
}

/** Keep any work already done and the local report after the provider's explanation. */
export function providerFailureText(t: Translate, message: Message): string | null {
    const { failure, content, stats } = message;
    if (!message.failed || !failure || !PROVIDER_FAILURES.includes(failure) || !stats?.model) return null;
    const id = stats.model;
    const dot = id.indexOf('.');
    const provider = dot > 0 ? cloudProviderName(id.slice(0, dot)) : t.bare('server.cut.cloudName');
    const key = failure === 'provider_model_missing' ? 'failedTurn.providerMissing'
        : failure === 'provider_refused' ? 'failedTurn.providerRefused' : 'failedTurn.providerRate';
    const text = t(key, { provider, model: id.slice(dot + 1) });
    const tail = content.split('\n\n').slice(1);
    const report = tail.length ? savedReportText(t, tail[tail.length - 1]) : null;
    if (report) tail[tail.length - 1] = report;
    return [text, ...tail].join('\n\n');
}

/** What a failed turn's card is headed with. */
export type FailedTurnKind = 'modelUnavailable' | 'modelLoad' | 'context' | 'memoryDamaged' | 'unknown';

export interface FailedTurn {
    kind: FailedTurnKind;
    /** The saved text is a server error, not a sentence for the user: it goes under Details. */
    raw: boolean;
    /** Settings tabs the fix lives on, each offered as a button. */
    sections: SettingsSection[];
    /** The setting on a tab the text names, so its button lands there rather than at the top. */
    targets: Partial<Record<SettingsSection, string>>;
}

/** Settings the server's remedies name by their label, and where each one lives in the app. */
const NAMED_SETTINGS: Array<{ re: RegExp; section: SettingsSection; target: string }> = [
    { re: /Settings\s*(?:>|›|→)\s*Advanced\s*(?:>|›|→)\s*Custom model ID/i, section: 'advanced', target: '[data-settings-target="custom-model"]' },
];

const START_PREFIX = 'Failed to start the query run:';
const RAW_RE = /^(?:[A-Za-z_.]*(?:Error|Exception):|Failed to (?:preload|load|auto-download)\b)|Traceback \(most recent/;
const RAW_MAX_CHARS = 1500;
// A remedy written for a terminal never reads as the answer in the app.
const COMMAND_RE = /\brun:\s|re-run your|`gaia [a-z]/i;

const MODEL_UNAVAILABLE_RE = /no model called|doesn't list (?:it|this model)|must include the .?user.? namespace|isn't installed on the local LLM server|\bmodel\b[^\n]{0,80}\bwas not found\b|isn't available on [^\n]{0,60}\(HTTP 404\)|doesn't offer [^\n]{0,80} any more|no longer offers [^\n]{1,256}\. Pick another model\./i;
// Anchored on the model: "GAIA's assistant failed to load" is a setup fault, not a model one.
const MODEL_LOAD_RE = /\bmodel\b[^\n]{0,40}\b(?:couldn't|didn't|failed to) (?:pre)?load|failed to (?:pre)?load (?:lemonade )?model/i;
const CONTEXT_RE = /context (?:window|size|length|limit)|exceeds the available context|maximum context|too many tokens/i;

// Every page by the English label it shows, with a group standing for the section it opens on.
const SECTION_LABELS: Record<string, SettingsSection> = {
    general: 'general', models: 'agent', abilities: 'features', connectors: 'connectors', memory: 'memory',
    notifications: 'notifications', 'safety and privacy': 'permissions', advanced: 'advanced',
    'model provider': 'model', 'image creation': 'images', 'read aloud': 'voice', setup: 'setup',
    skills: 'skills', automations: 'automations', browser: 'browser', messaging: 'messaging', 'phones and tablets': 'devices',
    // Replies saved before these became parts of a page, or were renamed.
    agent: 'agent', 'agent & model': 'model', 'run mode': 'model', model: 'model', features: 'features',
    permissions: 'permissions', privacy: 'privacy', developer: 'developer', about: 'about',
};
// The menu's group may stand before the page, as in "Settings › Models › Model provider".
const SECTION_RE = /Settings\s*(?:>|›|→)\s*(?:(?:General|Models|Abilities|Connectors|Safety and privacy|Advanced)\s*(?:>|›|→)\s*)?(General|Models|Abilities|Safety and privacy|Setup|Agent & model|Agent|Model provider|Run mode|Model(?! server)|Image creation|Features|Permissions|Skills|Browser|Connectors|Messaging|Phones and tablets|Automations|Memory|Privacy|Notifications|Read aloud|Advanced|Developer|About)\b/g;

/** Both agents open with this (`DamagedMemoryError`, `gaia_agent.cpp`). */
const MEMORY_DAMAGED_RE = /GAIA's memory file is damaged: /;

function kindOf(text: string): FailedTurnKind {
    if (MEMORY_DAMAGED_RE.test(text)) return 'memoryDamaged';
    if (MODEL_UNAVAILABLE_RE.test(text)) return 'modelUnavailable';
    if (MODEL_LOAD_RE.test(text)) return 'modelLoad';
    if (CONTEXT_RE.test(text)) return 'context';
    return 'unknown';
}

/** How a failed turn's saved text is shown: its heading, whether it is raw, and where its fix is. */
export function describeFailedTurn(content: string, failure?: string): FailedTurn {
    const text = failedTurnDetails(content);
    // The provider knows which request failed, even if the saved work quotes an unrelated error.
    const kind = failure === 'provider_model_missing' || failure === 'model_unavailable' ? 'modelUnavailable'
        : failure && PROVIDER_FAILURES.includes(failure) ? 'unknown' : kindOf(text);
    // Length-capped: a long answer that only mentions a command is not an error dump.
    const raw = kind === 'memoryDamaged' || RAW_RE.test(text) || (text.length < RAW_MAX_CHARS && COMMAND_RE.test(text));
    const sections: SettingsSection[] = kind === 'modelLoad' ? ['model'] : [];
    for (const match of text.matchAll(SECTION_RE)) {
        const named = SECTION_LABELS[match[1].toLowerCase()];
        // Both settings are in their page's second half.
        const section = named === 'permissions' && /\bLocal only\b/.test(text) ? 'privacy'
            : named === 'advanced' && /\bDynamic tools\b/.test(text) ? 'developer' : named;
        if (!sections.includes(section)) sections.push(section);
    }
    const targets: FailedTurn['targets'] = {};
    for (const named of NAMED_SETTINGS) {
        if (sections.includes(named.section) && named.re.test(text)) targets[named.section] = named.target;
    }
    return { kind, raw, sections, targets };
}

/** The backend's own sentences (`relay.py`, `surface_hints.py`, `agent.cpp`), each with its key; a test pins the English. */
export const SERVER_SENTENCES: ReadonlyArray<readonly [string, MessageKey]> = [
    ["The model server isn't answering, so GAIA can't reply yet. It normally starts again on its own, so send your message again in a moment. If it keeps happening, open Settings > Models > Setup and press Run setup again.", 'server.engineStartFailed'],
    ["The model server isn't answering, so GAIA couldn't reply.", 'server.serverDown'],
    ["Send your message again and GAIA will start its model server. If it keeps happening, close GAIA and open it again.", 'server.serverDownHint'],
    ["GAIA doesn't run this model server, so it can't start it. Start it the way you usually do, then send your message again.", 'server.otherServerDownHint'],
    ["The model lost coherence and its answer turned into unrelated words, so GAIA stopped it. Send your message again, or try another model. If you asked for a long list of words, ask for one per line.", 'server.incoherent'],
];

/**
 * *text* in the app's language when it is only the backend's own sentences or names a full disk, else as written.
 * Paragraphs after the sentences stay as written, except the note of a saved report.
 */
export function serverMessageText(t: Translate, text: string): string {
    if (diskFullRef(text)) return localizeDiskFull(t, text);
    const said: string[] = [];
    let rest = text.trim();
    let newParagraph = false;
    while (rest) {
        const hit = SERVER_SENTENCES.find(([english]) => rest.startsWith(english));
        if (!hit) {
            if (!newParagraph) return text;
            return [said.join(' '), ...rest.split('\n\n').map((part) => savedReportText(t, part) ?? part)].join('\n\n');
        }
        said.push(t(hit[1]));
        rest = rest.slice(hit[0].length);
        newParagraph = rest.startsWith('\n\n');
        rest = rest.trimStart();
    }
    return said.length ? said.join(' ') : text;
}

const WONT_HELP_RE = /trying again won't help|resending it is refused again/i;

/**
 * Whether a failed turn's own text says asking again cannot succeed (#7981):
 * a model that is not there. Advice to fix something and send again ("won't
 * help until it is repaired", "will fail the same way until that is fixed")
 * keeps Try again, matching `_TURN_NOT_RETRYABLE_RE` in the chat backend,
 * which classifies new turns; this covers rows saved before it existed.
 */
export function retryWontHelp(content: string): boolean {
    const text = failedTurnDetails(content);
    return kindOf(text) === 'modelUnavailable' || WONT_HELP_RE.test(text);
}

/** The server's own words for Details, without the wrapper the app adds. */
export function failedTurnDetails(content: string): string {
    const text = content.trim();
    return text.startsWith(START_PREFIX) ? text.slice(START_PREFIX.length).trim() : text;
}
