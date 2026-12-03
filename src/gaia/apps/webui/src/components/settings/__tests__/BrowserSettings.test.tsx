// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BrowserSettings } from '../BrowserSettings';
import { SettingsDialog } from '../SettingsDialog';
import { useChatStore } from '../../../stores/chatStore';
import type {
    BrowserImportStatus,
    ChromeImportPreview,
    ChromeImportResult,
    GaiaBrowserPaneAPI,
    SignedInSite,
} from '../../../../services/browser-pane/contract';

function makePreview(over: Partial<ChromeImportPreview> = {}): ChromeImportPreview {
    return {
        supported: true,
        profiles: [{ dir: 'dia:Default', name: 'Dia - Personal', browserName: 'Dia' }],
        selectedProfile: 'dia:Default',
        sites: [
            {
                site: 'github.com',
                label: 'github.com',
                url: 'https://github.com',
                cookieCount: 4,
                isGoogle: false,
            },
        ],
        historyCount: 140,
        ...over,
    };
}

function makeStatus(over: Partial<BrowserImportStatus> = {}): BrowserImportStatus {
    return {
        lastImportedAt: null,
        profileDir: null,
        profileName: null,
        importedSiteCount: 0,
        historyImportedCount: 0,
        ...over,
    };
}

function installMockApi({
    sites = [],
    status = makeStatus(),
    preview = makePreview(),
    importResult = {
        ok: true,
        importedSites: ['github.com'],
        importedCookies: 4,
        skippedCookies: 0,
        hasGoogle: false,
        importedHistoryCount: 140,
    },
}: {
    sites?: SignedInSite[];
    status?: BrowserImportStatus;
    preview?: ChromeImportPreview;
    importResult?: ChromeImportResult;
} = {}) {
    let currentSites = sites;
    let currentStatus = status;
    let onSitesChanged: (() => void) | null = null;

    const raw = {
        listSignedInSites: vi.fn(() => Promise.resolve(currentSites)),
        getImportStatus: vi.fn(() => Promise.resolve(currentStatus)),
        previewChromeLogins: vi.fn(() => Promise.resolve(preview)),
        importChromeLogins: vi.fn(() => Promise.resolve(importResult)),
        clearBrowsingData: vi.fn(() => Promise.resolve()),
        onSignedInSitesChanged: vi.fn((cb: () => void) => {
            onSitesChanged = cb;
            return () => {
                onSitesChanged = null;
            };
        }),
        openTab: vi.fn(() => Promise.resolve('tab-1')),
    };

    (window as unknown as { gaiaBrowserPane?: GaiaBrowserPaneAPI }).gaiaBrowserPane =
        raw as unknown as GaiaBrowserPaneAPI;

    return {
        raw,
        setSites(next: SignedInSite[]) {
            currentSites = next;
        },
        setStatus(next: BrowserImportStatus) {
            currentStatus = next;
        },
        emitSitesChanged() {
            onSitesChanged?.();
        },
    };
}

afterEach(() => {
    delete (window as unknown as { gaiaBrowserPane?: GaiaBrowserPaneAPI }).gaiaBrowserPane;
    act(() => {
        useChatStore.setState({ settingsSection: null });
    });
});

describe('BrowserSettings', () => {
    it('shows a desktop-only notice when window.gaiaBrowserPane is unavailable', () => {
        render(<BrowserSettings />);
        expect(screen.getByRole('heading', { name: 'Browser' })).toBeInTheDocument();
        expect(screen.getByText('GAIA Browser is only available in the desktop app.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Clear browsing data/ })).toBeNull();
    });

    it('shows the not-imported state and Import from browser button before first import', async () => {
        installMockApi();
        render(<BrowserSettings />);

        expect(await screen.findByText('No browser logins imported yet.')).toBeInTheDocument();
        expect(await screen.findByRole('button', { name: 'Import from browser…' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Clear browsing data' })).toBeInTheDocument();
    });

    it('shows last-imported profile, formatted timestamp, site & history counts, and Refresh from browser', async () => {
        const importedAt = new Date(2026, 3, 2, 14, 15).getTime();
        const expectedWhen = new Intl.DateTimeFormat(undefined, {
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
        }).format(new Date(importedAt));

        installMockApi({
            sites: [
                { site: 'google.com', url: 'https://mail.google.com', cookieCount: 8 },
                { site: 'github.com', url: 'https://github.com', cookieCount: 4 },
            ],
            status: makeStatus({
                lastImportedAt: importedAt,
                profileDir: 'dia:Default',
                profileName: 'Dia - Personal',
                importedSiteCount: 2,
                historyImportedCount: 140,
            }),
        });

        render(<BrowserSettings />);

        expect(
            await screen.findByText(`Last imported from Dia - Personal on ${expectedWhen}`),
        ).toBeInTheDocument();
        expect(screen.getByText('2 signed-in sites · 140 history entries')).toBeInTheDocument();
        expect(await screen.findByRole('button', { name: 'Refresh from browser…' })).toBeInTheDocument();
    });

    it('opens ChromeLoginImportModal and refreshes counts after importing', async () => {
        const env = installMockApi();
        render(<BrowserSettings />);

        const importBtn = await screen.findByRole('button', { name: 'Import from browser…' });
        await userEvent.click(importBtn);

        const dialog = await screen.findByRole('dialog', { name: 'Import from browser' });
        const importedAt = new Date(2026, 3, 3, 9, 5).getTime();
        env.setSites([{ site: 'github.com', url: 'https://github.com', cookieCount: 4 }]);
        env.setStatus(
            makeStatus({
                lastImportedAt: importedAt,
                profileDir: 'dia:Default',
                profileName: 'Dia - Personal',
                importedSiteCount: 1,
                historyImportedCount: 140,
            }),
        );

        await userEvent.click(within(dialog).getByRole('button', { name: 'Import 1 site' }));
        expect(await within(dialog).findByText('Logins imported')).toBeInTheDocument();
        await userEvent.click(within(dialog).getByRole('button', { name: 'Done' }));

        await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Import from browser' })).toBeNull());
        expect(await screen.findByText(/Last imported from Dia - Personal/)).toBeInTheDocument();
        expect(screen.getByText('1 signed-in site · 140 history entries')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Refresh from browser…' })).toBeInTheDocument();
    });

    it('clears browsing data, shows confirmation, and refreshes counts', async () => {
        const importedAt = new Date(2026, 3, 2, 14, 15).getTime();
        const env = installMockApi({
            sites: [{ site: 'github.com', url: 'https://github.com', cookieCount: 4 }],
            status: makeStatus({
                lastImportedAt: importedAt,
                profileDir: 'dia:Default',
                profileName: 'Dia - Personal',
                importedSiteCount: 1,
                historyImportedCount: 25,
            }),
        });

        render(<BrowserSettings />);
        await screen.findByText('1 signed-in site · 25 history entries');

        env.setSites([]);
        env.setStatus(makeStatus());
        await userEvent.click(screen.getByRole('button', { name: 'Clear browsing data' }));

        expect(env.raw.clearBrowsingData).toHaveBeenCalledTimes(1);
        expect(await screen.findByRole('status')).toHaveTextContent('Browsing data cleared.');
        expect(await screen.findByText('No browser logins imported yet.')).toBeInTheDocument();
        expect(await screen.findByRole('button', { name: 'Import from browser…' })).toBeInTheDocument();
    });

    it('shows last-imported without profile name and refreshes on onSignedInSitesChanged', async () => {
        const importedAt = new Date(2026, 3, 2, 14, 15).getTime();
        const expectedWhen = new Intl.DateTimeFormat(undefined, {
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
        }).format(new Date(importedAt));

        const env = installMockApi({
            sites: [{ site: 'github.com', url: 'https://github.com', cookieCount: 4 }],
            status: makeStatus({
                lastImportedAt: importedAt,
                profileDir: null,
                profileName: null,
                importedSiteCount: 1,
                historyImportedCount: 0,
            }),
        });

        render(<BrowserSettings />);
        expect(await screen.findByText(`Last imported on ${expectedWhen}`)).toBeInTheDocument();
        expect(screen.getByText('1 signed-in site')).toBeInTheDocument();

        env.setSites([
            { site: 'github.com', url: 'https://github.com', cookieCount: 4 },
            { site: 'slack.com', url: 'https://slack.com', cookieCount: 2 },
        ]);
        await act(async () => {
            env.emitSitesChanged();
            await Promise.resolve();
        });
        expect(await screen.findByText('2 signed-in sites')).toBeInTheDocument();
    });

    it('is listed right after Memory in SettingsDialog', async () => {
        installMockApi();
        act(() => {
            useChatStore.setState({ settingsSection: 'memory' });
        });
        render(<SettingsDialog onUseSkill={vi.fn()} />);

        const nav = screen.getByRole('navigation', { name: 'Settings sections' });
        const buttons = within(nav).getAllByRole('button');
        const names = buttons.map((b) => b.textContent);
        const memoryIdx = names.indexOf('Memory');
        expect(memoryIdx).toBeGreaterThanOrEqual(0);
        expect(names[memoryIdx + 1]).toBe('Browser');

        await userEvent.click(within(nav).getByRole('button', { name: 'Browser' }));
        expect(await screen.findByText('No browser logins imported yet.')).toBeInTheDocument();
    });
});
