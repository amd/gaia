// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../services/api';
import * as feedbackApi from '../../services/feedbackApi';
import { useChatStore } from '../../stores/chatStore';
import { EMPTY_DRAFT, useFeedbackStore } from '../../stores/feedbackStore';
import type { FeedbackPreview, FeedbackRequest } from '../../types/api.gen';
import { copyText } from '../../utils/clipboard';
import { encodeJpeg } from '../../utils/feedbackImages';
import { FeedbackDialog, MAX_FEEDBACK, PREVIEW_DELAY_MS } from '../FeedbackDialog';

vi.mock('../../services/feedbackApi', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../services/feedbackApi')>();
    return { ...actual, sendFeedback: vi.fn(), previewFeedback: vi.fn() };
});
const mocked = vi.mocked(feedbackApi);
vi.mock('../../utils/clipboard', () => ({ copyText: vi.fn() }));
// jsdom draws nothing, so the redrawing itself is left to the browser tests.
vi.mock('../../utils/feedbackImages', async (importOriginal) => ({
    ...await importOriginal<typeof import('../../utils/feedbackImages')>(),
    encodeJpeg: vi.fn(async () => 'data:image/jpeg;base64,/9j/4AAQ'),
}));

const DETAILS = { app_version: '0.28.2', os: 'Windows 11 (AMD64)', harness: 'gaiacpp', surface: 'browser' };
let tokens = 0;
/** Like the backend: the preview holds only what was asked for. */
const reply = (req: FeedbackRequest, extra: Partial<FeedbackPreview> = {}): FeedbackPreview => {
    const meta = Object.fromEntries(Object.entries(DETAILS).filter(([k]) => !(req.leave_out as string[]).includes(k)));
    const message = req.message.trim();
    return {
        destination: 'https://amd-gaia.ai/api/feedback',
        payload: {
            ...(message ? { message } : {}),
            meta,
            ...(req.include_transcript ? { transcript: '--- user\nhello' } : {}),
            ...(req.include_logs || req.error ? { logs: `${req.error ? `Error shown:\n${req.error}` : ''}${req.include_logs ? '\n--- gaia log' : ''}` } : {}),
            ...(req.include_system ? { system: 'PC\n- Memory: 64 GB' } : {}),
        },
        details: DETAILS,
        blocked: null,
        token: message ? `tok-${++tokens}` : null,
        ...extra,
    };
};
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(PREVIEW_DELAY_MS + 10); });
const open = async (sessionId: string | null = null) => {
    act(() => {
        useChatStore.setState({ currentSessionId: sessionId, draftInternet: true, locale: 'en' });
        useFeedbackStore.setState({ open: true, error: null, draft: EMPTY_DRAFT, files: [], shot: null });
    });
    const view = render(<FeedbackDialog />);
    await settle();
    return view;
};
const box = () => screen.getByRole('textbox', { name: 'Your feedback' });
const button = (name: string | RegExp) => screen.getByRole('button', { name });
const type = (text: string) => fireEvent.change(box(), { target: { value: text } });
const press = async (name: string) => { await act(async () => { fireEvent.click(button(name)); }); };
const lastAsked = () => mocked.previewFeedback.mock.lastCall![0];

beforeEach(() => {
    vi.resetAllMocks();
    localStorage.clear();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocked.previewFeedback.mockImplementation(async (req) => reply(req));
    mocked.sendFeedback.mockResolvedValue({ id: 42, duplicate: false });
});
afterEach(() => { vi.useRealTimers(); act(() => useFeedbackStore.setState({ open: false, draft: EMPTY_DRAFT, error: null, files: [], shot: null })); });

describe('FeedbackDialog', () => {
    it('stays shut, and asks the backend nothing, until something opens it', async () => {
        render(<FeedbackDialog />);
        await settle();
        expect(screen.queryByRole('dialog')).toBeNull();
        expect(mocked.previewFeedback).not.toHaveBeenCalled();
    });

    it('sends the previewed snapshot, says thanks with the reference, and clears the draft', async () => {
        await open();
        fireEvent.click(button('Bug'));
        type('The answer stopped halfway');
        fireEvent.change(screen.getByRole('textbox', { name: /Email/ }), { target: { value: ' me@example.com ' } });
        await settle();
        expect(lastAsked()).toMatchObject({ message: 'The answer stopped halfway', kind: 'bug', email: 'me@example.com' });
        await press('Send');
        expect(mocked.sendFeedback).toHaveBeenCalledExactlyOnceWith(`tok-${tokens}`, null, []);
        expect(screen.getByText('Thanks! The GAIA team has your feedback.')).toBeInTheDocument();
        expect(screen.getByText('#42')).toBeInTheDocument();
        expect(useFeedbackStore.getState().draft).toEqual(EMPTY_DRAFT);
    });

    it('waits for words, and for a message within the limit', async () => {
        await open();
        expect(button('Send')).toBeDisabled();
        type('   ');
        expect(button('Send')).toBeDisabled();
        // An emoji is one character, as the intake counts it.
        type('😀'.repeat(MAX_FEEDBACK));
        expect(button('Send')).toBeEnabled();
        type('😀'.repeat(MAX_FEEDBACK) + 'ب');
        expect(button('Send')).toBeDisabled();
        expect(box()).toHaveAttribute('aria-invalid', 'true');
        expect(screen.getByText('5,001 / 5,000')).toBeInTheDocument();
    });

    it('counts and previews the pasted text the inbox will keep', async () => {
        await open();
        const message = '😀'.repeat(MAX_FEEDBACK);
        type('\uFEFF ' + message + '\n');
        await settle();
        expect(button('Send')).toBeEnabled();
        expect(screen.getByText('5,000 / 5,000')).toBeInTheDocument();
        expect(mocked.previewFeedback).toHaveBeenLastCalledWith(expect.objectContaining({ message }));
    });

    it('sends with Ctrl+Enter, once however often it is pressed', async () => {
        mocked.sendFeedback.mockReturnValue(new Promise(() => {}));
        await open();
        type('Quick one');
        await settle();
        await act(async () => {
            for (let i = 0; i < 3; i++) fireEvent.keyDown(box(), { key: 'Enter', ctrlKey: true });
        });
        fireEvent.click(button('Sending…'));
        expect(mocked.sendFeedback).toHaveBeenCalledTimes(1);
    });

    describe('what goes with it', () => {
        it('shows each app detail as sent and attaches nothing else', async () => {
            await open('s-1');
            for (const name of ['GAIA 0.28.2', 'Windows 11 (AMD64)', 'gaiacpp', 'Web browser']) expect(button(name)).toHaveAttribute('aria-pressed', 'true');
            for (const name of ['This chat', 'Recent logs', 'PC specs and settings']) expect(button(name)).toHaveAttribute('aria-pressed', 'false');
            expect(lastAsked()).toMatchObject({ include_transcript: false, include_logs: false, include_system: false, error: null });
        });

        it('leaves out a detail, and can add it back', async () => {
            await open();
            await press('Windows 11 (AMD64)');
            await settle();
            expect(lastAsked().leave_out).toEqual(['os']);
            expect(button('Windows 11 (AMD64)')).toHaveAttribute('aria-pressed', 'false');
            await press('Windows 11 (AMD64)');
            await settle();
            expect(lastAsked().leave_out).toEqual([]);
        });

        it('shows an attachment word for word, and holds Send until it has', async () => {
            await open('s-1');
            type('See the chat');
            await settle();
            expect(button('Send')).toBeEnabled();
            await press('This chat');
            expect(button('Send')).toBeDisabled();
            await settle();
            expect(screen.getByRole('region', { name: 'This chat' })).toHaveTextContent('--- user hello');
            expect(button('Send')).toBeEnabled();
        });

        it('never carries an added chat over to a different one', async () => {
            await open('chat-a');
            await press('This chat');
            act(() => useChatStore.setState({ currentSessionId: 'chat-b' }));
            await settle();
            expect(button('This chat')).toHaveAttribute('aria-pressed', 'false');
            expect(lastAsked()).toMatchObject({ session_id: 'chat-b', include_transcript: false });
        });

        it('offers no chat when none is open', async () => {
            await open(null);
            expect(screen.queryByRole('button', { name: 'This chat' })).toBeNull();
        });

        it.each([false, true])('asks before sending a masked message (preview ready: %s)', async (ready) => {
            const masked = (req: FeedbackRequest) => {
                const p = reply(req);
                return { ...p, payload: { ...p.payload, message: 'Key [redacted]' } };
            };
            await open();
            mocked.previewFeedback.mockImplementation(async (req) => masked(req));
            type('Key sk-secret');
            if (ready) await settle();
            await press('Send');
            expect(mocked.sendFeedback).not.toHaveBeenCalled();
            expect(screen.getByText('Look over what will be sent, then press Send again.')).toBeInTheDocument();
            expect(screen.getByRole('region', { name: 'Your message, as it will be sent' })).toHaveTextContent('Key [redacted]');
            await press('Send');
            expect(mocked.sendFeedback).toHaveBeenCalledTimes(1);
        });

        it('asks again after editing a masked message', async () => {
            await open();
            mocked.previewFeedback.mockImplementation(async (req) => {
                const p = reply(req);
                return { ...p, payload: { ...p.payload, message: 'Key [redacted]' } };
            });
            type('Key one');
            await press('Send');
            type('Key two');
            await settle();
            expect(screen.queryByText('Look over what will be sent, then press Send again.')).toBeNull();
            await press('Send');
            expect(mocked.sendFeedback).not.toHaveBeenCalled();
            await press('Send');
            expect(mocked.sendFeedback).toHaveBeenCalledExactlyOnceWith(`tok-${tokens}`, null, []);
        });

        it('shows markup as text', async () => {
            const hostile = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
            mocked.previewFeedback.mockImplementation(async (req) => {
                const p = reply(req);
                return { ...p, payload: { ...p.payload, logs: hostile } };
            });
            await open();
            await press('Recent logs');
            await settle();
            expect(screen.getByRole('region', { name: 'Recent logs' })).toHaveTextContent(hostile);
            expect(document.querySelector('.feedback img, .feedback script')).toBeNull();
        });

        it('holds an attachment that could not be read, but not the words alone', async () => {
            await open('s-1');
            mocked.previewFeedback.mockImplementation(async (req) => {
                if (req.include_transcript) throw new Error('That chat no longer exists');
                return reply(req);
            });
            type('x');
            await press('This chat');
            await settle();
            expect(screen.getByRole('alert')).toHaveTextContent('Couldn’t gather the details: That chat no longer exists');
            expect(button('Send')).toBeDisabled();
            await press('This chat');
            await settle();
            expect(button('Send')).toBeEnabled();
        });
    });

    describe('files', () => {
        const add = async (...files: File[]) => {
            const input = document.querySelector<HTMLInputElement>('.feedback input[type="file"]')!;
            await act(async () => { fireEvent.change(input, { target: { files } }); });
            await vi.waitFor(() => expect(screen.queryByText('Adding…')).toBeNull());
        };
        const text = (name: string, content = 'hello') => new File([content], name, { type: 'text/plain' });
        const JPEG = 'data:image/jpeg;base64,/9j/4AAQ';

        it('sends what is listed, beside the snapshot', async () => {
            await open();
            type('See the log');
            await settle();
            await add(text('app.log'), new File([new Uint8Array([1])], 'photo.png', { type: 'image/png' }));
            expect(screen.getByText('app.log')).toBeInTheDocument();
            // Redrawn as a JPEG, and named for what it now is.
            expect(screen.getByText('photo.jpg')).toBeInTheDocument();
            expect(screen.getByText(/Check your files and screenshots before sending/)).toBeInTheDocument();
            await press('Send');
            expect(mocked.sendFeedback).toHaveBeenCalledExactlyOnceWith(`tok-${tokens}`, null, [
                { name: 'app.log', data: btoa('hello') },
                { name: 'photo.jpg', data: '/9j/4AAQ' },
            ]);
            expect(useFeedbackStore.getState().files).toEqual([]);
        });

        it('takes a pasted image, enlarges it and removes it', async () => {
            await open();
            const file = new File([new Uint8Array([1])], 'image.png', { type: 'image/png' });
            await act(async () => { fireEvent.paste(box(), { clipboardData: { files: [file], getData: () => '' } }); });
            await vi.waitFor(() => expect(screen.getByText('image.jpg')).toBeInTheDocument());
            expect(document.querySelector('.feedback-large')).toBeNull();
            await press('Show image.jpg larger');
            expect(screen.getByRole('img', { name: 'image.jpg' })).toHaveAttribute('src', JPEG);
            await press('Remove image.jpg');
            expect(screen.queryByText('image.jpg')).toBeNull();
        });

        it('leaves pasted text alone when a picture comes with it', async () => {
            await open();
            const file = new File([new Uint8Array([1])], 'image.png', { type: 'image/png' });
            await act(async () => { fireEvent.paste(box(), { clipboardData: { files: [file], getData: () => 'cells' } }); });
            expect(useFeedbackStore.getState().files).toEqual([]);
        });

        const dropImage = async () => {
            const image = new File(['png'], 'old.png', { type: 'image/png' });
            await act(async () => { fireEvent.drop(screen.getByRole('dialog'), { dataTransfer: { types: ['Files'], files: [image] } }); });
        };

        it.each(['succeeds', 'fails'])('ignores a previous report’s file when reading it %s late', async (outcome) => {
            await open();
            let finish!: () => void;
            vi.mocked(encodeJpeg).mockImplementationOnce(() => new Promise((resolve, reject) => {
                finish = () => outcome === 'succeeds' ? resolve(JPEG) : reject(new Error('old file'));
            }));
            await dropImage();
            expect(encodeJpeg).toHaveBeenCalledTimes(1);
            act(() => {
                useFeedbackStore.getState().hide();
                useFeedbackStore.getState().report('Different failure');
            });
            type('A new report');
            await settle();
            expect(button('Send')).toBeEnabled();
            await act(async () => { finish(); });
            expect(useFeedbackStore.getState().files).toEqual([]);
            expect(screen.queryByRole('alert')).toBeNull();
            expect(button('Send')).toBeEnabled();
        });

        it('ignores files dropped on the receipt', async () => {
            await open();
            type('Done');
            await settle();
            await press('Send');
            expect(screen.getByText('#42')).toBeInTheDocument();
            await dropImage();
            expect(encodeJpeg).not.toHaveBeenCalled();
            expect(useFeedbackStore.getState().files).toEqual([]);
        });

        it('takes a dropped file', async () => {
            await open();
            await act(async () => { fireEvent.drop(screen.getByRole('dialog'), { dataTransfer: { types: ['Files'], files: [text('notes.md')] } }); });
            await vi.waitFor(() => expect(screen.getByText('notes.md')).toBeInTheDocument());
        });

        it.each([
            ['another type', () => [text('page.html')], 'page.html can’t be added'],
            ['a file that isn’t text', () => [new File([new Uint8Array([0xff, 0xfe, 0])], 'a.txt')], 'a.txt can’t be added'],
            ['an empty file', () => [text('empty.txt', '')], 'Couldn’t read empty.txt'],
            ['one too big', () => [text('big.log', 'x'.repeat(1_500_001))], 'big.log is too big'],
            ['a fifth', () => ['1', '2', '3', '4', '5'].map((n) => text(`${n}.txt`)), 'A report takes up to 4 files'],
        ])('says why it refuses %s', async (_what, files, words) => {
            await open();
            await add(...files());
            expect(screen.getByRole('alert')).toHaveTextContent(words);
        });
    });

    describe('screenshot', () => {
        const URL = 'data:image/jpeg;base64,/9j/4AAQ';
        const desktop = (captureWindow: () => Promise<string>) => vi.stubGlobal('gaiaAPI', { feedback: { captureWindow } });
        afterEach(() => vi.unstubAllGlobals());
        const show = async () => {
            useChatStore.setState({ currentSessionId: null, draftInternet: true, locale: 'en' });
            render(<FeedbackDialog />);
            act(() => useFeedbackStore.getState().show());
            await vi.waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument());
            await settle();
        };

        it('ignores a late screenshot after another report opens', async () => {
            let finish!: (url: string) => void;
            const capture = vi.fn(() => new Promise<string>((resolve) => { finish = resolve; }));
            desktop(capture);
            act(() => useFeedbackStore.getState().report('Old error', true));
            await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(1));
            vi.unstubAllGlobals();
            act(() => useFeedbackStore.getState().report('New error'));
            await act(async () => { finish(URL); });
            expect(useFeedbackStore.getState()).toMatchObject({ open: true, error: 'New error', shot: null });
        });

        it('discards a capture when the user changes chats before it finishes', async () => {
            let finish!: (url: string) => void;
            const capture = vi.fn(() => new Promise<string>((resolve) => { finish = resolve; }));
            desktop(capture);
            act(() => {
                useChatStore.setState({ currentSessionId: 'old-chat' });
                useFeedbackStore.getState().show();
            });
            await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(1));
            act(() => useChatStore.setState({ currentSessionId: 'new-chat' }));
            await act(async () => { finish(URL); });
            expect(useFeedbackStore.getState()).toMatchObject({ open: false, shot: null });
        });

        it('is taken before the dialog opens, and goes only when ticked', async () => {
            const capture = vi.fn(async () => {
                expect(screen.queryByRole('dialog')).toBeNull();
                return URL;
            });
            desktop(capture);
            await show();
            expect(capture).toHaveBeenCalledTimes(1);
            const tick = screen.getByRole('checkbox', { name: 'Include a screenshot of GAIA' });
            expect(tick).not.toBeChecked();
            expect(useFeedbackStore.getState().files).toEqual([]);
            type('Looks wrong');
            await settle();
            fireEvent.click(tick);
            expect(screen.getByText('gaia-window.jpg')).toBeInTheDocument();
            await press('Send');
            expect(mocked.sendFeedback).toHaveBeenCalledExactlyOnceWith(`tok-${tokens}`, null, [{ name: 'gaia-window.jpg', data: '/9j/4AAQ' }]);
            expect(useFeedbackStore.getState().shot).toBeNull();
        });

        it('is not offered in a browser, or when the capture fails', async () => {
            await open();
            expect(screen.queryByRole('checkbox')).toBeNull();
            act(() => useFeedbackStore.getState().hide());
            desktop(async () => { throw new Error('nothing on screen'); });
            act(() => useFeedbackStore.getState().show());
            await vi.waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument());
            expect(screen.queryByRole('checkbox')).toBeNull();
        });
    });

    it('says when a saved key could not be checked for', async () => {
        mocked.previewFeedback.mockImplementation(async (req) => reply(req, { key_unread: true }));
        await open();
        expect(screen.getByText(/couldn’t read its saved model server key/)).toBeInTheDocument();
    });

    describe('when it cannot be sent', () => {
        const failWith = async (status: number, detail = 'x') => {
            mocked.sendFeedback.mockRejectedValue(new ApiError(detail, status, detail, null));
            await open();
            type('Keep me 🙂');
            await settle();
            await press('Send');
        };

        it.each([
            [403, 'company network refused the connection'],
            [413, 'can’t take files right now'],
            [429, 'You’ve sent a lot of feedback'],
            [501, 'inbox isn’t open yet'],
            [502, 'Couldn’t reach the GAIA team'],
            [503, 'isn’t taking feedback right now'],
            [400, 'Not sent: message is required'],
        ])('says why for %i and keeps the text', async (status, words) => {
            await failWith(status, 'message is required');
            expect(screen.getByRole('alert')).toHaveTextContent(words);
            expect(box()).toHaveValue('Keep me 🙂');
            expect(button('Copy text')).toBeInTheDocument();
            const github = screen.queryByRole('link', { name: 'Report on GitHub' });
            expect(!!github).toBe([403, 501, 503].includes(status));
            await settle();
            expect(button('Send')).toBeEnabled();
        });

        it.each([501, 503])('copies only the reviewed message after a %i and waits for edits', async (status) => {
            await open();
            vi.mocked(copyText).mockResolvedValue(undefined);
            mocked.sendFeedback.mockRejectedValue(new ApiError('Unavailable', status, 'Unavailable', null));
            mocked.previewFeedback.mockImplementation(async (req) => {
                const p = reply(req);
                return { ...p, payload: { ...p.payload, message: 'Folder [hidden]' } };
            });
            type('Folder private');
            await settle();
            await press('Send');
            await press('Send');
            expect(button('Copy text')).toBeEnabled();
            type('Folder changed');
            expect(button('Copy text')).toBeDisabled();
            await settle();
            await press('Copy text');
            expect(copyText).toHaveBeenCalledExactlyOnceWith('Folder [hidden]');
            expect(box()).toHaveValue('Folder changed');
        });

        it('keeps the text across a restart, but not what was attached', async () => {
            await open('s-1');
            type('Half written');
            await press('Recent logs');
            vi.resetModules();
            const fresh = await import('../../stores/feedbackStore');
            expect(fresh.useFeedbackStore.getState().draft).toEqual({ ...EMPTY_DRAFT, message: 'Half written' });
        });

        it.each([
            ['local_only', 'Local only is on'],
            ['offline', 'GAIA is set to Offline'],
        ] as const)('names the %s setting and opens it', async (blocked, words) => {
            mocked.previewFeedback.mockImplementation(async (req) => reply(req, { blocked }));
            await open();
            type('x');
            await settle();
            expect(screen.getByText(new RegExp(words))).toBeInTheDocument();
            expect(button('Send')).toBeDisabled();
            const openSettings = vi.fn();
            act(() => useChatStore.setState({ openSettings }));
            await press('Open Privacy settings');
            expect(openSettings).toHaveBeenCalledWith('privacy');
            expect(useFeedbackStore.getState().draft.message).toBe('x');
        });

        it('sends nothing from a new chat with Internet off', async () => {
            await open();
            act(() => useChatStore.setState({ draftInternet: false }));
            type('x');
            await settle();
            // The chat isn't on the backend yet, so only the app knows.
            expect(screen.getByText(/Internet is off for this chat/)).toBeInTheDocument();
            expect(button('Send')).toBeDisabled();
        });

        it('asks to look again when the snapshot expired', async () => {
            await failWith(410);
            expect(screen.getByText('Look over what will be sent, then press Send again.')).toBeInTheDocument();
        });

        it('refuses a mistyped email before anything goes', async () => {
            await open();
            type('x');
            fireEvent.change(screen.getByRole('textbox', { name: /Email/ }), { target: { value: 'me@' } });
            await settle();
            await press('Send');
            expect(screen.getByRole('alert')).toHaveTextContent('doesn’t look like an email address');
            expect(mocked.sendFeedback).not.toHaveBeenCalled();
        });
    });

    it('shows the reference if the send finishes after closing the window', async () => {
        let sent!: (value: { id: number; duplicate: boolean }) => void;
        mocked.sendFeedback.mockReturnValue(new Promise((resolve) => { sent = resolve; }));
        await open();
        type('Closing early');
        await settle();
        await press('Send');
        fireEvent.click(within(screen.getByRole('dialog')).getAllByRole('button', { name: 'Close' })[0]);
        await act(async () => { sent({ id: 203, duplicate: false }); });
        expect(screen.getByRole('status')).toHaveTextContent('Reference #203');
        expect(screen.getByText('#203')).toHaveAttribute('dir', 'ltr');
    });

    it('says how a send ended after the window was closed', async () => {
        let fail!: (e: unknown) => void;
        mocked.sendFeedback.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
        await open();
        type('Closing early');
        await settle();
        await press('Send');
        fireEvent.click(within(screen.getByRole('dialog')).getAllByRole('button', { name: 'Close' })[0]);
        expect(screen.queryByRole('dialog')).toBeNull();
        await act(async () => { fail(new ApiError('x', 502, 'x', null)); });
        expect(screen.getByRole('alert')).toHaveTextContent('Your feedback wasn’t sent. The text is kept.');
        await press('Open it');
        expect(box()).toHaveValue('Closing early');
        expect(screen.getByRole('alert')).toHaveTextContent('Couldn’t reach the GAIA team');
    });

    describe('Report this', () => {
        const report = async (error: string) => {
            act(() => {
                useChatStore.setState({ currentSessionId: null, draftInternet: true, locale: 'en' });
                useFeedbackStore.getState().report(error);
            });
            render(<FeedbackDialog />);
            await settle();
        };

        it('opens as a bug with nothing from the chat in it', async () => {
            await report('Model ran out of context');
            expect(screen.getByRole('heading', { name: 'Report this problem' })).toBeInTheDocument();
            expect(button('Bug')).toHaveAttribute('aria-pressed', 'true');
            expect(box()).toHaveValue('');
            expect(button('The error')).toHaveAttribute('aria-pressed', 'false');
            expect(button('Recent logs')).toHaveAttribute('aria-pressed', 'false');
            expect(lastAsked()).toMatchObject({ include_logs: false, error: null });
        });

        it('adds the reported error alone, or above the logs', async () => {
            await report('Boom\nline 2');
            await press('The error');
            await settle();
            expect(lastAsked()).toMatchObject({ include_logs: false, error: 'Boom\nline 2' });
            expect(screen.getByRole('region', { name: 'The error' })).toHaveTextContent('Boom line 2');
            await press('The error');
            await press('Recent logs');
            await settle();
            expect(lastAsked()).toMatchObject({ include_logs: true, error: null });
            expect(screen.getByRole('region', { name: 'Recent logs' })).not.toHaveTextContent('Boom');
            await press('The error');
            await settle();
            expect(lastAsked()).toMatchObject({ include_logs: true, error: 'Boom\nline 2' });
            expect(screen.getByRole('region', { name: 'Error and recent logs' })).toBeInTheDocument();
        });

        it('shows the error already in it when the app offered to report it', async () => {
            act(() => {
                useChatStore.setState({ currentSessionId: null, draftInternet: true, locale: 'en' });
                useFeedbackStore.getState().report('Crash in the sidebar', true);
            });
            render(<FeedbackDialog />);
            await settle();
            expect(button('The error')).toHaveAttribute('aria-pressed', 'true');
            expect(screen.getByRole('region', { name: 'The error' })).toHaveTextContent('Crash in the sidebar');
            expect(mocked.sendFeedback).not.toHaveBeenCalled();
        });

        it('starts a new report without the previous attachments and keeps omissions', async () => {
            act(() => useFeedbackStore.getState().edit({
                message: 'Half written', chatId: 'chat-a', logs: true, system: true, leaveOut: ['os'],
            }));
            await report('A different problem');
            expect(box()).toHaveValue('Half written');
            expect(useFeedbackStore.getState().draft.chatId).toBeNull();
            expect(lastAsked()).toMatchObject({
                include_logs: false, include_system: false, include_transcript: false, error: null, leave_out: ['os'],
            });
        });

        it('keeps a message already being written', async () => {
            act(() => useFeedbackStore.getState().edit({ message: 'Half written' }));
            await report('Boom');
            expect(box()).toHaveValue('Half written');
        });
    });
});
