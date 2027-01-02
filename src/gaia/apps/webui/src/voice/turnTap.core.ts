// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Reads a voice turn's ordinary chat stream and pulls out what is spoken.
 *
 * The answer opens with `<spoken>…</spoken>`; text written before a tool call is
 * narration, so every `commentary`, `tool_start` or retracted answer starts the
 * split over. A model may also write the answer beside its last call, so a block
 * already said is remembered and not said again. The chat view keeps rendering
 * the stream as usual; this only listens alongside it.
 */

import { toolArgsUpdates } from '../utils/toolEvents.core';
import type { AgentStep, StreamEvent } from '../types';
import { openTagAt, SpokenSplitter, splitSpoken } from './spoken';

/** Builds a step from a tool_start event; injected so this file needs no i18n. */
export type StepBuilder = (event: StreamEvent, stepIdRef: { current: number }) => AgentStep | null;

export interface TurnOutcome {
    /** The spoken summary as written, whitespace collapsed. */
    spoken: string;
    /** The answer had no spoken block. */
    missing: boolean;
    /** The turn ended in an error instead of an answer. */
    failed: boolean;
    /** Why it failed, as the server or the stream said it. */
    reason?: string;
    /** The user stopped it. */
    stopped: boolean;
}

export interface TurnTapOutput {
    /** New spoken text, as it streams. */
    spokenPiece: (text: string) => void;
    /** The spoken block closed; nothing more will be added to it. */
    spokenComplete: () => void;
    /** The line the model wrote before a tool call. */
    statusLine: (text: string) => void;
    toolStarted: (step: AgentStep) => void;
    /** The running call's arguments arrived: what they add to its step. */
    toolDetailed: (updates: Partial<AgentStep>) => void;
    toolFinished: (result: string, ok: boolean, event: StreamEvent) => void;
    /** The turn is waiting on a permission prompt or a question card. */
    needsYou: (kind: 'permission' | 'question') => void;
    /** The turn moved on from that wait. */
    resumed: () => void;
    /** The answer's detail so far, without the spoken block. */
    detail: (text: string) => void;
    finished: (outcome: TurnOutcome) => void;
}

const OPEN = '<spoken>';

const collapse = (text: string) => text.replace(/\s+/g, ' ').trim();

/** `text` without a trailing start of the open tag. */
function withoutPartialTag(text: string): string {
    for (let n = OPEN.length - 1; n > 0; n--) {
        if (text.endsWith(OPEN.slice(0, n))) return text.slice(0, -n);
    }
    return text;
}

export class VoiceTurnTap {
    private splitter = new SpokenSplitter();
    /** Answer text fed since the last reset. */
    private fed = '';
    private detailText = '';
    /** This segment's spoken block as received, and how much of it has been said. */
    private block = '';
    private sent = 0;
    /** Blocks said earlier this turn, and one a call cut off part-way. */
    private said: string[] = [];
    private cut = '';
    /** Said something that `spokenComplete` has not closed yet. */
    private unclosed = false;
    /** The latest answer written before a call. */
    private early?: { spoken: string; detail: string };
    private ended = false;
    private waiting = false;
    private fatalError = '';
    private refusal = '';
    private stepIds = { current: 0 };

    constructor(private out: TurnTapOutput, private buildStep: StepBuilder) {}

    private restart(shownDetail = ''): void {
        this.splitter.reset();
        this.fed = '';
        this.detailText = '';
        this.block = '';
        this.sent = 0;
        this.out.detail(shownDetail);
    }

    /** Run text through the splitter; returns whether the detail grew. */
    private split(text: string): boolean {
        let detailGrew = false;
        for (const [channel, piece] of this.splitter.feed(text)) {
            if (channel === 'spoken') {
                this.block += piece;
            } else {
                this.detailText += piece;
                detailGrew = true;
            }
        }
        // A note ahead of the block: drop it, or the tags would be shown as detail.
        const at = this.splitter.missing ? openTagAt(this.fed) : -1;
        if (at < 0) return detailGrew;
        this.splitter.reset();
        this.detailText = '';
        this.split(this.fed.slice(at));
        return true;
    }

    /** Say what is new in this segment's block, holding it while it may be a repeat. */
    private say(): void {
        const key = collapse(this.block);
        const closed = !this.splitter.open;
        if (this.said.some((old) => (closed ? old === key : old.startsWith(key)))) return;
        if (this.cut) {
            if (this.block.startsWith(this.cut)) this.sent = Math.max(this.sent, this.cut.length);
            else if (this.cut.startsWith(this.block)) return;
        }
        if (this.block.length <= this.sent) return;
        const gap = !this.sent && (this.said.length || this.cut) ? ' ' : '';
        this.out.spokenPiece(gap + this.block.slice(this.sent));
        this.sent = this.block.length;
        this.unclosed = true;
    }

    private completeSpoken(): void {
        if (!this.unclosed) return;
        this.unclosed = false;
        this.out.spokenComplete();
    }

    private feed(text: string): void {
        this.fed += text;
        const detailGrew = this.split(text);
        this.say();
        if (!this.splitter.open) this.completeSpoken();
        if (!detailGrew) return;
        this.out.detail(this.splitter.missing ? withoutPartialTag(this.detailText) : this.detailText);
    }

    /** This segment's block, if it was said now or earlier. */
    private heard(): string {
        const text = this.splitter.spokenText;
        return text && (this.sent || this.said.includes(text)) ? text : '';
    }

    /** A call follows: remember what this segment said. */
    private remember(): void {
        const spoken = this.heard();
        if (!spoken) return;
        if (this.splitter.open) {
            this.cut = this.block;
        } else {
            this.cut = '';
            if (!this.said.includes(spoken)) this.said.push(spoken);
        }
        this.early = { spoken, detail: this.detailText.trim() };
    }

    /** Commentary that carries a spoken block is the answer, written before a call. */
    private earlyAnswer(text: string): void {
        this.remember();
        this.restart(this.early?.detail);
        this.feed(text);
        this.remember();
        this.completeSpoken();
        this.restart(this.early?.detail);
    }

    /** The agent sends nothing while it waits on the user, so the next event ends the wait. */
    private resume(): void {
        if (!this.waiting) return;
        this.waiting = false;
        this.out.resumed();
    }

    chunk(event: StreamEvent): void {
        if (this.ended) return;
        this.resume();
        const content = event.content || '';
        if (!content) return;
        if (event.type !== 'answer') {
            this.feed(content);
            return;
        }
        // `answer` carries the whole final text, not a delta.
        if (content.startsWith(this.fed)) {
            this.feed(content.slice(this.fed.length));
            return;
        }
        const alreadySpoke = this.sent > 0;
        this.remember();
        this.splitter.reset();
        this.fed = content;
        this.detailText = '';
        this.block = '';
        this.split(content);
        this.out.detail(this.detailText.trim());
        if (alreadySpoke) this.sent = this.block.length;
        else this.say();
    }

    agentEvent(event: StreamEvent): void {
        if (this.ended) return;
        // A recoverable error is one the agent carried on from.
        if (event.type === 'agent_error' && !event.recoverable) {
            if (event.fatal) this.fatalError = event.content || '';
            else this.refusal = event.content || '';
        }
        const asks = event.type === 'permission_request' || event.type === 'needs_input';
        if (!asks) this.resume();
        if (event.type === 'commentary') {
            const line = (event.content || '').trim();
            if (openTagAt(line) >= 0) {
                this.earlyAnswer(line);
                return;
            }
            this.remember();
            this.completeSpoken();
            this.restart();
            if (line) this.out.statusLine(line);
            return;
        }
        if (event.type === 'tool_start') {
            if (this.fed) {
                this.remember();
                this.completeSpoken();
                this.restart();
            }
            const step = this.buildStep(event, this.stepIds);
            if (step) this.out.toolStarted(step);
            return;
        }
        if (event.type === 'tool_args') {
            this.out.toolDetailed(toolArgsUpdates(event));
            return;
        }
        if (event.type === 'tool_result') {
            this.out.toolFinished(event.summary || event.title || '', event.success !== false, event);
            return;
        }
        if (event.type === 'tool_end') {
            this.out.toolFinished('', event.success !== false, event);
            return;
        }
        if (asks) {
            this.waiting = true;
            this.out.needsYou(event.type === 'permission_request' ? 'permission' : 'question');
            return;
        }
        if (event.retracts_answer) this.restart();
    }

    done(event: StreamEvent): void {
        if (this.ended) return;
        this.ended = true;
        let cutTail = '';
        for (const [channel, piece] of this.splitter.finish()) {
            if (channel === 'spoken') cutTail += piece;
            else this.detailText += piece;
        }
        if (cutTail) {
            this.block += cutTail;
            this.say();
        }
        const block = this.splitter.spokenText;
        const spoken = this.heard() || this.early?.spoken || '';
        // The early answer's detail stands in only while nothing newer replaces it.
        const stale = !!block && block !== this.early?.spoken;
        this.out.detail(this.detailText.trim() || (stale ? '' : this.early?.detail ?? ''));
        this.completeSpoken();
        const stopped = event.cancelled === true;
        // A stream cut before its `done` carries no message_id and no verdict.
        const failed = !stopped && (event.failed === true
            || (event.message_id == null && !!(this.fatalError || this.refusal)));
        const reason = this.fatalError || splitSpoken(event.content || '').detail.trim() || this.refusal;
        this.out.finished({
            spoken,
            missing: !this.early && this.splitter.missing,
            failed,
            ...(failed && reason ? { reason } : {}),
            stopped,
        });
    }

    error(reason?: string): void {
        if (this.ended) return;
        this.ended = true;
        this.out.finished({
            spoken: this.heard() || this.early?.spoken || '', missing: true, failed: true, stopped: false,
            reason: this.fatalError || reason || this.refusal || undefined,
        });
    }
}
