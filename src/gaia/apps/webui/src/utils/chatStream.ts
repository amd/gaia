// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Pure helpers ChatView uses to turn the chat stream into messages. */

import type { AgentStep, Message, StreamEvent } from '../types';
import { cardsFromSteps } from './renderCards.core';

/**
 * Strip the LLM JSON envelope from streamed/accumulated content.
 * Handles responses like {"thought":"...", "goal":"...", "answer":"<content>"}
 * where the entire response is wrapped in a structured JSON object.
 * During streaming, progressively reveals the answer content as it arrives.
 */
export function stripStreamingEnvelope(text: string): string {
    const trimmed = text.trim();
    if (!trimmed.startsWith('{')) return text;
    if (!trimmed.includes('"thought"') && !trimmed.includes('"answer"') && !trimmed.includes('"goal"')) return text;

    // Try full JSON parse first (works when message is complete and well-formed)
    try {
        const parsed = JSON.parse(trimmed);
        if (parsed.answer !== undefined) return String(parsed.answer);
    } catch {
        // Incomplete or malformed JSON (literal newlines in values) — fall through
    }

    // Find "answer" field and extract content progressively
    const answerIdx = trimmed.indexOf('"answer"');
    if (answerIdx === -1) return ''; // Still in thought/goal — suppress during streaming

    const colonIdx = trimmed.indexOf(':', answerIdx + 8);
    if (colonIdx === -1) return '';
    let start = colonIdx + 1;
    while (start < trimmed.length && /\s/.test(trimmed[start])) start++;
    if (start >= trimmed.length || trimmed[start] !== '"') return '';

    let content = trimmed.slice(start + 1);
    // Strip closing "} if the JSON envelope is complete
    if (content.endsWith('"}')) content = content.slice(0, -2);
    else if (content.endsWith('"')) content = content.slice(0, -1);

    return content.replace(/\\"/g, '"').replace(/\\n/g, '\n').replace(/\\\\/g, '\\');
}

/**
 * A recoverable error right after a failed tool repeats that tool's error, which
 * its card already shows; the agent retries, so it isn't a turn-level error.
 * A tool that raises or times out reports the error before its result lands, so a
 * still-running tool counts too — its result always follows as failed.
 */
export function isEchoOfFailedTool(event: StreamEvent, steps: AgentStep[]): boolean {
    if (event.type !== 'agent_error' || event.recoverable !== true) return false;
    const last = steps[steps.length - 1];
    if (!last || last.type !== 'tool') return false;
    return last.success === false || (!!last.active && last.success == null);
}

/** A saved step's command output is stored under the stream's names (`return_code`). */
function stepFromApi(step: any): AgentStep {
    const saved = step?.commandOutput;
    if (!saved || 'returnCode' in saved) return step;
    return {
        ...step,
        commandOutput: {
            command: saved.command,
            stdout: saved.stdout,
            stderr: saved.stderr,
            returnCode: saved.return_code,
            expectedExit: saved.expected_exit,
            cwd: saved.cwd,
            durationSeconds: saved.duration_seconds,
            truncated: saved.truncated,
        },
    };
}

/** Messages as the API sends them, with steps and stats under the names the view reads. */
export function fromApiMessages(raw: unknown[] | undefined): Message[] {
    return (raw || []).map((m: any) => {
        const steps = m.agentSteps || m.agent_steps || undefined;
        const agentSteps = Array.isArray(steps) ? steps.map(stepFromApi) : steps;
        return {
            ...m,
            agentSteps,
            cards: m.cards || cardsFromSteps(agentSteps),
            stats: m.stats || m.inference_stats || undefined,
            turnSummary: m.turnSummary || m.turn_summary || undefined,
            libraryNotices: m.libraryNotices || m.library_notices || undefined,
            stopState: m.stopState ?? (m.stopped ? 'stopped' : undefined),
            agentProgram: m.agentProgram || m.agent_program || undefined,
            retryable: typeof m.retryable === 'boolean' ? m.retryable : undefined,
            retryOf: m.retryOf ?? m.retry_of ?? undefined,
            noAnswer: m.noAnswer || m.no_answer || undefined,
        };
    });
}

/**
 * The server's row for *target*, a question shown in *local*. A question sent
 * from this view keeps its temporary id until the list reloads, so it is matched
 * by its text, in order, among the questions the server saved since the last row
 * both sides know. Null when the server never saved it.
 */
export function persistedQuestion(server: Message[], local: Message[], target: Message): Message | null {
    const byId = server.find((m) => m.id === target.id && m.role === 'user');
    if (byId) return byId;
    const at = local.findIndex((m) => m.id === target.id);
    if (at < 0) throw new Error(`Message ${target.id} is no longer in this chat.`);
    // Pair the questions after the last row both sides share, skipping ones the server never saved.
    const known = new Set(server.map((m) => m.id));
    let anchor = at - 1;
    while (anchor >= 0 && !known.has(local[anchor].id)) anchor--;
    const from = anchor < 0 ? 0 : server.findIndex((m) => m.id === local[anchor].id) + 1;
    const saved = server.slice(from).filter((m) => m.role === 'user');
    let next = 0;
    for (const m of local.slice(anchor + 1, at)) {
        if (m.role === 'user' && saved[next]?.content === m.content) next++;
    }
    return saved[next]?.content === target.content ? saved[next] : null;
}

/** The chat's last message that belongs to a turn: a reminder after an answer doesn't replace it. */
export function lastTurnMessage(messages: readonly Message[]): Message | undefined {
    for (let i = messages.length - 1; i >= 0; i--) if (!messages[i].automation) return messages[i];
    return undefined;
}

/**
 * The question a resend of *question* replaces from. A try that got no answer
 * stands for the one it repeated, unless the chat has gone on since.
 */
export function resendStart(messages: readonly Message[], question: Message): Message {
    const original = question.retryOf == null ? undefined
        : messages.find((m) => m.id === question.retryOf && m.role === 'user');
    const goneOn = messages.slice(messages.findIndex((m) => m.id === question.id) + 1).some((m) => m.role === 'user');
    return original && !goneOn ? original : question;
}

/**
 * What stays of the *replaced* turns when asking *text* again got no answer: all
 * but its own earlier tries that got none either. The server applies the same rule
 * (`_without_empty_tries` in database.py).
 */
export function keptAfterFailedResend(replaced: readonly Message[], text: string): Message[] {
    const dropped = new Set<Message>();
    replaced.forEach((asked, i) => {
        const reply = replaced[i + 1];
        if (asked.role === 'user' && reply?.role === 'assistant'
            && (reply.noAnswer || reply.failureText)
            && (asked.retryOf != null || asked.content === text)
            && !reply.agentSteps?.some((s) => s.type === 'tool' || s.type === 'policy_alert')) {
            dropped.add(asked).add(reply);
        }
    });
    return replaced.filter((m) => !dropped.has(m));
}

/** Whether *row* is the server's saved copy of the failure *reply* stands in for. */
export function isSavedFailure(row: Message | undefined, reply: Message): boolean {
    return !!row && row.role === 'assistant' && !!reply.failureText
        && row.content.trim() === reply.failureText.trim();
}

/**
 * Whether Try again may replace *question* on the server: nothing follows it
 * there but *reply* itself (a cut-off answer the server saved) or the saved
 * copy of its failure. Anything else is an answer written since (another
 * window, or a run that finished after the view lost it).
 */
export function onlyFailureAfter(server: Message[], question: Message, reply: Message): boolean {
    const after = server.slice(server.findIndex((m) => m.id === question.id) + 1).filter((m) => !m.automation);
    return after.length === 0
        || (after.length === 1 && (after[0].id === reply.id || isSavedFailure(after[0], reply)));
}

/**
 * Give each server row that replaces a shown message under a new id (a sent
 * message's temporary id) that message's render key, so its bubble is kept
 * instead of drawn again.
 */
export function carryMessageKeys(shown: Message[], server: Message[], keys: Map<number, number>): void {
    const serverIds = new Set(server.map((m) => m.id));
    const shownIds = new Set(shown.map((m) => m.id));
    const replaced = shown.filter((m) => !serverIds.has(m.id));
    for (const row of server) {
        if (shownIds.has(row.id) || keys.has(row.id)) continue;
        const at = replaced.findIndex((m) => m.role === row.role && m.content.trim() === row.content.trim());
        if (at < 0) continue;
        const [twin] = replaced.splice(at, 1);
        keys.set(row.id, keys.get(twin.id) ?? twin.id);
    }
}

/** The server's rows, keeping Try again only on the server's copy of a failed reply. */
export function keepFailedReply(local: Message[], server: Message[]): Message[] {
    const last = local[local.length - 1];
    const twin = server[server.length - 1];
    if (!last?.failed || !isSavedFailure(twin, last)) return server;
    const lastQuestion = (rows: Message[]) => [...rows].reverse().find((m) => m.role === 'user')?.content;
    if (lastQuestion(local) !== lastQuestion(server)) return server;
    return [...server.slice(0, -1), { ...twin, failed: true, failureText: last.failureText }];
}

export function policyReceiptAnchor(receiptId: string): string {
    return `policy-receipt-${encodeURIComponent(receiptId)}`;
}
