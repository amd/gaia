// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { SetupTest } from '../../../types';
import { TestStep, testHeading } from '../TestStep';
import { EMBED, GEMMA, QWEN, WHISPER, runStatus } from './fixtures';

const row = (job: SetupTest['job'], state: SetupTest['state'], over: Partial<SetupTest> = {}): SetupTest => ({
    job, subject: null, state, error: null, kind: null, seconds: null, ...over,
});

const NAMES = { [QWEN.id]: QWEN.name, [GEMMA.id]: GEMMA.name, [WHISPER.id]: WHISPER.name };

function show(tests: SetupTest[], state: 'verifying' | 'failed' | 'cancelled' = 'verifying', expected: SetupTest['job'][] = [], usersServer = false) {
    const handlers = { onRetry: vi.fn(), onChooseAnother: vi.fn(), onDownloadAgain: usersServer ? undefined : vi.fn() };
    render(
        <TestStep
            run={runStatus([], { state, tests })}
            expected={expected}
            names={NAMES}
            catalog={[QWEN, GEMMA, EMBED, WHISPER]}
            busy={false}
            {...handlers}
        />,
    );
    return handlers;
}

const rowOf = (name: RegExp) => screen.getByText(name).closest('li') as HTMLElement;

describe('the Test title', () => {
    const failed = (kind: string, more: object = {}) => testHeading(runStatus([], { state: 'failed', tests: [{ ...row('chat', 'failed'), kind, ...more } as never] }), []).title;

    it('says what went wrong', () => {
        expect(failed('memory')).toBe('setup.test.titleMemory');
        expect(failed('memory_in_use')).toBe('setup.test.titleMemory');
        expect(failed('memory', { cause: 'server_crashed' })).toBe('setup.test.titleFailed');
        expect(failed('agent', { job: 'agent', agent: 'gaiacpp' })).toBe('setup.test.titleNative');
        expect(failed('broken')).toBe('setup.test.titleFailed');
        expect(testHeading(runStatus([], { state: 'cancelled' }), []).title).toBe('setup.test.titleStopped');
        expect(testHeading(runStatus([], { state: 'verifying' }), []).title).toBe('setup.test.title');
    });
});

describe('Test step', () => {
    it('marks the next test as starting while the run is between tests, instead of all waiting', () => {
        show([row('server', 'passed'), row('embedding', 'passed')], 'verifying', ['server', 'embedding', 'agent']);
        const next = rowOf(/A real chat with GAIA/);
        expect(next).toHaveClass('is-running');
        expect(next).toHaveTextContent('Starting…');
        expect(next.querySelector('.status-ring.is-working')).not.toBeNull();
    });

    it('keeps the next test waiting once the run has stopped', () => {
        show([row('server', 'passed')], 'cancelled', ['server', 'agent']);
        expect(rowOf(/A real chat with GAIA/)).toHaveTextContent('Waiting');
    });

    it('names a cloud model by its name, not its provider-prefixed id', () => {
        show([row('agent', 'running', { subject: 'fireworks.deepseek-v4p1-flash' })], 'verifying', ['agent']);
        const chat = rowOf(/A real chat with GAIA/);
        expect(chat).toHaveTextContent('deepseek-v4p1-flash');
        expect(chat).not.toHaveTextContent('fireworks.');
    });

    it('shows one row per test with its model, state and time', () => {
        show([
            row('server', 'passed', { seconds: 0.4 }),
            row('chat', 'passed', { subject: QWEN.id, seconds: 12.6 }),
            row('vision', 'running', { subject: GEMMA.id }),
        ], 'verifying', ['server', 'chat', 'vision', 'embedding', 'agent']);
        expect(rowOf(/Model server answers/)).toHaveTextContent('Passed, 0 s');
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent(QWEN.name);
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent('Passed, 13 s');
        expect(rowOf(/Reading images/)).toHaveTextContent(GEMMA.name);
        expect(rowOf(/Reading images/)).toHaveTextContent('Running');
    });

    it('lists the tests still to come, and counts them in the total', () => {
        show([row('server', 'passed')], 'verifying', ['server', 'chat', 'agent']);
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent('Starting…');
        expect(rowOf(/A real chat with GAIA/)).toHaveTextContent('Waiting');
        expect(screen.getByText('Tests done: 1 of 3')).toBeInTheDocument();
        expect(screen.getByRole('progressbar', { name: 'Trying everything for real' })).toHaveAttribute('value', '33');
    });

    it('says a model is not on this PC rather than calling a skipped test a failure', () => {
        show([row('speech', 'skipped', { subject: WHISPER.id })]);
        expect(rowOf(/Speech to text/)).toHaveTextContent('Not on this PC');
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('offers nothing while the tests run', () => {
        show([row('chat', 'running', { subject: QWEN.id })]);
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(screen.queryByRole('button')).not.toBeInTheDocument();
    });

    it("shows a failed test's error on its row", () => {
        show([row('chat', 'failed', { subject: QWEN.id, kind: 'stuck', error: 'No answer in 120 seconds.' })], 'failed');
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent('Failed');
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent('No answer in 120 seconds.');
    });

    it('for a memory failure says to free memory, with no re-download', () => {
        const { onRetry, onChooseAnother } = show([row('chat', 'failed', { subject: QWEN.id, kind: 'memory', error: 'out of memory' })], 'failed');
        const alert = screen.getByRole('alert');
        expect(alert).toHaveTextContent("This PC doesn't have enough free memory right now.");
        expect(within(alert).queryByRole('button', { name: /Download .* again/ })).not.toBeInTheDocument();
        fireEvent.click(within(alert).getByRole('button', { name: 'Test again' }));
        expect(onRetry).toHaveBeenCalledTimes(1);
        fireEvent.click(within(alert).getByRole('button', { name: 'Choose another model' }));
        expect(onChooseAnother).toHaveBeenCalledTimes(1);
    });

    it.each<[SetupTest['kind'], NonNullable<SetupTest['cause']>, string]>([
        ['stuck', 'server_crashed', 'The model server stopped partway through the test. The model file is fine.'],
        ['memory', 'graphics_memory', "The model server couldn't get the graphics memory it needed. The model file is fine."],
    ])('for a %s model server (%s) names graphics memory and tests again first, with no re-download', (kind, cause, why) => {
        const { onRetry } = show([row('chat', 'failed', { subject: QWEN.id, kind, cause, error: 'backend_watchdog_reset' })], 'failed');
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent(why);
        const alert = screen.getByRole('alert');
        expect(alert).toHaveTextContent("Another program may be using this PC's graphics memory. Close it and test again, or choose a smaller model.");
        expect(within(alert).queryByRole('button', { name: /Download .* again/ })).not.toBeInTheDocument();
        const again = within(alert).getByRole('button', { name: 'Test again' });
        expect(again).toHaveClass('btn-primary');
        fireEvent.click(again);
        expect(onRetry).toHaveBeenCalledTimes(1);
    });

    it('offers no local model picker on a cloud setup', () => {
        render(
            <TestStep
                run={runStatus([], { state: 'failed', tests: [row('embedding', 'failed', { subject: EMBED.id, kind: 'memory', error: 'out of memory' })] })}
                expected={[]}
                names={NAMES}
                catalog={[QWEN, GEMMA, EMBED, WHISPER]}
                busy={false}
                onRetry={vi.fn()}
            />,
        );
        expect(screen.queryByRole('button', { name: 'Choose another model' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Test again' })).toBeInTheDocument();
    });

    it('for a broken model offers to download that model again', () => {
        const { onDownloadAgain } = show([row('chat', 'failed', { subject: QWEN.id, kind: 'broken', error: 'bad file' })], 'failed');
        const alert = screen.getByRole('alert');
        expect(alert).toHaveTextContent("GAIA isn't ready yet.");
        // One damaged model: its row names it, the button just says what it does.
        fireEvent.click(within(alert).getByRole('button', { name: 'Download it again' }));
        expect(onDownloadAgain).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Delete and download again' }));
        expect(onDownloadAgain).toHaveBeenCalledExactlyOnceWith(QWEN.id);
    });

    it.each<[SetupTest['kind'], string]>([
        ['answer', 'gave an empty or wrong answer'],
        ['window', 'less room for a conversation than GAIA needs'],
    ])('for a model that loaded but failed (%s) says why, and never offers to delete it', (kind, why) => {
        show([row('chat', 'failed', { subject: QWEN.id, kind, error: 'Empty response' })], 'failed');
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent(why);
        expect(screen.queryByRole('button', { name: /Download .*again/ })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Test again' })).toHaveClass('btn-primary');
    });

    it('shows how to enlarge a shared server window without opening Details', () => {
        show([row('chat', 'failed', { subject: QWEN.id, kind: 'window', error: '4096 < 8192' })], 'failed', [], true);
        const chat = rowOf(/Chat: loads and answers/);
        expect(within(chat).getByText(/Reload the model on your Lemonade server/)).toBeVisible();
        expect(chat).toHaveTextContent('at least 8,192 tokens per request');
        expect(chat).not.toHaveTextContent('Close other apps');
        expect(chat.querySelector('details')).not.toHaveAttribute('open');
    });

    it("on the user's own server, a broken model gets no re-download and no advice to download", () => {
        show([row('chat', 'failed', { subject: QWEN.id, kind: 'broken', error: 'bad file' })], 'failed', [], true);
        expect(rowOf(/Chat: loads and answers/)).toHaveTextContent("didn't load on your model server");
        expect(rowOf(/Chat: loads and answers/)).not.toHaveTextContent('Downloading it again');
        expect(screen.queryByRole('button', { name: /Download .*again/ })).not.toBeInTheDocument();
    });

    it('offers no re-download for a broken test with no model behind it', () => {
        show([row('agent', 'failed', { kind: 'broken', error: 'The agent did not answer.' })], 'failed');
        expect(screen.queryByRole('button', { name: /Download .* again/ })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Test again' })).toBeInTheDocument();
    });

    it('names the model the real chat ran on, and offers another when it got no answer', () => {
        show([row('agent', 'failed', { subject: GEMMA.id, kind: 'agent', error: 'no answer' })], 'failed');
        expect(rowOf(/A real chat with GAIA/)).toHaveTextContent(GEMMA.name);
        expect(screen.getByRole('button', { name: 'Choose another model' })).toBeInTheDocument();
    });

    it('offers no other model when the assistant itself is missing', () => {
        show([row('agent', 'failed', { subject: GEMMA.id, kind: 'missing', error: 'missing' })], 'failed');
        expect(screen.queryByRole('button', { name: 'Choose another model' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Test again' })).toBeInTheDocument();
    });

    it("doesn't block on an optional extra that failed while the run goes on", () => {
        show([
            row('chat', 'passed', { subject: QWEN.id }),
            row('speech', 'failed', { subject: WHISPER.id, kind: 'broken', error: 'no audio' }),
        ]);
        expect(rowOf(/Speech to text/)).toHaveTextContent('Failed');
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('gives no advice about an optional failure when something else stopped the run', () => {
        show([
            row('speech', 'failed', { subject: WHISPER.id, kind: 'memory', error: 'out of memory' }),
            row('voice', 'failed', { subject: WHISPER.id, kind: 'broken', error: 'no audio' }),
            row('chat', 'failed', { subject: QWEN.id, kind: 'stuck', error: 'timed out' }),
        ], 'failed');
        expect(screen.getByRole('alert')).toHaveTextContent("GAIA isn't ready yet.");
        expect(screen.queryByRole('button', { name: /Download .* again/ })).not.toBeInTheDocument();
    });

    // Product bug: a model that chats and reads images fails both tests and gets two identical buttons.
    it('offers one re-download when one model fails two tests', () => {
        show([
            row('chat', 'failed', { subject: QWEN.id, kind: 'broken', error: 'bad file' }),
            row('vision', 'failed', { subject: QWEN.id, kind: 'broken', error: 'bad file' }),
        ], 'failed');
        expect(screen.getAllByRole('button', { name: 'Download it again' })).toHaveLength(1);
    });

    it('names each model when more than one is damaged', () => {
        show([
            row('chat', 'failed', { subject: QWEN.id, kind: 'broken', error: 'bad file' }),
            row('vision', 'failed', { subject: GEMMA.id, kind: 'broken', error: 'bad file' }),
        ], 'failed');
        expect(screen.getByRole('button', { name: `Download ${QWEN.name} again` })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: `Download ${GEMMA.name} again` })).toBeInTheDocument();
    });
});

describe('a server that refuses GAIA\'s key (#10220)', () => {
    const refused = [row('chat', 'failed', { subject: QWEN.id, kind: 'refused', error: 'HTTP 403, admin_required' })];

    it('says the server refused the key, not that the model is damaged, and takes the admin key', async () => {
        const onAdminKey = vi.fn(() => Promise.resolve());
        render(<TestStep run={runStatus([], { state: 'failed', tests: refused })} expected={[]} names={NAMES} catalog={[QWEN]} busy={false} onRetry={vi.fn()} onAdminKey={onAdminKey} />);
        expect(screen.getByText(/refused GAIA's key/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Download it again/ })).not.toBeInTheDocument();
        const use = screen.getByRole('button', { name: 'Use this key and test again' });
        expect(use).toBeDisabled();
        fireEvent.change(screen.getByLabelText("The server's admin key"), { target: { value: ' admin-123 ' } });
        fireEvent.click(use);
        expect(onAdminKey).toHaveBeenCalledWith('admin-123');
    });

    it('asks for no key on GAIA\'s own server', () => {
        render(<TestStep run={runStatus([], { state: 'failed', tests: refused })} expected={[]} names={NAMES} catalog={[QWEN]} busy={false} onRetry={vi.fn()} />);
        expect(screen.queryByLabelText("The server's admin key")).not.toBeInTheDocument();
    });
});
