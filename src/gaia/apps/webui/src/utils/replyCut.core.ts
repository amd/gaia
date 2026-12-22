// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The note under a reply that broke off after part of it was shown. */

import type { MessageKey } from '../i18n/registry';
import type { Translate } from '../i18n/useT';

/** Why the reply broke off, in gaiacpp's words (`kReply*` in cpp/src/agent.cpp): change both together. */
const CAUSES: ReadonlyArray<readonly [string, MessageKey]> = [
    ['The model server stopped before it finished this answer.', 'server.cut.stopped'],
    ['The connection to the model server was lost before this answer was finished.', 'server.cut.lost'],
    ['This answer was cut off before it was finished.', 'server.cut.other'],
    ['The cloud provider closed the connection before it finished.', 'server.cut.cloud'],
];

/** The cloud provider dropped the reply; gaiacpp puts its name first (`kReplyProviderClosed`). */
const PROVIDER_CLOSED = /^([^\n]{1,80}?) closed the connection before it finished\./;

/** The sentences that can follow the cause; anything else in the note stays as written. */
const SENTENCES: ReadonlyArray<readonly [string, MessageKey]> = [
    ['What was already written is kept above.', 'server.cut.kept'],
    ['Press Start the model server below, then send your message again.', 'server.reply.pressStartAgain'],
    ['Send your message again.', 'server.cut.sendAgain'],
    ['Try again.', 'server.cut.tryAgain'],
];

/** The failures (`message.failure`) whose reply can end in this note. */
const CUT_FAILURES = new Set(['reply_cut', 'model_server_down']);

/** A cut-off reply as what it had written and the note under it, or null for any other reply. */
export function splitReplyCut(content: string, failure?: string | null): { body: string; note: string } | null {
    if (!failure || !CUT_FAILURES.has(failure)) return null;
    const text = content.trim();
    const isNote = (part: string) => PROVIDER_CLOSED.test(part) || CAUSES.some(([cause]) => part.startsWith(cause));
    // From the end: the answer's own words may look like a note.
    for (let at = text.lastIndexOf('\n\n'); at >= 0; at = at > 0 ? text.lastIndexOf('\n\n', at - 1) : -1) {
        if (isNote(text.slice(at + 2))) return { body: text.slice(0, at), note: text.slice(at + 2) };
    }
    return isNote(text) ? { body: '', note: text } : null;
}

/** What the server itself said, up to the next sentence GAIA wrote. */
const SAID = 'The model server said: ';

/** *note* in the interface language; the server's own words and the report's id stay as written. */
export function localizeReplyCut(t: Translate, note: string): string {
    const parts: Array<(say: (key: MessageKey, params?: Record<string, string>) => string) => string> = [];
    let rest = note;
    for (;;) {
        const next = rest.replace(/^ /, '');
        const hit = [...CAUSES, ...SENTENCES].find(([english]) => next.startsWith(english));
        if (hit) {
            parts.push((say) => say(hit[1]));
            rest = next.slice(hit[0].length);
            continue;
        }
        const closed = PROVIDER_CLOSED.exec(next);
        if (closed) {
            // "The AMD LLM Gateway": the article is English, the name is not.
            const provider = t.locale === 'en' ? closed[1] : closed[1].replace(/^The /, '');
            parts.push((say) => say('server.cut.provider', { provider }));
            rest = next.slice(closed[0].length);
            continue;
        }
        if (!next.startsWith(SAID)) break;
        const ends = SENTENCES.map(([english]) => next.indexOf(` ${english}`)).filter((at) => at >= 0);
        if (ends.length === 0) break;
        const end = Math.min(...ends);
        parts.push((say) => say('server.cut.said', { text: next.slice(SAID.length, end) }));
        rest = next.slice(end);
    }
    return parts.length ? t.compose((say) => parts.map((part) => part(say)).join(' ')) + rest : note;
}
