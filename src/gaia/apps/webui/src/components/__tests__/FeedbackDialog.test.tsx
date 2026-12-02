// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as feedbackApi from '../../services/feedbackApi';
import { useChatStore } from '../../stores/chatStore';
import { useFeedbackStore } from '../../stores/feedbackStore';
import { FeedbackDialog, MAX_FEEDBACK } from '../FeedbackDialog';

vi.mock('../../services/feedbackApi', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../services/feedbackApi')>();
    return { ...actual, sendFeedback: vi.fn(), previewFeedback: vi.fn() };
});
const mocked = vi.mocked(feedbackApi);

const open = (sessionId: string | null = null) => {
    act(() => {
        useChatStore.setState({ currentSessionId: sessionId, locale: 'en' });
        useFeedbackStore.setState({ open: true, prompted: false, error: null, draft: { message: '', kind: null, email: '', includeChat: false, includeLogs: false } });
    });
    return render(<FeedbackDialog />);
};
const box = () => screen.getByRole('textbox', { name: 'Your feedback' });
const sendBtn = () => screen.getByRole('button', { name: 'Send' });

beforeEach(() => vi.clearAllMocks());
afterEach(() => act(() => useFeedbackStore.setState({ open: false })));

describe('FeedbackDialog', () => {
    it('stays shut until something opens it', () => {
        render(<FeedbackDialog />);
        expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('offers email for help, opening the mail app', () => {
        open();
        const link = screen.getByRole('link', { name: 'Email gaia@amd.com' });
        expect(link).toHaveAttribute('href', 'mailto:gaia@amd.com');
    });

    it('sends nothing until there is a message', () => {
        open();
        expect(sendBtn()).toBeDisabled();
        fireEvent.change(box(), { target: { value: '   ' } });
        expect(sendBtn()).toBeDisabled();
        fireEvent.change(box(), { target: { value: 'It froze' } });
        expect(sendBtn()).toBeEnabled();
    });

    it('sends the message, kind and email, says thanks with the reference, and clears the draft', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 42, duplicate: false });
        open();
        fireEvent.click(screen.getByRole('button', { name: 'Bug' }));
        fireEvent.change(box(), { target: { value: 'The answer stopped halfway' } });
        fireEvent.change(screen.getByRole('textbox', { name: /Email/ }), { target: { value: ' me@example.com ' } });
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({
            message: 'The answer stopped halfway',
            kind: 'bug',
            email: 'me@example.com',
            session_id: null,
            include_transcript: false,
            locale: 'en',
        }));
        expect(await screen.findByText('Thanks! The GAIA team has your feedback.')).toBeInTheDocument();
        expect(screen.getByText('#42')).toBeInTheDocument();
        expect(useFeedbackStore.getState().draft.message).toBe('');
    });

    it('keeps the text and says why when sending fails', async () => {
        mocked.sendFeedback.mockRejectedValue(new Error('Couldn’t reach amd-gaia.ai to send feedback.'));
        open();
        fireEvent.change(box(), { target: { value: 'Keep me' } });
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(await screen.findByRole('alert')).toHaveTextContent('Not sent: Couldn’t reach amd-gaia.ai to send feedback.');
        expect(box()).toHaveValue('Keep me');
        expect(sendBtn()).toBeEnabled();
    });

    it('says a rate limit in plain words', async () => {
        const { ApiError } = await import('../../services/api');
        mocked.sendFeedback.mockRejectedValue(new ApiError('Not sent: Too much feedback', 429, 'Not sent: Too much feedback', null));
        open();
        fireEvent.change(box(), { target: { value: 'Again' } });
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(await screen.findByRole('alert')).toHaveTextContent('You’ve sent a lot of feedback just now. Try again in a few minutes.');
    });

    it('keeps a draft when closed by mistake', () => {
        const { unmount } = open();
        fireEvent.change(box(), { target: { value: 'Half written' } });
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(screen.queryByRole('dialog')).toBeNull();
        unmount();
        act(() => useFeedbackStore.getState().show());
        render(<FeedbackDialog />);
        expect(box()).toHaveValue('Half written');
    });

    it('offers the chat only when one is open, unticked, and sends it only when ticked', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 7, duplicate: false });
        const { unmount } = open(null);
        expect(screen.queryByRole('checkbox', { name: /Include this chat/ })).toBeNull();
        unmount();
        open('s-1');
        const check = screen.getByRole('checkbox', { name: /Include this chat/ });
        expect(check).not.toBeChecked();
        fireEvent.click(check);
        expect(screen.getByText(/Anything attached is deleted there after 90 days/)).toBeInTheDocument();
        fireEvent.change(box(), { target: { value: 'See the chat' } });
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ session_id: 's-1', include_transcript: true }));
    });

    it('sends with Ctrl+Enter', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 1, duplicate: false });
        open();
        fireEvent.change(box(), { target: { value: 'Quick one' } });
        await act(async () => { fireEvent.keyDown(box(), { key: 'Enter', ctrlKey: true }); });
        expect(mocked.sendFeedback).toHaveBeenCalledTimes(1);
    });

    it('refuses a message over the limit and shows the count', () => {
        open();
        fireEvent.change(box(), { target: { value: 'x'.repeat(MAX_FEEDBACK + 1) } });
        expect(sendBtn()).toBeDisabled();
        expect(box()).toHaveAttribute('aria-invalid', 'true');
        expect(screen.getByText(`${(MAX_FEEDBACK + 1).toLocaleString()} / ${MAX_FEEDBACK.toLocaleString()}`)).toBeInTheDocument();
    });

    it('shows exactly what is sent, including the chat when ticked', async () => {
        mocked.previewFeedback.mockResolvedValue({
            destination: 'https://amd-gaia.ai/api/feedback',
            meta: { app_version: '0.27.1', os: 'Windows 10.0.26200', model: 'Gemma-4-E4B-it-GGUF', locale: null },
            transcript: '--- user\nhello',
        });
        open('s-1');
        fireEvent.click(screen.getByRole('checkbox', { name: /Include this chat/ }));
        fireEvent.click(screen.getByRole('button', { name: 'See what’s sent' }));
        expect(await screen.findByText('https://amd-gaia.ai/api/feedback')).toBeInTheDocument();
        expect(screen.getByText('0.27.1')).toBeInTheDocument();
        expect(screen.getByText('Gemma-4-E4B-it-GGUF')).toBeInTheDocument();
        expect(screen.queryByText('Language')).toBeNull();
        expect(screen.getByText(/--- user/)).toBeInTheDocument();
        expect(mocked.previewFeedback).toHaveBeenCalledWith(expect.objectContaining({ session_id: 's-1', include_transcript: true }));
    });

    it('reporting an error opens it as a bug with the error and logs ticked, and sends them', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 9, duplicate: false });
        act(() => {
            useChatStore.setState({ currentSessionId: null, locale: 'en' });
            useFeedbackStore.setState({ open: false, error: null, draft: { message: '', kind: null, email: '', includeChat: false, includeLogs: false } });
            useFeedbackStore.getState().report('Model ran out of context');
        });
        render(<FeedbackDialog />);
        expect(screen.getByRole('button', { name: 'Bug' })).toHaveAttribute('aria-pressed', 'true');
        const logs = screen.getByRole('checkbox', { name: /Include this error and GAIA’s recent logs/ });
        expect(logs).toBeChecked();
        expect(screen.getByText(/Anything attached is deleted there after 90 days/)).toBeInTheDocument();
        fireEvent.change(box(), { target: { value: 'Happened twice' } });
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ kind: 'bug', include_logs: true, error: 'Model ran out of context' }));
    });

    it('sends no error when the logs are unticked', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 10, duplicate: false });
        act(() => useFeedbackStore.getState().report('Boom'));
        render(<FeedbackDialog />);
        fireEvent.click(screen.getByRole('checkbox', { name: /Include this error/ }));
        fireEvent.change(box(), { target: { value: 'x' } });
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ include_logs: false, error: null }));
    });

    it('says so when the details cannot be gathered', async () => {
        mocked.previewFeedback.mockRejectedValue(new Error('That chat no longer exists'));
        open('s-1');
        fireEvent.click(screen.getByRole('button', { name: 'See what’s sent' }));
        await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Couldn’t gather the details: That chat no longer exists'));
    });
});
