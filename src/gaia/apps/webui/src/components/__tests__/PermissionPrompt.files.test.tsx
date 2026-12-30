// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { PATH_ACCESS_TOOL, permissionPromptText, useNotificationStore } from '../../stores/notificationStore';
import { confirmTool } from '../../services/api';
import { translator } from '../../i18n/useT';
import { askedFiles, askedFilesText } from '../../utils/permissionFiles.core';
import type { GaiaNotification } from '../../types/agent';

vi.mock('../../services/api', async (load) => ({ ...(await load<object>()), confirmTool: vi.fn().mockResolvedValue({}) }));

const FOLDER = 'C:\\Harbour\\reports';
const NEW = "This is outside this chat's folders. Allowing it once covers only what is shown here, and reading it back.";
const THERE = "This file is already there, outside this chat's folders. Allowing it once covers only this change.";
const files = (n: number) => Array.from({ length: n }, (_, i) => ({ path: `${FOLDER}\\note${i + 1}.md`, content: `text ${i + 1}` }));

function card(over: Partial<GaiaNotification> = {}): GaiaNotification {
    return {
        id: 'perm-1', confirmId: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: '', message: '', timestamp: 1, read: false, dismissed: false, priority: 'high',
        tool: 'write_files', toolArgs: { folder: FOLDER, files: files(8), _risk_note: NEW }, summary: '8 new files',
        alwaysScope: `new files in ${FOLDER}`, changesScope: `changes to files in ${FOLDER}`, ...over,
    };
}
const show = (over: Partial<GaiaNotification> = {}) => {
    useNotificationStore.getState().addNotification(card(over));
    return render(<PermissionPrompt sessionId="chat-1" />);
};
const sent = () => vi.mocked(confirmTool).mock.calls.map(([, approved, options]) => ({ approved, ...options }));
const button = (name: string | RegExp) => screen.getByRole('button', { name });

beforeEach(() => {
    localStorage.clear();
    vi.mocked(confirmTool).mockClear();
    useNotificationStore.setState({ notifications: [] });
});
afterEach(() => useNotificationStore.setState({ notifications: [] }));

it('explains offline execution and the vision transfer alongside the app path', () => {
    show({
        tool: 'verify_app', toolArgs: {
            path: 'demo/index.html', focus: 'Check the toolbar', clicks: ['Open', 'Save'], mobile_open: 'Expand menu',
        },
        summary: 'untranslated server summary', alwaysScope: undefined, changesScope: undefined,
    });
    expect(screen.getByText(/demo\/index\.html/)).toBeInTheDocument();
    expect(screen.getByText('Check the desktop and phone layouts?')).toBeInTheDocument();
    const consent = screen.getByTestId('perm-preview-consent');
    expect(consent).toHaveTextContent('run this HTML offline');
    expect(consent).toHaveTextContent('desktop and phone screenshots');
    expect(consent).toHaveTextContent('configured vision model');
    expect(consent).toHaveTextContent('cloud');
    expect(consent).toHaveTextContent('Check the toolbar');
    expect(consent).toHaveTextContent('Expand menu');
    expect(consent).toHaveTextContent('Open → Save');
    expect(screen.queryByText('untranslated server summary')).toBeNull();
});

describe('one card for several new files', () => {
    it('says how many, where, and what saving covers', () => {
        show();
        expect(screen.getByRole('heading')).toHaveTextContent('Save 8 new files?');
        expect(screen.getByTestId('perm-files-folder')).toHaveTextContent(`In ${FOLDER}, outside this chat's folders`);
        expect(screen.getByTestId('perm-files-covers')).toHaveTextContent('Covers these 8 files only, once. GAIA can read back what it wrote.');
        expect(screen.getByTestId('perm-files-covers')).toHaveTextContent('still asks about files that were already there, other folders and commands');
    });

    it('reaches every file and all of its text, from the first few', () => {
        show();
        const list = screen.getByTestId('perm-files');
        expect(within(list).getAllByRole('listitem')).toHaveLength(3);
        fireEvent.click(button('Show all 8 files'));
        expect(within(list).getAllByRole('listitem')).toHaveLength(8);
        for (let i = 1; i <= 8; i++) fireEvent.click(button(`note${i}.md`));
        expect(screen.getAllByTestId('perm-file-content').map((el) => el.textContent)).toEqual(files(8).map((f) => f.content));
    });

    it.each([
        ['Save 8 files', { approved: true, always: false }],
        ['Allow new files in reports for this chat', { approved: true, always: true }],
        ['Deny', { approved: false, always: false }],
    ])('"%s" sends that answer, whatever "every chat" was last set to', async (name, answer) => {
        localStorage.setItem('gaia:always-allow-everywhere', '1');
        show();
        fireEvent.click(button(name));
        await vi.waitFor(() => expect(sent()).toEqual([{ ...answer, confirmId: 'perm-1' }]));
    });

    it('keeps "always allow changes", for this chat or every chat, one click away', async () => {
        show();
        expect(screen.queryByTestId('perm-everywhere')).not.toBeInTheDocument();
        fireEvent.click(button('More choices'));
        expect(screen.getByTestId('perm-always-changes')).toHaveTextContent('Always allow changing files in reports in this chat');
        fireEvent.click(screen.getByTestId('perm-everywhere'));
        fireEvent.click(button('Always allow changing files in reports in every chat'));
        await vi.waitFor(() => expect(sent()).toEqual([{ approved: true, always: true, everywhere: true, changes: true, confirmId: 'perm-1' }]));
    });

    it('warns about text that does not show, even in a file folded away', () => {
        const list = files(8);
        list[7].content = 'a\u202Eb';
        show({ toolArgs: { folder: FOLDER, files: list, _risk_note: NEW } });
        expect(screen.getByTestId('perm-change-unseen')).toBeInTheDocument();
    });

    it('falls back to the whole summary when an entry cannot be listed', () => {
        show({ toolArgs: { folder: FOLDER, files: [...files(2), { path: 'x.md' }], _risk_note: NEW }, summary: '3 new files in full' });
        expect(screen.getByRole('alertdialog')).toHaveTextContent('3 new files in full');
        expect(screen.queryByTestId('perm-files')).not.toBeInTheDocument();
        expect(button('Allow once')).toBeInTheDocument();
    });

    it('shows a note it does not know as the agent wrote it', () => {
        show({ toolArgs: { folder: FOLDER, files: files(2), _risk_note: 'Something else.' } });
        expect(screen.getByRole('alertdialog')).toHaveTextContent('Something else.');
    });
});

describe('one write outside the folders', () => {
    const write = (note: string, more = {}) => ({ tool: 'write_file', toolLabel: 'writing file', toolArgs: { file_path: `${FOLDER}\\a.md`, content: 'hello', _risk_note: note, ...more } });

    it('shows the new file and its text, and offers the folder', () => {
        show(write(NEW));
        expect(screen.getByRole('heading')).toHaveTextContent('Save a.md?');
        expect(screen.getByTestId('perm-write-preview')).toHaveTextContent('hello');
        expect(screen.getByTestId('perm-files-covers')).toHaveTextContent('Covers this file only, once. GAIA can read back what it wrote.');
        expect(button('Save file')).toBeInTheDocument();
        expect(button('Allow new files in reports for this chat')).toBeInTheDocument();
    });

    it('says so when the file was already there, and still offers always and every chat', () => {
        show({ ...write(THERE), alwaysScope: `changes to files in ${FOLDER}`, changesScope: undefined });
        expect(screen.getByRole('heading')).toHaveTextContent('Replace a.md?');
        expect(screen.getByTestId('perm-files-exists')).toHaveTextContent('already there. Saving replaces what it holds now');
        expect(button('Replace file')).toBeInTheDocument();
        expect(screen.getByTestId('perm-always')).toHaveTextContent('Always allow changing files in reports in this chat');
        expect(screen.getByTestId('perm-everywhere')).toBeInTheDocument();
    });

    it('leaves a write in the chat\'s own folder as it was', () => {
        show({ ...write(''), alwaysScope: undefined, changesScope: undefined });
        expect(button('Allow once')).toBeInTheDocument();
        expect(screen.queryByTestId('perm-files-covers')).not.toBeInTheDocument();
    });
});

describe('reading several files', () => {
    it('names each file and offers reading the folder', async () => {
        const paths = files(8).map((f) => f.path);
        show({ tool: PATH_ACCESS_TOOL, toolArgs: { kind: 'files', paths }, alwaysScope: `reading files in ${FOLDER}`, changesScope: undefined });
        expect(screen.getByRole('heading')).toHaveTextContent('Let GAIA use these files?');
        fireEvent.click(button('Show all 8 files'));
        for (const path of paths) expect(screen.getByText(path)).toBeInTheDocument();
        expect(button('Allow for this chat')).toBeInTheDocument();
        expect(screen.getByTestId('perm-files-covers')).toHaveTextContent('Changing a file there still asks');
        fireEvent.click(button('Allow reading files in reports for this chat'));
        await vi.waitFor(() => expect(sent()).toEqual([{ approved: true, always: true, confirmId: 'perm-1' }]));
    });

    it('offers no lasting answer a folder card was not given', () => {
        show({ tool: PATH_ACCESS_TOOL, toolArgs: { path: FOLDER, kind: 'folder' }, alwaysScope: 'allow_path_access', changesScope: undefined });
        expect(screen.queryByTestId('perm-always')).not.toBeInTheDocument();
    });
});

it.each(['en', 'de', 'es-419', 'pt-BR', 'ar'])('words the card in %s', (locale) => {
    const t = translator(locale);
    const asked = askedFiles(card())!;
    const { heading, save } = askedFilesText(asked, t, (s) => s);
    expect(heading).toContain('8');
    expect(save).toContain('8');
    if (locale !== 'en') expect(heading).not.toBe('Save 8 new files?');
    expect(permissionPromptText(card(), t).heading).toBe(heading);
});
