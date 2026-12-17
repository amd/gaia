// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { MessageKey } from '../i18n/registry';
import type { Translate } from '../i18n/useT';
import type { SettingsSection } from '../stores/chatStore';

/** What a failed turn's card is headed with. */
export type FailedTurnKind = 'modelUnavailable' | 'modelLoad' | 'context' | 'unknown';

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

// english: the backend's own prefix, matched against saved error text
const START_PREFIX = 'Failed to start the query run:';
const RAW_RE = /^(?:[A-Za-z_.]*(?:Error|Exception):|Failed to (?:preload|load|auto-download)\b)|Traceback \(most recent/;
const RAW_MAX_CHARS = 1500;
// A remedy written for a terminal never reads as the answer in the app.
const COMMAND_RE = /\brun:\s|re-run your|`gaia [a-z]/i;

const MODEL_UNAVAILABLE_RE = /no model called|doesn't list (?:it|this model)|must include the .?user.? namespace|isn't installed on the local LLM server|\bmodel\b[^\n]{0,80}\bwas not found\b/i;
// Anchored on the model: "GAIA's assistant failed to load" is a setup fault, not a model one.
const MODEL_LOAD_RE = /\bmodel\b[^\n]{0,40}\b(?:couldn't|didn't|failed to) (?:pre)?load|failed to (?:pre)?load (?:lemonade )?model/i;
const CONTEXT_RE = /context (?:window|size|length|limit)|exceeds the available context|maximum context|too many tokens/i;

// Every tab by the English label it shows; Voice is shown as "Read aloud".
const SECTION_LABELS: Record<string, SettingsSection> = {
    general: 'general', setup: 'setup', 'agent & model': 'model', model: 'model', permissions: 'permissions',
    connectors: 'connectors', messaging: 'messaging', automations: 'automations', memory: 'memory',
    privacy: 'privacy', notifications: 'notifications', 'read aloud': 'voice', advanced: 'advanced', developer: 'developer', about: 'about',
};
const SECTION_RE = /Settings\s*(?:>|›|→)\s*(General|Setup|Agent & model|Model|Permissions|Connectors|Messaging|Automations|Memory|Privacy|Notifications|Read aloud|Advanced|Developer|About)\b/g;

function kindOf(text: string): FailedTurnKind {
    if (MODEL_UNAVAILABLE_RE.test(text)) return 'modelUnavailable';
    if (MODEL_LOAD_RE.test(text)) return 'modelLoad';
    if (CONTEXT_RE.test(text)) return 'context';
    return 'unknown';
}

/** How a failed turn's saved text is shown: its heading, whether it is raw, and where its fix is. */
export function describeFailedTurn(content: string): FailedTurn {
    const text = failedTurnDetails(content);
    const kind = kindOf(text);
    // Length-capped: a long answer that only mentions a command is not an error dump.
    const raw = RAW_RE.test(text) || (text.length < RAW_MAX_CHARS && COMMAND_RE.test(text));
    const sections: SettingsSection[] = kind === 'modelUnavailable' || kind === 'modelLoad' ? ['model'] : [];
    for (const match of text.matchAll(SECTION_RE)) {
        const section = SECTION_LABELS[match[1].toLowerCase()];
        if (!sections.includes(section)) sections.push(section);
    }
    const targets: FailedTurn['targets'] = {};
    for (const named of NAMED_SETTINGS) {
        if (sections.includes(named.section) && named.re.test(text)) targets[named.section] = named.target;
    }
    return { kind, raw, sections, targets };
}

/** The backend's outage and refusal sentences (`relay.py`, `surface_hints.py`, `profiles.py`), each with its key; a test pins the English. */
export const SERVER_SENTENCES: ReadonlyArray<readonly [string, MessageKey]> = [
    ["The model server isn't answering, so GAIA can't reply yet. It normally starts again on its own, so send your message again in a moment. If it keeps happening, open Settings > Setup and press Run setup again.", 'server.engineStartFailed'], // english: matched against the backend's text
    ["The model server isn't answering, so GAIA couldn't reply.", 'server.serverDown'], // english: matched against the backend's text
    ["Send your message again and GAIA will start its model server. If it keeps happening, close GAIA and open it again.", 'server.serverDownHint'], // english: matched against the backend's text
    ["GAIA doesn't run this model server, so it can't start it. Start it the way you usually do, then send your message again.", 'server.otherServerDownHint'], // english: matched against the backend's text
    ["Voice mode needs the Full-featured agent: Fast and light doesn't give spoken replies yet. Switch to Full-featured in Settings › Agent & model, then try again.", 'server.voiceNeedsFullFeatured'], // english: matched against the backend's text
];

/** *text* in the app's language when it is only the backend's outage sentences, else as written. */
export function serverMessageText(t: Translate, text: string): string {
    const said: string[] = [];
    let rest = text.trim();
    while (rest) {
        const hit = SERVER_SENTENCES.find(([english]) => rest.startsWith(english));
        if (!hit) return text;
        said.push(t(hit[1]));
        rest = rest.slice(hit[0].length).trimStart();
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

/** The catalog key for a failed card's lead: an unclassified failure that cannot be retried must not say "try again". */
export function failedTurnBodyKey(kind: FailedTurnKind, retryable: boolean): MessageKey {
    return kind === 'unknown' && !retryable ? 'failedTurn.unknown.noRetryBody' : (`failedTurn.${kind}.body` as MessageKey);
}

/** The server's own words for Details, without the wrapper the app adds. */
export function failedTurnDetails(content: string): string {
    const text = content.trim();
    return text.startsWith(START_PREFIX) ? text.slice(START_PREFIX.length).trim() : text;
}
