// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** GAIA's own folder picker, used by the web version: hidden folders stay out of the way. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FolderPicker } from '../FolderPicker';
import * as api from '../../../services/api';
import { useChatStore } from '../../../stores/chatStore';
import type { BrowseResponse, FileEntry } from '../../../types';

vi.mock('../../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../../services/api')>();
    return {
        ...actual,
        browseFiles: vi.fn(),
    };
});

const folder = (name: string): FileEntry => ({
    name, path: `/home/u/${name}`, type: 'folder', size: 0, extension: null, modified: null,
} as FileEntry);

const listing = (entries: FileEntry[], current_path = '/home/u'): BrowseResponse => ({
    current_path, parent_path: null, entries, quick_links: [],
} as BrowseResponse);

const list = () => screen.getByRole('list');

beforeEach(() => vi.clearAllMocks());
afterEach(() => {
    act(() => useChatStore.getState().setLocale('en'));
    localStorage.removeItem('gaia-chat-locale');
});

describe('FolderPicker', () => {
    it('hides dot folders until Show hidden is on', async () => {
        vi.mocked(api.browseFiles).mockResolvedValue(listing([folder('.config'), folder('Documents')]));
        render(<FolderPicker onPick={vi.fn()} onClose={vi.fn()} />);

        expect(await within(list()).findByRole('button', { name: 'Documents' })).toBeInTheDocument();
        expect(within(list()).queryByRole('button', { name: '.config' })).not.toBeInTheDocument();
        const toggle = screen.getByRole('checkbox', { name: 'Show hidden' });
        expect(toggle).not.toBeChecked();

        fireEvent.click(toggle);
        expect(within(list()).getByRole('button', { name: '.config' })).toBeInTheDocument();

        fireEvent.click(toggle);
        expect(within(list()).queryByRole('button', { name: '.config' })).not.toBeInTheDocument();
    });

    it('says a folder has only hidden folders instead of calling it empty', async () => {
        vi.mocked(api.browseFiles).mockResolvedValue(listing([folder('.cache')]));
        render(<FolderPicker onPick={vi.fn()} onClose={vi.fn()} />);

        expect(await screen.findByText('Only hidden folders here. Turn on Show hidden to see them.')).toBeInTheDocument();
        expect(screen.queryByText('No folders inside.')).not.toBeInTheDocument();
    });

    it('still says a folder is empty when it has no folders at all', async () => {
        vi.mocked(api.browseFiles).mockResolvedValue(listing([]));
        render(<FolderPicker onPick={vi.fn()} onClose={vi.fn()} />);

        expect(await screen.findByText('No folders inside.')).toBeInTheDocument();
    });

    it('never uses the old folder for an edited path, even if an earlier read finishes late', async () => {
        let finish!: (response: BrowseResponse) => void;
        vi.mocked(api.browseFiles)
            .mockResolvedValueOnce(listing([folder('First')]))
            .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }))
            .mockRejectedValueOnce(new Error('Folder unavailable'));
        const onPick = vi.fn();
        render(<FolderPicker onPick={onPick} onClose={vi.fn()} />);
        fireEvent.click(await screen.findByRole('button', { name: 'First' }));
        await waitFor(() => expect(finish).toBeTypeOf('function'));
        const input = screen.getByLabelText('Folder path');
        const use = screen.getByRole('button', { name: 'Use this folder' });
        expect(use).toBeDisabled();
        fireEvent.change(input, { target: { value: '/home/u/Second' } });
        await act(async () => finish(listing([], '/home/u/First')));
        expect(input).toHaveValue('/home/u/Second');
        expect(use).toBeDisabled();
        fireEvent.click(screen.getByRole('button', { name: 'Go' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Folder unavailable');
        expect(use).toBeDisabled();
        fireEvent.click(use);
        expect(onPick).not.toHaveBeenCalled();
    });

    it('goes into a hidden folder by its typed path and uses it', async () => {
        vi.mocked(api.browseFiles).mockImplementation(async (path?: string) =>
            path ? listing([], path) : listing([folder('.ssh')]));
        const onPick = vi.fn();
        render(<FolderPicker onPick={onPick} onClose={vi.fn()} />);

        const input = await screen.findByLabelText('Folder path');
        await waitFor(() => expect(input).toHaveValue('/home/u'));
        fireEvent.change(input, { target: { value: '/home/u/.ssh' } });
        fireEvent.click(screen.getByRole('button', { name: 'Go' }));
        await waitFor(() => expect(api.browseFiles).toHaveBeenLastCalledWith('/home/u/.ssh'));
        await waitFor(() => expect(input).toHaveValue('/home/u/.ssh'));

        fireEvent.click(screen.getByRole('button', { name: 'Use this folder' }));
        expect(onPick).toHaveBeenCalledWith('/home/u/.ssh');
    });

    it('says why a folder cannot be used and disables Use this folder', async () => {
        const why = "GAIA can't be given /home/u: it is your home directory. Pick a narrower folder.";
        vi.mocked(api.browseFiles).mockResolvedValue({ ...listing([folder('Documents')]), folder_refusal: why });
        const onPick = vi.fn();
        render(<FolderPicker onPick={onPick} onClose={vi.fn()} />);

        expect(await screen.findByText(why)).toBeInTheDocument();
        const use = screen.getByRole('button', { name: 'Use this folder' });
        expect(use).toBeDisabled();
        fireEvent.click(use);
        expect(onPick).not.toHaveBeenCalled();
    });

    it('starts with hidden folders tucked away each time it opens', async () => {
        vi.mocked(api.browseFiles).mockResolvedValue(listing([folder('.config'), folder('Documents')]));
        const { unmount } = render(<FolderPicker onPick={vi.fn()} onClose={vi.fn()} />);
        fireEvent.click(await screen.findByRole('checkbox', { name: 'Show hidden' }));
        unmount();

        render(<FolderPicker onPick={vi.fn()} onClose={vi.fn()} />);
        expect(await screen.findByRole('checkbox', { name: 'Show hidden' })).not.toBeChecked();
    });

    it('localizes structured browse errors and falls back with dir="auto" in Arabic', async () => {
        act(() => useChatStore.getState().setLocale('ar'));
        vi.mocked(api.browseFiles).mockResolvedValueOnce(listing([folder('docs')]));
        render(<FolderPicker onPick={vi.fn()} onClose={vi.fn()} />);
        const input = await screen.findByLabelText(/مسار المجلد/);

        vi.mocked(api.browseFiles).mockRejectedValueOnce(
            new api.ApiError('Directory not found', 404, 'Directory not found', 'directory_not_found'),
        );
        fireEvent.change(input, { target: { value: '/home/u/missing' } });
        fireEvent.click(screen.getByRole('button', { name: /انتقال/ }));

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('المجلد غير موجود');
        expect(alert.querySelector('.i18n-gloss')).toHaveTextContent('(Directory not found)');

        vi.mocked(api.browseFiles).mockRejectedValueOnce(
            new api.ApiError('Access restricted to files under: /home/u', 403, 'Access restricted to files under: /home/u', null),
        );
        fireEvent.change(input, { target: { value: '/etc' } });
        fireEvent.click(screen.getByRole('button', { name: /انتقال/ }));

        const fallback = await screen.findByRole('alert');
        expect(fallback).toHaveTextContent('Access restricted to files under: /home/u');
        expect(fallback).toHaveAttribute('dir', 'auto');
    });

    it('localizes structured folder refusals with LTR-isolated paths in Arabic', async () => {
        act(() => useChatStore.getState().setLocale('ar'));
        vi.mocked(api.browseFiles).mockResolvedValue({
            ...listing([folder('sub')], '/tmp/gaia/home/docs'),
            folder_refusal: "GAIA can't be given /tmp/gaia/home/docs: it is inside the protected directory '/tmp/gaia/home'. Pick a narrower folder.",
            folder_refusal_detail: {
                code: 'inside_protected',
                target: '/tmp/gaia/home/docs',
                protected_path: '/tmp/gaia/home',
            },
        } as BrowseResponse);

        render(<FolderPicker onPick={vi.fn()} onClose={vi.fn()} />);
        const status = await screen.findByRole('status');
        expect(status).toHaveTextContent('لا يمكن منح GAIA المجلد');
        const bdis = Array.from(status.querySelectorAll('bdi[dir="ltr"]')).map((el) => el.textContent);
        expect(bdis).toContain('/tmp/gaia/home/docs');
        expect(bdis).toContain('/tmp/gaia/home');
    });
});
