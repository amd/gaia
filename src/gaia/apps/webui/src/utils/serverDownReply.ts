// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ref, type MessageKey } from '../i18n/registry';
import type { Translate } from '../i18n/useT';
import { SERVER_SENTENCES } from './failedTurn';

const SUBJECT_RE = "(?:The local model server|The model server|GAIA's AI engine|Your model server)";
const AT_URL_RE = '(?: at (?<url>\\S+))?';
const REACHED_RE = '(?:, so the message never reached (?<provider>[^.\\n]+?))?';
const CAUSE_RE = new RegExp(`(?<subject>${SUBJECT_RE})${AT_URL_RE} isn't answering${REACHED_RE}\\.`);
const FULL_RE = new RegExp(
    `(?<subject>${SUBJECT_RE})${AT_URL_RE} isn't answering${REACHED_RE}\\. Start the model server, then send the message again\\.`,
);
const START_AGAIN = 'Start the model server, then send the message again.'; // english: matched against the backend's text
const PRESS_START_AGAIN = 'Press Start the model server below, then send your message again.'; // english: matched against the backend's text
const NOTHING_RUN = 'Nothing had run yet.'; // english: matched against the backend's text
const SERVER_STOPPED_OPENING = 'The model server stopped while answering, and GAIA could not restart it, so this request is unfinished.'; // english: matched against the backend's text
const NATIVE_STOPPED = "GAIA's model server stopped, so this message wasn't answered. " // english: matched against the backend's text
    + 'Press Start the model server below, then send your message again.'; // english: matched against the backend's text
const OPENING_RE = /^The model (stopped responding|call failed) at step (\d+), so this request is unfinished\./;
const DONE_BEFORE_RE = /Done before it stopped: (\d+) tool calls? \(([^)]+)\); what they changed is kept\./;

type CauseGroups = { subject: string; url?: string; provider?: string };

function subjectKey(subject: string): MessageKey {
    if (subject.startsWith('The local')) return 'server.reply.subject.local'; // english: matched against the backend's text
    if (subject.startsWith('GAIA')) return 'server.reply.subject.gaiaEngine';
    if (subject.startsWith('Your')) return 'server.reply.subject.your';
    return 'server.reply.subject.model';
}

function causeKey(kind: 'full' | 'cause', { url, provider }: CauseGroups): MessageKey {
    const suffix = url && provider ? 'atReached' : url ? 'at' : provider ? 'reached' : 'plain';
    return `server.reply.${kind}.${suffix}` as MessageKey;
}

function paramsOf(groups: CauseGroups) {
    return {
        server: ref(subjectKey(groups.subject)),
        ...(groups.url ? { url: groups.url } : {}),
        ...(groups.provider ? { provider: groups.provider.trim() } : {}),
    };
}

function replaceOnce(text: string, needle: string, replacement: string): string {
    const at = text.indexOf(needle);
    return at < 0 ? text : `${text.slice(0, at)}${replacement}${text.slice(at + needle.length)}`;
}

/** The relay's outage sentences at the head of the reply, translated, the tail kept as written. */
function relayPrefix(t: Translate, text: string): string | null {
    const leadLength = text.length - text.trimStart().length;
    let rest = text.slice(leadLength);
    let out = text.slice(0, leadLength);
    let matched = false;
    for (;;) {
        const hit = SERVER_SENTENCES.find(([english]) => rest.startsWith(english));
        if (!hit) return matched ? out + rest : null;
        matched = true;
        out += t(hit[1]);
        rest = rest.slice(hit[0].length);
        const separator = rest.match(/^\s+/)?.[0] ?? '';
        const after = rest.slice(separator.length);
        if (!after || !SERVER_SENTENCES.some(([english]) => after.startsWith(english))) {
            return `${out}${separator}${after}`;
        }
        out += separator;
        rest = after;
    }
}

/**
 * A failed reply whose cause is `model_server_down`, with the backend's English
 * sentence portion in the interface language. The address and any provider are
 * taken from the sentence itself. Everything around the matched portion (the
 * fault-record note included) stays as written; wording no template matches
 * comes back unchanged, so an older backend's reply still reads as sent.
 */
export function localizeServerDownReply(t: Translate, content: string, failure?: string | null): string {
    if (failure !== 'model_server_down' || !content) return content;
    let text = content;

    if (text.includes(NATIVE_STOPPED)) return replaceOnce(text, NATIVE_STOPPED, t('server.reply.nativeStopped'));

    const full = FULL_RE.exec(text);
    if (full?.groups) {
        const groups = full.groups as CauseGroups;
        return `${text.slice(0, full.index)}${t(causeKey('full', groups), paramsOf(groups))}${text.slice(full.index + full[0].length)}`;
    }

    const relay = relayPrefix(t, text);
    if (relay !== null) return relay;

    const serverStopped = text.startsWith(SERVER_STOPPED_OPENING);
    if (!CAUSE_RE.test(text) && !serverStopped) return content;

    const opening = OPENING_RE.exec(text);
    let causeDone = false;
    const openingKey = opening?.[1] === 'stopped responding' ? 'server.reply.openingStopped' : 'server.reply.openingFailed';
    const afterOpening = opening && text[opening[0].length] === ' ' ? text.slice(opening[0].length + 1) : null;
    const leadCause = afterOpening ? CAUSE_RE.exec(afterOpening) : null;
    if (opening && leadCause?.groups && leadCause.index === 0) {
        // Opening and cause are one paragraph: bracket its English once, at the end.
        const groups = leadCause.groups as CauseGroups;
        const composed = t.compose((say) => `${say(openingKey, { n: opening[2] })} ${say(causeKey('cause', groups), paramsOf(groups))}`);
        text = `${composed}${text.slice(opening[0].length + 1 + leadCause[0].length)}`;
        causeDone = true;
    } else if (opening) {
        text = `${t(openingKey, { n: opening[2] })}${text.slice(opening[0].length)}`;
    } else if (serverStopped) {
        text = `${t('server.reply.openingServerStopped')}${text.slice(SERVER_STOPPED_OPENING.length)}`;
    }

    const cause = causeDone ? null : CAUSE_RE.exec(text);
    if (cause?.groups) {
        const groups = cause.groups as CauseGroups;
        text = `${text.slice(0, cause.index)}${t(causeKey('cause', groups), paramsOf(groups))}${text.slice(cause.index + cause[0].length)}`;
    }
    const doneBefore = DONE_BEFORE_RE.exec(text);
    if (doneBefore) {
        const translated = t.plural('server.reply.doneBefore', Number(doneBefore[1]), {
            count: doneBefore[1], tools: doneBefore[2],
        });
        text = `${text.slice(0, doneBefore.index)}${translated}${text.slice(doneBefore.index + doneBefore[0].length)}`;
    }
    if (text.includes(NOTHING_RUN)) text = replaceOnce(text, NOTHING_RUN, t('server.reply.nothingRun'));
    if (text.includes(START_AGAIN)) text = replaceOnce(text, START_AGAIN, t('server.reply.startAgain'));
    if (serverStopped && text.includes(PRESS_START_AGAIN)) {
        text = replaceOnce(text, PRESS_START_AGAIN, t('server.reply.pressStartAgain'));
    }
    return text;
}
