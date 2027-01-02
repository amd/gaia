// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Translate } from '../i18n/translator';
import type { Message } from '../types';
import { splitAttachmentLinks } from './markdown';
import { turnEnding } from './turnEnding.core';
import { engineeringPrint, topic } from '../workspace/workModel';

export interface NextQuery { key: string; text: string }

/** Only the finished exchange in this chat. Never turn a model's instructions,
 * tool arguments or a hidden path into a prompt. The only substitutions are
 * a short, visible filename and a PR number from the user's own question. */
export function nextQuery(messages: readonly Message[], sessionId: string, t: Translate): NextQuery | undefined {
    const reply = messages[messages.length - 1];
    const ask = messages[messages.length - 2];
    if (reply?.role !== 'assistant' || ask?.role !== 'user' || reply.session_id !== sessionId || ask.session_id !== sessionId
        || reply.automation || ask.automation || reply.failureText || reply.failure || reply.stalled
        || turnEnding(reply.content, reply.stopState, reply.failed)
        || reply.noAnswer || reply.notSaved || reply.turnSummary?.error) return;
    const question = splitAttachmentLinks(ask.content).text.slice(0, 800).trim();
    const answer = reply.content.slice(-600).trim();
    if (!question || !answer || /^(?:thanks?|thank you|ok(?:ay)?|done|gracias|danke|obrigad[oa]|شكرا)[.! ]*$/i.test(question)) return;
    const summary = reply.turnSummary;
    const text = suggest(question, answer, summary, !!reply.rag_sources?.length, t);
    if (!text || question.toLowerCase() === text.toLowerCase()) return;
    return { key: sessionId + ':' + reply.id, text };
}

function suggest(ask: string, answer: string, summary: Message['turnSummary'], sources: boolean, t: Translate) {
    const say = t.bare;
    // A question from GAIA should leave room for the person's own answer.
    if (/[?؟]$/.test(answer)) {
        if (/\b(?:checklist|checkliste|lista de (?:tareas|tarefas))\b|قائمة مهام/i.test(answer.split('\n').pop()!))
            return say('composer.next.checklist');
        return;
    }
    const files = summary?.files;
    // A single deliverable is unambiguous. Avoid quoting a path, a command
    // or a partial name even if it looks like a document.
    const file = files?.length === 1 && files[0].openable !== false ? files[0].name : undefined;
    if (file && /^[\p{L}\p{N}][\p{L}\p{M}\p{N} _.-]{0,35}\.[a-z0-9]{2,5}$/iu.test(file)) {
        if (/\.(pptx?|odp)$/i.test(file)) return say('composer.next.slides', { file });
        if (/\.(xlsx?|csv|tsv|ods)$/i.test(file)) return say('composer.next.numbers', { file });
        if (/\.(pdf|docx?|odt)$/i.test(file)) return say('composer.next.document', { file });
    }

    const review = ask.match(/\b(?:pr\s*#?|pull request\s*#?|github\.com\/[\w.-]+\/[\w.-]+\/pull\/)\s*(\d{1,9})\b/i);
    if (review) return say('composer.next.review', { n: review[1] });
    const chat = /\b(slack|discord|telegram|teams chat|group chat|coworkers?|teammates?|shared doc(?:ument)?s?|stakeholders?|follow[- ]?ups?|waiting (?:for|on)|pendientes de respuesta|rückmeldungen|aguardando resposta)\b|بانتظار الرد|مستند مشترك/i;
    if (chat.test(ask)) {
        return /\b(waiting|pending|unanswered|owes?|still need|follow[- ]?ups?|responded|pendientes?|aguardando|ausstehend)\b|بانتظار/i.test(ask + ' ' + answer)
            ? say('composer.next.waiting') : say('composer.next.handoff');
    }
    if (/\b(compare|versus|vs\.?|trade-?offs?|options|comparar|compara|vergleich(?:e|en)?)\b|قارن|مقارنة/i.test(ask))
        return say('composer.next.compare');
    if (/\b(?:deadlines?|due dates?|schedule|meeting notes|action items|to-dos?|tareas pendientes|prazos|fristen)\b|مواعيد التسليم/i.test(ask))
        return say('composer.next.meeting');
    if (engineeringPrint(ask) === 'website') return say('composer.next.site');
    if (/\b(bug|exception|traceback|crash(?:es|ed)?|debug|failing test|regression|test failure|fehler|falha|fallo)\b|خلل|تعطّل/i.test(ask))
        return say('composer.next.bug');
    if (/\b(?:\.?xlsx?|csv|tsv|ods|excel)\b/i.test(ask)) return say('composer.next.analysis');
    if (/\b(?:pdf|docx?|odt|summari[sz]e|report|resumir|zusammenfassen)\b|لخّص/i.test(ask)) return say('composer.next.evidence');
    switch (topic(ask)) {
        case 'code': return say('composer.next.code');
        case 'deck': return say('composer.next.deck');
        case 'invoice': return say('composer.next.invoice');
        case 'ledger': case 'data-analysis': return say('composer.next.analysis');
        case 'planner': return say('composer.next.meeting');
        case 'product': case 'shop': case 'family': case 'celebration': return say('composer.next.plan');
        case 'climb': case 'ski': return say('composer.next.gear');
        case 'travel': return say('composer.next.trip');
        case 'cards.try.recipe': return say('composer.next.recipe');
        case 'research-report': case 'document-brief': return say('composer.next.evidence');
        case 'inbox-triage': return /\b(?:draft|write|compose|redacta|schreib|escreva)\b|اكتب/i.test(ask)
            ? say('composer.next.edit') : say('composer.next.mail');
    }
    if (sources || summary?.pages?.length || summary?.documents?.length) return say('composer.next.evidence');
    if (/\b(?:explain|how does|difference between|explain why|erkläre|explica|explique)\b|اشرح/i.test(ask))
        return say('composer.next.example');
    if (/^\s*(?:[-*]|\d+[.)])\s+/gm.test(answer) && /\b(?:how (?:do|can|to)|plan|steps|anleitung|pasos|passos)\b|خطوات/i.test(ask))
        return say('composer.next.checklist');
}
