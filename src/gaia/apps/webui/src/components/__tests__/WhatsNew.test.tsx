// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The once-per-update What's new list. The backend decides when it is due
 * (tests/unit/test_ui_whats_new.py); these cover what the app does with that.
 */

import { StrictMode } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BUSY_RETRY_MS, FIRST_CHECK_MS, isWhatsNewPending, TYPING_QUIET_MS, WhatsNew } from '../WhatsNew';
import * as api from '../../services/api';
import * as whatsNew from '../../services/whatsNewApi';
import { useChatStore } from '../../stores/chatStore';
import { log } from '../../utils/logger';

vi.mock('../../services/whatsNewApi', () => ({ getWhatsNew: vi.fn(), markWhatsNewShown: vi.fn() }));

const mockedApi = vi.mocked(whatsNew);

const LIST: whatsNew.WhatsNewHighlights = {
    version: '0.28.0',
    url: 'https://amd-gaia.ai/docs/releases/v0.28.0',
    new: ['Choose Local or Cloud', 'Ask GAIA about GAIA'],
    fixed: ['gaia init passes on a low-memory PC'],
    more: 12,
};

const RELEASES_URL = 'https://amd-gaia.ai/docs/releases';
const due = (list = LIST, ...skipped: whatsNew.WhatsNewHighlights[]): whatsNew.WhatsNewStatus => ({
    due: true, version: list.version, releases: [list, ...skipped], earlier: 0, releases_url: RELEASES_URL,
});
const notDue = (version: string): whatsNew.WhatsNewStatus => ({
    due: false, version, releases: null, earlier: 0, releases_url: RELEASES_URL,
});
const dialog = () => screen.queryByRole('dialog');

async function advance(ms: number) {
    await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    mockedApi.markWhatsNewShown.mockResolvedValue({ shown: true });
    useChatStore.setState({ runningSessionIds: [], settingsSection: null, locale: 'en' });
});

afterEach(() => {
    vi.useRealTimers();
});

describe('WhatsNew', () => {
    it('shows the list once after an update to a final release, recorded before it shows', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);

        expect(mockedApi.markWhatsNewShown).toHaveBeenCalledTimes(1);
        expect(dialog()).not.toBeNull();
        expect(screen.getByText('GAIA 0.28.0')).toBeTruthy();
        expect(screen.getByText('Choose Local or Cloud')).toBeTruthy();
        expect(screen.getByText('gaia init passes on a low-memory PC')).toBeTruthy();
        const link = screen.getByRole('link', { name: 'More in the release notes' });
        expect(link.getAttribute('href')).toBe(LIST.url);

        fireEvent.click(screen.getByRole('button', { name: 'Got it' }));
        expect(dialog()).toBeNull();
        expect(isWhatsNewPending()).toBe(false);
    });

    it.each([
        ['after an update to a release candidate', '0.28.0rc3'],
        ['on a fresh install', '0.28.0'],
        ['once it has been shown', '0.28.0'],
    ])('shows nothing %s', async (_when, version) => {
        mockedApi.getWhatsNew.mockResolvedValue(notDue(version));
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS * 10);
        expect(mockedApi.getWhatsNew).toHaveBeenCalledTimes(1);
        expect(mockedApi.markWhatsNewShown).not.toHaveBeenCalled();
        expect(dialog()).toBeNull();
    });

    it('shows the final release\'s list after an update from its release candidate', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due({ ...LIST, version: '0.28.0', more: 0 }));
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        expect(screen.getByText('GAIA 0.28.0')).toBeTruthy();
        expect(screen.getByRole('link', { name: 'Read the release notes' })).toBeTruthy();
    });

    it('lists each release an update skipped, newest first, under its version', async () => {
        const skipped = { version: '0.27.2', url: 'https://amd-gaia.ai/docs/releases/v0.27.2', new: ['Pick a folder'], fixed: [], more: 0 };
        mockedApi.getWhatsNew.mockResolvedValue(due({ ...LIST, more: 0 }, skipped));
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);

        const titles = [...document.querySelectorAll('.whats-new-release-title')].map((el) => el.textContent);
        expect(titles).toEqual(['GAIA 0.28.0', 'GAIA 0.27.2']);
        expect(screen.getByText('Pick a folder')).toBeTruthy();
        expect(screen.getByRole('link', { name: 'Read the release notes' }).getAttribute('href')).toBe(LIST.url);
        expect(screen.queryByText(/earlier release/)).toBeNull();
    });

    it('shows one release without a heading per version', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        expect(document.querySelectorAll('.whats-new-release-title')).toHaveLength(0);
    });

    it('points at the release notes for the releases it leaves out', async () => {
        const skipped = { version: '0.27.2', url: 'u', new: ['Pick a folder'], fixed: [], more: 0 };
        mockedApi.getWhatsNew.mockResolvedValue({ ...due({ ...LIST, more: 0 }, skipped), earlier: 2 });
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        const link = screen.getByRole('link', { name: '2 earlier releases are in the release notes' });
        expect(link.getAttribute('href')).toBe(RELEASES_URL);
        expect(screen.getByRole('link', { name: 'More in the release notes' })).toBeTruthy();
    });

    it('stays quiet when another window showed it first', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        mockedApi.markWhatsNewShown.mockRejectedValue(new api.ApiError('settled', 409, 'settled', 'whats_new_settled'));
        const warn = vi.spyOn(log.ui, 'warn');
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        expect(dialog()).toBeNull();
        expect(warn).not.toHaveBeenCalled();
        expect(isWhatsNewPending()).toBe(false);
    });

    it('does not show and logs why when the check fails', async () => {
        mockedApi.getWhatsNew.mockRejectedValue(new api.ApiError('boom', 500, 'boom', 'whats_new_failed'));
        const warn = vi.spyOn(log.ui, 'warn');
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        expect(dialog()).toBeNull();
        expect(warn).toHaveBeenCalledWith(expect.stringContaining("What's new"), expect.anything());
    });

    it('never checks before setup is done', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        render(<WhatsNew ready={false} />);
        await advance(FIRST_CHECK_MS * 10);
        expect(mockedApi.getWhatsNew).not.toHaveBeenCalled();
    });

    it('waits while an answer runs, then shows it', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        useChatStore.setState({ runningSessionIds: ['s1'] });
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        expect(isWhatsNewPending()).toBe(true);
        expect(mockedApi.markWhatsNewShown).not.toHaveBeenCalled();
        expect(dialog()).toBeNull();

        useChatStore.setState({ runningSessionIds: [] });
        await advance(BUSY_RETRY_MS);
        expect(dialog()).not.toBeNull();
    });

    it('waits while another dialog is open or Settings is', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        const other = document.createElement('div');
        other.setAttribute('aria-modal', 'true');
        document.body.appendChild(other);
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS + BUSY_RETRY_MS);
        expect(dialog()).toBeNull();

        other.remove();
        useChatStore.setState({ settingsSection: 'general' as never });
        await advance(BUSY_RETRY_MS);
        expect(dialog()).toBeNull();

        useChatStore.setState({ settingsSection: null });
        await advance(BUSY_RETRY_MS);
        expect(dialog()).not.toBeNull();
    });

    it('waits while the user is typing', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS - 1000);
        fireEvent.keyDown(window, { key: 'a' });
        await advance(1000);
        expect(dialog()).toBeNull();
        await advance(Math.max(BUSY_RETRY_MS, TYPING_QUIET_MS));
        expect(dialog()).not.toBeNull();
    });

    it('checks and shows once under StrictMode, which runs effects twice', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        render(<StrictMode><WhatsNew ready /></StrictMode>);
        await advance(FIRST_CHECK_MS);
        expect(mockedApi.getWhatsNew).toHaveBeenCalledTimes(1);
        expect(mockedApi.markWhatsNewShown).toHaveBeenCalledTimes(1);
        expect(dialog()).not.toBeNull();
    });

    it('a setup re-check while it is open keeps it open', async () => {
        mockedApi.getWhatsNew.mockResolvedValueOnce(due()).mockResolvedValue(notDue('0.28.0'));
        const { rerender } = render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        rerender(<WhatsNew ready={false} />);
        rerender(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        expect(dialog()).not.toBeNull();
        expect(isWhatsNewPending()).toBe(true);
        expect(mockedApi.markWhatsNewShown).toHaveBeenCalledTimes(1);
    });

    it('closes on Escape', async () => {
        mockedApi.getWhatsNew.mockResolvedValue(due());
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        fireEvent.keyDown(document, { key: 'Escape' });
        expect(dialog()).toBeNull();
    });

    it('says the notes are in English in another language', async () => {
        useChatStore.setState({ locale: 'ar' });
        mockedApi.getWhatsNew.mockResolvedValue(due());
        render(<WhatsNew ready />);
        await advance(FIRST_CHECK_MS);
        expect(document.querySelector('.whats-new-note')).not.toBeNull();
        expect(document.querySelector('.whats-new-list bdi')?.getAttribute('lang')).toBe('en');
    });
});
