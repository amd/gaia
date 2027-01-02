// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it, vi } from 'vitest';
import { getT } from '../../i18n/useT';
import type { StreamEvent } from '../../types';
import { VoiceTurnTap, withVoiceTap, type TurnTapOutput } from '../turnTap';

function tap() {
    const out = {
        spokenPiece: vi.fn(), spokenComplete: vi.fn(), statusLine: vi.fn(),
        toolStarted: vi.fn(), toolDetailed: vi.fn(), toolFinished: vi.fn(), needsYou: vi.fn(), resumed: vi.fn(), detail: vi.fn(), finished: vi.fn(),
    } satisfies TurnTapOutput;
    return { t: new VoiceTurnTap(out), out };
}

const chunk = (content: string) => ({ type: 'chunk', content }) as StreamEvent;
const event = (e: object) => e as StreamEvent;
const spoken = (out: ReturnType<typeof tap>['out']) => out.spokenPiece.mock.calls.map(([p]) => p).join('');

describe('VoiceTurnTap', () => {
    it('speaks the spoken block as it streams and closes it before the detail', () => {
        const { t, out } = tap();
        for (const c of '<spoken>Four invoices, about 3,400 dollars.</spoken>\n\n| a | b |') t.chunk(chunk(c));
        expect(spoken(out)).toBe('Four invoices, about 3,400 dollars.');
        expect(out.spokenComplete).toHaveBeenCalledOnce();
        expect(out.detail).toHaveBeenLastCalledWith('| a | b |');
        t.done({ type: 'done' } as StreamEvent);
        expect(out.finished).toHaveBeenCalledWith({ spoken: 'Four invoices, about 3,400 dollars.', missing: false, failed: false, stopped: false });
    });

    it('treats text before a tool call as narration, not the answer', () => {
        const { t, out } = tap();
        t.chunk(chunk('Let me look in Downloads.'));
        t.agentEvent({ type: 'commentary', content: 'Let me look in Downloads.' } as StreamEvent);
        t.agentEvent({ type: 'tool_start', tool: 'search_files' } as StreamEvent);
        t.agentEvent({ type: 'tool_result', summary: '4 PDFs found', success: true } as StreamEvent);
        t.chunk(chunk('<spoken>Found four.</spoken> Table.'));
        t.done({ type: 'done' } as StreamEvent);
        expect(out.statusLine).toHaveBeenCalledWith('Let me look in Downloads.');
        expect(out.toolStarted).toHaveBeenCalledWith(expect.objectContaining({ tool: 'search_files' }));
        expect(out.toolFinished).toHaveBeenCalledWith('4 PDFs found', true, expect.objectContaining({ type: 'tool_result' }));
        expect(spoken(out)).toBe('Found four.');
        expect(out.finished).toHaveBeenCalledWith(expect.objectContaining({ missing: false }));
    });

    it('says when the block is missing, and speaks none of the detail', () => {
        const { t, out } = tap();
        t.chunk(chunk('Here is the answer without a summary.'));
        t.done({ type: 'done' } as StreamEvent);
        expect(out.spokenPiece).not.toHaveBeenCalled();
        expect(out.finished).toHaveBeenCalledWith(expect.objectContaining({ missing: true, failed: false }));
    });

    it('starts over when an answer is retracted', () => {
        const { t, out } = tap();
        t.chunk(chunk('half an answer'));
        t.agentEvent({ type: 'status', status: 'warning', retracts_answer: true } as StreamEvent);
        t.chunk(chunk('<spoken>Done.</spoken>'));
        t.done({ type: 'done' } as StreamEvent);
        expect(out.finished).toHaveBeenCalledWith(expect.objectContaining({ spoken: 'Done.', missing: false }));
    });

    it('reads a whole `answer` event after its deltas without repeating them', () => {
        const { t, out } = tap();
        t.chunk(chunk('<spoken>Hi.'));
        t.chunk({ type: 'answer', content: '<spoken>Hi. There.</spoken> More.' } as StreamEvent);
        t.done({ type: 'done' } as StreamEvent);
        expect(spoken(out)).toBe('Hi. There.');
        expect(out.detail).toHaveBeenLastCalledWith('More.');
    });

    it('says when the turn waits on a permission card or a question', () => {
        const { t, out } = tap();
        t.agentEvent({ type: 'permission_request', tool: 'run_shell_command' } as StreamEvent);
        t.agentEvent({ type: 'needs_input' } as StreamEvent);
        expect(out.needsYou).toHaveBeenCalledTimes(2);
    });

    it('says when the turn moves on after waiting for the user', () => {
        const { t, out } = tap();
        t.agentEvent({ type: 'tool_start', tool: 'run_shell_command' } as StreamEvent);
        expect(out.resumed).not.toHaveBeenCalled();
        t.agentEvent({ type: 'permission_request', tool: 'run_shell_command' } as StreamEvent);
        expect(out.resumed).not.toHaveBeenCalled();
        t.agentEvent({ type: 'permission_resolved' } as StreamEvent);
        t.agentEvent({ type: 'tool_end', success: true } as StreamEvent);
        expect(out.resumed).toHaveBeenCalledOnce();
    });

    it("passes a call's arguments on, as the chat adds them to its step", () => {
        const { t, out } = tap();
        t.agentEvent({ type: 'tool_args', tool: 'run_shell_command', args: { command: 'ls' }, detail: 'command: ls', narration: 'Listing files' } as unknown as StreamEvent);
        expect(out.toolDetailed).toHaveBeenCalledWith({ detail: 'command: ls', narration: 'Listing files' });
    });

    it('reports a stopped turn and a failed one', () => {
        const a = tap();
        a.t.done({ type: 'done', cancelled: true } as StreamEvent);
        expect(a.out.finished).toHaveBeenCalledWith(expect.objectContaining({ stopped: true }));
        const b = tap();
        b.t.error();
        b.t.error();
        expect(b.out.finished).toHaveBeenCalledTimes(1);
        expect(b.out.finished).toHaveBeenCalledWith(expect.objectContaining({ failed: true }));
    });
});

const REFUSAL = 'Voice mode needs a newer GAIA agent.';

describe('VoiceTurnTap on a refused or failed turn', () => {
    it('reports a refused turn as failed, with the refusal as the reason', () => {
        const { t, out } = tap();
        t.agentEvent(event({ type: 'agent_error', content: REFUSAL }));
        t.chunk(event({ type: 'answer', content: '' }));
        t.done(event({ type: 'done', message_id: 7, content: '', failed: true }));
        expect(out.finished).toHaveBeenCalledWith(expect.objectContaining({ failed: true, stopped: false, reason: REFUSAL }));
    });

    it('still fails a refused turn whose stream closed without its `done`', () => {
        const { t, out } = tap();
        t.agentEvent(event({ type: 'agent_error', content: REFUSAL }));
        t.done(event({ type: 'done' }));
        expect(out.finished).toHaveBeenCalledWith(expect.objectContaining({ failed: true, reason: REFUSAL }));
    });

    it('takes the reason from the failed reply, or from the fatal error that ended it', () => {
        const a = tap();
        a.t.done(event({ type: 'done', message_id: 1, content: 'The model returned an empty answer.', failed: true }));
        expect(a.out.finished).toHaveBeenCalledWith(expect.objectContaining({ failed: true, reason: 'The model returned an empty answer.' }));
        const b = tap();
        b.t.chunk(chunk('Half an'));
        b.t.agentEvent(event({ type: 'agent_error', content: 'The agent stopped.', fatal: true }));
        b.t.done(event({ type: 'done', message_id: 2, content: 'Half an\n\nThe agent stopped.', failed: true }));
        expect(b.out.finished).toHaveBeenCalledWith(expect.objectContaining({ failed: true, reason: 'The agent stopped.' }));
    });

    it('is not failed when one tool failed and the agent still answered', () => {
        const { t, out } = tap();
        t.agentEvent(event({ type: 'tool_start', tool: 'search_files' }));
        t.agentEvent(event({ type: 'tool_result', summary: 'No such folder', success: false }));
        t.agentEvent(event({ type: 'agent_error', content: 'No such folder', recoverable: true }));
        t.chunk(chunk('<spoken>That folder is gone.</spoken>'));
        t.done(event({ type: 'done', message_id: 3, content: '' }));
        expect(out.finished).toHaveBeenCalledWith({ spoken: 'That folder is gone.', missing: false, failed: false, stopped: false });
    });
});

describe('VoiceTurnTap when the answer is written beside a last call', () => {
    const BLOCK = '<spoken>Found four invoices.</spoken>';
    const ANSWER = `${BLOCK}\n\n| a | b |`;
    type Tap = ReturnType<typeof tap>;
    const stream = (t: Tap['t'], text: string) => { for (const c of text) t.chunk(chunk(c)); };
    const commentary = (t: Tap['t'], content: string) => {
        t.agentEvent(event({ type: 'commentary', content }));
        t.agentEvent(event({ type: 'plan', steps: ['Total them'], stage_statuses: ['completed'] }));
    };
    const finish = (t: Tap['t'], content: string) => {
        if (content) t.chunk(event({ type: 'answer', content }));
        t.done(event({ type: 'done', message_id: 1, content }));
    };
    const outcome = (out: Tap['out']) => out.finished.mock.calls[0][0];
    const shown = (out: Tap['out']) => out.detail.mock.lastCall?.[0];

    it('says the block once across chunks, commentary and answer', () => {
        const { t, out } = tap();
        stream(t, ANSWER);
        commentary(t, ANSWER);
        finish(t, ANSWER);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(out.spokenComplete).toHaveBeenCalledOnce();
        expect(out.statusLine).not.toHaveBeenCalled();
        expect(shown(out)).toBe('| a | b |');
        expect(outcome(out)).toEqual({ spoken: 'Found four invoices.', missing: false, failed: false, stopped: false });
    });

    it('says the block of a commentary that never streamed', () => {
        const { t, out } = tap();
        commentary(t, ANSWER);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(out.spokenComplete).toHaveBeenCalledOnce();
        expect(shown(out)).toBe('| a | b |');
        finish(t, ANSWER);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(out.statusLine).not.toHaveBeenCalled();
    });

    it('does not say it again when the repeat streams, or a call follows without commentary', () => {
        const { t, out } = tap();
        stream(t, ANSWER);
        t.agentEvent(event({ type: 'tool_start', tool: 'search_files' }));
        stream(t, ANSWER);
        finish(t, ANSWER);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(out.spokenComplete).toHaveBeenCalledOnce();
    });

    it('never shows or says tags, even after a note in the same text', () => {
        const { t, out } = tap();
        const text = `Let me check that off. ${ANSWER}`;
        stream(t, text);
        commentary(t, text);
        finish(t, text);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(out.spokenComplete).toHaveBeenCalledOnce();
        expect(out.statusLine).not.toHaveBeenCalled();
        for (const [detail] of out.detail.mock.calls) expect(detail).not.toMatch(/<\/?s/);
        expect(shown(out)).toBe('| a | b |');
    });

    it.each([
        ['inside the block', '<spoken>Found fo'],
        ['inside the closing tag', '<spoken>Found four invoices.</spo'],
        ['after a note', 'Checking. <spoken>Found '],
    ])('says the rest once when the commentary arrives %s', (_, half) => {
        const { t, out } = tap();
        const text = half.startsWith('Checking') ? `Checking. ${ANSWER}` : ANSWER;
        stream(t, half);
        commentary(t, text);
        finish(t, text);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(out.spokenComplete).toHaveBeenCalledOnce();
        expect(outcome(out)).toMatchObject({ spoken: 'Found four invoices.', missing: false });
    });

    it('says a different block once, and none of it before it is known to differ', () => {
        const { t, out } = tap();
        stream(t, ANSWER);
        commentary(t, ANSWER);
        t.agentEvent(event({ type: 'tool_start', tool: 'search_files' }));
        out.spokenPiece.mockClear();
        stream(t, '<spoken>Found four ');
        expect(out.spokenPiece).not.toHaveBeenCalled();
        stream(t, 'more, eight in all.</spoken> New table.');
        finish(t, '<spoken>Found four more, eight in all.</spoken> New table.');
        expect(spoken(out).trim()).toBe('Found four more, eight in all.');
        expect(out.spokenComplete).toHaveBeenCalledTimes(2);
        expect(shown(out)).toBe('New table.');
        expect(outcome(out)).toMatchObject({ spoken: 'Found four more, eight in all.', missing: false });
    });

    it('says a shorter block that only begins like the first, once it closes', () => {
        const { t, out } = tap();
        commentary(t, ANSWER);
        out.spokenPiece.mockClear();
        stream(t, '<spoken>Found four');
        expect(out.spokenPiece).not.toHaveBeenCalled();
        stream(t, '</spoken>');
        expect(spoken(out).trim()).toBe('Found four');
    });

    it.each([
        ['an empty answer', ''],
        ['an answer with no block', 'All ticked off.'],
    ])('counts the turn as answered after %s', (_, last) => {
        const { t, out } = tap();
        stream(t, ANSWER);
        commentary(t, ANSWER);
        finish(t, last);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(outcome(out)).toMatchObject({ spoken: 'Found four invoices.', missing: false, failed: false });
        expect(shown(out)).toBe(last || '| a | b |');
    });

    it('leaves an answer that only mentions the tags in code as detail', () => {
        const { t, out } = tap();
        const text = 'Wrap it in `<spoken>` tags.';
        stream(t, text);
        finish(t, text);
        expect(out.spokenPiece).not.toHaveBeenCalled();
        expect(shown(out)).toBe(text);
    });

    it('still speaks untagged commentary as a status line after an early answer', () => {
        const { t, out } = tap();
        commentary(t, ANSWER);
        t.agentEvent(event({ type: 'tool_start', tool: 'search_files' }));
        commentary(t, 'One more check.');
        expect(out.statusLine).toHaveBeenCalledExactlyOnceWith('One more check.');
    });

    it('says a retracted block again, as the model gave it again', () => {
        const { t, out } = tap();
        t.chunk(chunk(BLOCK));
        t.agentEvent(event({ type: 'status', status: 'warning', retracts_answer: true }));
        t.chunk(chunk(BLOCK));
        finish(t, BLOCK);
        expect(out.spokenPiece.mock.calls).toEqual([['Found four invoices.'], ['Found four invoices.']]);
    });

    it('keeps the block it said when a differing answer has none', () => {
        const { t, out } = tap();
        stream(t, ANSWER);
        finish(t, 'Something else entirely.');
        expect(outcome(out)).toMatchObject({ spoken: 'Found four invoices.', missing: false });
    });

    it('reports the block of an answer that differs from what streamed', () => {
        const { t, out } = tap();
        stream(t, 'Draft text');
        finish(t, ANSWER);
        expect(spoken(out)).toBe('Found four invoices.');
        expect(outcome(out)).toMatchObject({ spoken: 'Found four invoices.', missing: false });
        expect(shown(out)).toBe('| a | b |');
    });
});

describe('withVoiceTap', () => {
    it('lets the chat view see every event first, then the tap', () => {
        const order: string[] = [];
        const callbacks = {
            onChunk: () => order.push('view:chunk'),
            onAgentEvent: () => order.push('view:event'),
            onDone: () => order.push('view:done'),
            onError: () => order.push('view:error'),
        };
        const { t } = tap();
        vi.spyOn(t, 'chunk').mockImplementation(() => { order.push('tap:chunk'); });
        vi.spyOn(t, 'done').mockImplementation(() => { order.push('tap:done'); });
        const wrapped = withVoiceTap(callbacks, t);
        wrapped.onChunk(chunk('x'));
        wrapped.onDone({ type: 'done' } as StreamEvent);
        expect(order).toEqual(['view:chunk', 'tap:chunk', 'view:done', 'tap:done']);
    });

    it('hands a stream error to the tap in the words the chat uses', () => {
        const noop = () => {};
        const { t, out } = tap();
        withVoiceTap({ onChunk: noop, onAgentEvent: noop, onDone: noop, onError: noop }, t).onError(new TypeError('Failed to fetch'));
        expect(out.finished).toHaveBeenCalledWith(expect.objectContaining({ failed: true, reason: getT()('chatError.connection') }));
    });
});
