// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createRef } from 'react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ChromeLoginImportModal } from '../ChromeLoginImportModal';
import { BrowserPane } from '../BrowserPane';
import { SignedInSitesMenu } from '../SignedInSitesMenu';
import { useAppOverlayOpen } from '../../../hooks/useAppOverlayOpen';
import { useBrowserPaneStore } from '../../../stores/browserPaneStore';
import { useChatStore } from '../../../stores/chatStore';
import type {
    ChromeImportPreview,
    ChromeImportResult,
    GaiaBrowserPaneAPI,
    ImportableChromeSite,
    PaneState,
    SignedInSite,
    TabId,
} from '../../../../services/browser-pane/contract';

beforeAll(() => {
    globalThis.ResizeObserver = class {
        observe() {}
        unobserve() {}
        disconnect() {}
    } as unknown as typeof ResizeObserver;
});

const GOOGLE_SITE: ImportableChromeSite = {
    site: 'google.com',
    label: 'Google & Gmail',
    url: 'https://mail.google.com',
    cookieCount: 8,
    isGoogle: true,
};

const GITHUB_SITE: ImportableChromeSite = {
    site: 'github.com',
    label: 'github.com',
    url: 'https://github.com',
    cookieCount: 4,
    isGoogle: false,
};

const SLACK_SITE: ImportableChromeSite = {
    site: 'slack.com',
    label: 'slack.com',
    url: 'https://slack.com',
    cookieCount: 1,
    isGoogle: false,
};

function makePreview(over: Partial<ChromeImportPreview> = {}): ChromeImportPreview {
    return {
        supported: true,
        profiles: [{ dir: 'Default', name: 'Personal' }],
        selectedProfile: 'Default',
        sites: [GITHUB_SITE, GOOGLE_SITE, SLACK_SITE],
        ...over,
    };
}

function makePaneState(over: Partial<PaneState> = {}): PaneState {
    const tabId = 'tab-1' as TabId;
    return {
        chat: null,
        visible: true,
        occluded: false,
        tabs: [
            {
                id: tabId,
                url: null,
                title: 'New tab',
                loading: false,
                canGoBack: false,
                canGoForward: false,
                devToolsOpen: false,
                notice: null,
                openedBy: null,
                agentBusy: false,
                agentActing: false,
                control: 'shared',
                pauseReason: null,
                viewport: null,
                dialog: null,
            },
        ],
        activeTabId: tabId,
        recent: [],
        picking: false,
        devServers: [],
        ...over,
    };
}

function mockPaneApi(
    preview: ChromeImportPreview = makePreview(),
    result: ChromeImportResult = {
        ok: true,
        importedSites: ['google.com', 'github.com', 'slack.com'],
        importedCookies: 13,
        skippedCookies: 0,
        hasGoogle: true,
    },
    paneState: PaneState = makePaneState(),
) {
    const raw = {
        getState: vi.fn(() => Promise.resolve(paneState)),
        onState: vi.fn(() => () => {}),
        onCommand: vi.fn(() => () => {}),
        setBounds: vi.fn(),
        setView: vi.fn(),
        claimDraft: vi.fn(),
        forgetChat: vi.fn(),
        setOccluded: vi.fn((occluded: boolean) => Promise.resolve(occluded ? 'data:image/png;base64,still' : null)),
        openTab: vi.fn(() => Promise.resolve('tab-9' as TabId)),
        closeTab: vi.fn(() => Promise.resolve()),
        selectTab: vi.fn(() => Promise.resolve()),
        navigate: vi.fn(() => Promise.resolve()),
        history: vi.fn(() => Promise.resolve()),
        toggleDevTools: vi.fn(() => Promise.resolve()),
        clearBrowsingData: vi.fn(() => Promise.resolve()),
        listSignedInSites: vi.fn((): Promise<SignedInSite[]> => Promise.resolve([])),
        signOutSite: vi.fn((): Promise<SignedInSite[]> => Promise.resolve([])),
        onSignedInSitesChanged: vi.fn((_cb: () => void) => () => {}),
        previewChromeLogins: vi.fn(() => Promise.resolve(preview)),
        importChromeLogins: vi.fn(() => Promise.resolve(result)),
        openExternal: vi.fn(() => Promise.resolve()),
        setControl: vi.fn(() => Promise.resolve()),
        setViewport: vi.fn(() => Promise.resolve()),
        togglePicking: vi.fn(() => Promise.resolve()),
        onPicked: vi.fn(() => () => {}),
        stopDevServer: vi.fn(() => Promise.resolve()),
        answerDialog: vi.fn(() => Promise.resolve()),
    };
    return { api: raw as unknown as GaiaBrowserPaneAPI, raw };
}

afterEach(() => {
    act(() => {
        useBrowserPaneStore.setState({ openChats: [], draftOpen: false, pane: null });
        useChatStore.setState({ currentSessionId: null, sessions: [] });
    });
    window.localStorage.clear();
});

describe('ChromeLoginImportModal', () => {
    it('pins Google & Gmail first, checks all discovered sites on first run, and joins the overlay registry', async () => {
        const { result: overlay } = renderHook(() => useAppOverlayOpen());
        const { api } = mockPaneApi();
        const onClose = vi.fn();

        const view = render(<ChromeLoginImportModal open={true} onClose={onClose} api={api} />);
        expect(overlay.current).toBe(true);

        const dialog = await screen.findByRole('dialog', { name: 'Import from browser' });
        const list = await within(dialog).findByRole('group', { name: 'Sites from browser' });
        const checkboxes = within(list).getAllByRole('checkbox');

        expect(checkboxes).toHaveLength(3);
        expect(checkboxes.every((c) => (c as HTMLInputElement).checked)).toBe(true);

        const rows = Array.from(list.querySelectorAll('.bp-chrome-import-row'));
        expect(rows[0]).toHaveTextContent('Google & Gmail');
        expect(rows[0]).toHaveTextContent('Gmail & Google');
        expect(rows[0]).toHaveTextContent('8 saved');
        expect(rows[1]).toHaveTextContent('github.com');
        expect(rows[1]).toHaveTextContent('4 saved');
        expect(rows[2]).toHaveTextContent('slack.com');
        expect(rows[2]).toHaveTextContent('1 saved');

        expect(within(dialog).getByRole('button', { name: 'Import 3 sites' })).toBeEnabled();
        expect(within(dialog).queryByLabelText('Browser profile')).toBeNull();

        await userEvent.keyboard('{Escape}');
        expect(onClose).toHaveBeenCalledTimes(1);

        view.unmount();
        expect(overlay.current).toBe(false);
    });

    it('when opened with initialFocusGoogle, highlights and pre-checks only Google & Gmail', async () => {
        const { api } = mockPaneApi();
        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} initialFocusGoogle={true} />);

        const list = await screen.findByRole('group', { name: 'Sites from browser' });
        const rows = Array.from(list.querySelectorAll('.bp-chrome-import-row'));
        expect(rows[0]).toHaveTextContent('Google & Gmail');
        expect(rows[0]).toHaveClass('is-highlighted');
        expect(screen.getByRole('checkbox', { name: /Google & Gmail/ })).toBeChecked();
        expect(screen.getByRole('checkbox', { name: /github\.com/ })).not.toBeChecked();
        expect(screen.getByRole('checkbox', { name: /slack\.com/ })).not.toBeChecked();
        expect(screen.getByRole('button', { name: 'Import 1 site' })).toBeEnabled();
    });

    it('pins missing sites first, pre-checks only missing sites, and badges already-imported sites', async () => {
        const { api, raw } = mockPaneApi();
        raw.listSignedInSites.mockResolvedValue([
            { site: 'github.com', url: 'https://github.com/', cookieCount: 4 },
            { site: 'slack.com', url: 'https://slack.com/', cookieCount: 1 },
        ]);

        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);

        const list = await screen.findByRole('group', { name: 'Sites from browser' });
        const rows = Array.from(list.querySelectorAll('.bp-chrome-import-row'));
        expect(rows[0]).toHaveTextContent('Google & Gmail');
        expect(rows[0]).not.toHaveTextContent('Already in GAIA');
        expect(rows[1]).toHaveTextContent('github.com');
        expect(rows[1]).toHaveTextContent('Already in GAIA');
        expect(rows[1]).toHaveClass('is-already-imported');
        expect(rows[2]).toHaveTextContent('slack.com');
        expect(rows[2]).toHaveTextContent('Already in GAIA');
        expect(rows[2]).toHaveClass('is-already-imported');

        expect(screen.getByRole('checkbox', { name: /Google & Gmail/ })).toBeChecked();
        expect(screen.getByRole('checkbox', { name: /github\.com/ })).not.toBeChecked();
        expect(screen.getByRole('checkbox', { name: /slack\.com/ })).not.toBeChecked();
        expect(screen.getByRole('button', { name: 'Import 1 site' })).toBeEnabled();
    });

    it('shows the Google shared-session warning only while Google & Gmail is checked', async () => {
        const { api } = mockPaneApi();
        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);

        await screen.findByRole('group', { name: 'Sites from browser' });
        expect(screen.getByRole('note')).toHaveTextContent(
            'Google may sign you out in your other browser later when both share the same session.',
        );

        await userEvent.click(screen.getByRole('checkbox', { name: /Google & Gmail/ }));
        expect(screen.queryByRole('note')).toBeNull();

        await userEvent.click(screen.getByRole('checkbox', { name: /Google & Gmail/ }));
        expect(screen.getByRole('note')).toBeInTheDocument();
    });

    it('filters by search and toggles Select all / Clear cleanly', async () => {
        const { api } = mockPaneApi();
        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);

        await screen.findByRole('group', { name: 'Sites from browser' });
        const search = screen.getByRole('searchbox', { name: 'Search sites' });

        await userEvent.type(search, 'git');
        expect(screen.getAllByRole('checkbox')).toHaveLength(1);
        expect(screen.getByRole('checkbox', { name: /github\.com/ })).toBeChecked();

        await userEvent.click(screen.getByRole('button', { name: 'Clear' }));
        expect(screen.getByRole('checkbox', { name: /github\.com/ })).not.toBeChecked();
        expect(screen.getByRole('button', { name: 'Import 2 sites' })).toBeEnabled();

        await userEvent.clear(search);
        expect(screen.getAllByRole('checkbox')).toHaveLength(3);
        await userEvent.click(screen.getByRole('button', { name: 'Select all' }));
        expect(screen.getByRole('button', { name: 'Import 3 sites' })).toBeEnabled();

        await userEvent.click(screen.getByRole('button', { name: 'Clear' }));
        expect(screen.getByRole('button', { name: 'Import 0 sites' })).toBeDisabled();

        await userEvent.type(search, 'no-such-domain');
        expect(screen.getByText('No sites match your search.')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Select all' })).toBeDisabled();
    });

    it('shows the profile selector only when multiple Chrome profiles exist and reloads sites on switch', async () => {
        const workPreview = makePreview({
            profiles: [
                { dir: 'Default', name: 'Personal' },
                { dir: 'Profile 1', name: 'Work' },
            ],
            selectedProfile: 'Profile 1',
            sites: [GITHUB_SITE],
        });
        const initial = makePreview({
            profiles: [
                { dir: 'Default', name: 'Personal' },
                { dir: 'Profile 1', name: 'Work' },
            ],
            selectedProfile: 'Default',
        });

        const { api, raw } = mockPaneApi(initial);
        raw.previewChromeLogins
            .mockResolvedValueOnce(initial)
            .mockResolvedValueOnce(workPreview);

        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);
        const select = await screen.findByLabelText('Browser profile');
        expect(select).toHaveValue('Default');

        await userEvent.selectOptions(select, 'Profile 1');
        expect(raw.previewChromeLogins).toHaveBeenLastCalledWith('Profile 1');
        await waitFor(() => expect(screen.getAllByRole('checkbox')).toHaveLength(1));
        expect(screen.getByRole('checkbox', { name: /github\.com/ })).toBeChecked();
    });

    it('shows waiting state, imports selected sites, and offers only Done when Google was imported', async () => {
        let resolveImport!: (value: ChromeImportResult) => void;
        const { api, raw } = mockPaneApi();
        raw.importChromeLogins.mockImplementation(
            () =>
                new Promise<ChromeImportResult>((resolve) => {
                    resolveImport = resolve;
                }),
        );
        const onClose = vi.fn();
        const onImported = vi.fn();

        render(<ChromeLoginImportModal open={true} onClose={onClose} api={api} onImported={onImported} />);
        await screen.findByRole('group', { name: 'Sites from browser' });

        await userEvent.click(screen.getByRole('checkbox', { name: /slack\.com/ }));
        await userEvent.click(screen.getByRole('button', { name: 'Import 2 sites' }));

        expect(raw.importChromeLogins).toHaveBeenCalledWith(['google.com', 'github.com'], 'Default');
        expect(screen.getByRole('status')).toHaveTextContent('Waiting for macOS Keychain approval...');
        expect(screen.getByRole('checkbox', { name: /Google & Gmail/ })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();

        await userEvent.keyboard('{Escape}');
        expect(onClose).not.toHaveBeenCalled();

        await act(async () => {
            resolveImport({
                ok: true,
                importedSites: ['google.com', 'github.com'],
                importedCookies: 12,
                skippedCookies: 0,
                hasGoogle: true,
            });
        });

        expect(await screen.findByText('Logins imported')).toBeInTheDocument();
        expect(screen.getByText('Imported 2 sites into GAIA Browser.')).toBeInTheDocument();
        expect(onImported).toHaveBeenCalledTimes(1);
        expect(screen.queryByRole('button', { name: /Gmail/ })).toBeNull();

        await userEvent.click(screen.getByRole('button', { name: 'Done' }));
        expect(onClose).toHaveBeenCalledTimes(1);
        expect(raw.openTab).not.toHaveBeenCalled();
    });

    it('shows only Done in success state when Google was not imported', async () => {
        const { api, raw } = mockPaneApi(makePreview({ sites: [GITHUB_SITE] }), {
            ok: true,
            importedSites: ['github.com'],
            importedCookies: 4,
            skippedCookies: 0,
            hasGoogle: false,
        });
        const onClose = vi.fn();

        render(<ChromeLoginImportModal open={true} onClose={onClose} api={api} />);
        await userEvent.click(await screen.findByRole('button', { name: 'Import 1 site' }));

        expect(raw.importChromeLogins).toHaveBeenCalledWith(['github.com'], 'Default');
        expect(await screen.findByText('Imported 1 site into GAIA Browser.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Gmail/ })).toBeNull();

        await userEvent.click(screen.getByRole('button', { name: 'Done' }));
        expect(onClose).toHaveBeenCalledTimes(1);
    });

    it('handles Keychain denial errors cleanly while preserving selections for Try again', async () => {
        const { api, raw } = mockPaneApi();
        raw.importChromeLogins
            .mockRejectedValueOnce(
                new Error("Error invoking remote method 'pane:import-chrome-logins': Error: macOS Keychain access was cancelled. Nothing was imported."),
            )
            .mockResolvedValueOnce({
                ok: true,
                importedSites: ['google.com', 'github.com'],
                importedCookies: 12,
                skippedCookies: 0,
                hasGoogle: true,
            });

        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);
        await screen.findByRole('group', { name: 'Sites from browser' });

        await userEvent.click(screen.getByRole('checkbox', { name: /slack\.com/ }));
        await userEvent.click(screen.getByRole('button', { name: 'Import 2 sites' }));

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('macOS Keychain access was cancelled. Nothing was imported.');
        expect(screen.getByRole('checkbox', { name: /Google & Gmail/ })).toBeChecked();
        expect(screen.getByRole('checkbox', { name: /github\.com/ })).toBeChecked();
        expect(screen.getByRole('checkbox', { name: /slack\.com/ })).not.toBeChecked();

        await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(raw.importChromeLogins).toHaveBeenLastCalledWith(['google.com', 'github.com'], 'Default');
        expect(await screen.findByText('Logins imported')).toBeInTheDocument();
    });

    it.each([
        ['unsupported platform', makePreview({ supported: false, profiles: [], selectedProfile: null, sites: [] }), 'Importing from a browser is only available on macOS.'],
        ['no browser profiles', makePreview({ supported: true, profiles: [], selectedProfile: null, sites: [] }), 'No supported browser profile found on this Mac.'],
        ['empty sites', makePreview({ supported: true, sites: [] }), 'No saved logins found in this browser profile.'],
    ])('renders a clean empty state with a Close button for %s', async (_label, preview, expectedText) => {
        const { api } = mockPaneApi(preview);
        const onClose = vi.fn();
        render(<ChromeLoginImportModal open={true} onClose={onClose} api={api} />);

        expect(await screen.findByText(expectedText)).toBeInTheDocument();
        const closeButtons = screen.getAllByRole('button', { name: 'Close' });
        await userEvent.click(closeButtons[closeButtons.length - 1]);
        expect(onClose).toHaveBeenCalledTimes(1);
    });

    it('hides the history toggle when historyCount is absent or 0, and shows it unchecked by default when > 0', async () => {
        const absent = mockPaneApi(makePreview());
        const first = render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={absent.api} />);
        await screen.findByRole('group', { name: 'Sites from browser' });
        expect(screen.queryByRole('checkbox', { name: /Also import browsing history/ })).toBeNull();
        first.unmount();

        const zero = mockPaneApi(makePreview({ historyCount: 0 }));
        const second = render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={zero.api} />);
        await screen.findByRole('group', { name: 'Sites from browser' });
        expect(screen.queryByRole('checkbox', { name: /Also import browsing history/ })).toBeNull();
        second.unmount();

        const withHistory = mockPaneApi(makePreview({ historyCount: 42 }));
        const view = render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={withHistory.api} />);
        const historyBox = await screen.findByRole('checkbox', { name: /Also import browsing history/ });
        expect(historyBox).not.toBeChecked();
        expect(screen.getByText('For address bar suggestions')).toBeInTheDocument();

        await userEvent.click(historyBox);
        expect(historyBox).toBeChecked();

        view.rerender(<ChromeLoginImportModal open={false} onClose={vi.fn()} api={withHistory.api} />);
        view.rerender(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={withHistory.api} />);
        expect(await screen.findByRole('checkbox', { name: /Also import browsing history/ })).not.toBeChecked();
    });

    it('updates the CTA to "Import N site(s) & history" when both sites and history are checked', async () => {
        const { api, raw } = mockPaneApi(
            makePreview({ historyCount: 25 }),
            {
                ok: true,
                importedSites: ['google.com', 'github.com'],
                importedCookies: 12,
                skippedCookies: 0,
                hasGoogle: true,
                importedHistoryCount: 25,
            },
        );
        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);

        await screen.findByRole('group', { name: 'Sites from browser' });
        await userEvent.click(screen.getByRole('checkbox', { name: /slack\.com/ }));
        expect(screen.getByRole('button', { name: 'Import 2 sites' })).toBeInTheDocument();

        await userEvent.click(screen.getByRole('checkbox', { name: /Also import browsing history/ }));
        expect(screen.getByRole('button', { name: 'Import 2 sites & history' })).toBeEnabled();

        // Singular form when 1 site + history is checked.
        await userEvent.click(screen.getByRole('checkbox', { name: /github\.com/ }));
        expect(screen.getByRole('button', { name: 'Import 1 site & history' })).toBeEnabled();

        await userEvent.click(screen.getByRole('checkbox', { name: /github\.com/ }));
        expect(screen.getByText(/Chrome Safe Storage/)).toBeInTheDocument();
        await userEvent.click(screen.getByRole('button', { name: 'Import 2 sites & history' }));

        expect(raw.importChromeLogins).toHaveBeenCalledWith(
            ['google.com', 'github.com'],
            'Default',
            { includeHistory: true },
        );
        expect(await screen.findByText('Imported 2 sites and browsing history into GAIA Browser.')).toBeInTheDocument();
    });

    it('supports history-only import when all sites are unchecked and hides the Keychain hint', async () => {
        const { api, raw } = mockPaneApi(
            makePreview({ historyCount: 42 }),
            {
                ok: true,
                importedSites: [],
                importedCookies: 0,
                skippedCookies: 0,
                hasGoogle: false,
                importedHistoryCount: 42,
            },
        );
        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);

        await screen.findByRole('group', { name: 'Sites from browser' });
        await userEvent.click(screen.getByRole('button', { name: 'Clear' }));
        expect(screen.getByRole('button', { name: 'Import 0 sites' })).toBeDisabled();

        await userEvent.click(screen.getByRole('checkbox', { name: /Also import browsing history/ }));
        expect(screen.queryByText(/Chrome Safe Storage/)).toBeNull();

        const importBtn = screen.getByRole('button', { name: 'Import history' });
        expect(importBtn).toBeEnabled();
        await userEvent.click(importBtn);

        expect(raw.importChromeLogins).toHaveBeenCalledWith([], 'Default', { includeHistory: true });
        expect(await screen.findByText('Imported 42 history entries into GAIA Browser.')).toBeInTheDocument();
    });

    it('allows history-only import even when a profile has 0 saved login sites', async () => {
        const { api, raw } = mockPaneApi(
            makePreview({ sites: [], historyCount: 1 }),
            {
                ok: true,
                importedSites: [],
                importedCookies: 0,
                skippedCookies: 0,
                hasGoogle: false,
                importedHistoryCount: 1,
            },
        );
        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);

        expect(await screen.findByText('No saved logins found in this browser profile.')).toBeInTheDocument();
        const historyBox = screen.getByRole('checkbox', { name: /Also import browsing history/ });
        expect(historyBox).not.toBeChecked();
        expect(screen.getByRole('button', { name: 'Import history' })).toBeDisabled();

        await userEvent.click(historyBox);
        const importBtn = screen.getByRole('button', { name: 'Import history' });
        expect(importBtn).toBeEnabled();
        await userEvent.click(importBtn);

        expect(raw.importChromeLogins).toHaveBeenCalledWith([], 'Default', { includeHistory: true });
        expect(await screen.findByText('Imported 1 history entry into GAIA Browser.')).toBeInTheDocument();
    });

    it('displays last-synced status and Already imported (N) history hint when getImportStatus reports prior import', async () => {
        const { api } = mockPaneApi(makePreview({ historyCount: 42 }));
        api.getImportStatus = vi.fn(() => Promise.resolve({
            lastImportedAt: 1700000000000,
            profileDir: 'dia:Default',
            profileName: 'Dia - Personal',
            importedSiteCount: 3,
            historyImportedCount: 42,
        }));

        const first = render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={api} />);

        await screen.findByRole('group', { name: 'Sites from browser' });
        expect(await screen.findByText('Last synced from Dia - Personal.')).toBeInTheDocument();
        expect(screen.getByText('Already imported (42)')).toBeInTheDocument();
        expect(screen.getByRole('checkbox', { name: /Also import browsing history/ })).not.toBeChecked();
        first.unmount();

        const noProfile = mockPaneApi(makePreview({ historyCount: 1 }));
        noProfile.api.getImportStatus = vi.fn(() => Promise.resolve({
            lastImportedAt: 1700000000000,
            profileDir: null,
            profileName: null,
            importedSiteCount: 1,
            historyImportedCount: 1,
        }));
        render(<ChromeLoginImportModal open={true} onClose={vi.fn()} api={noProfile.api} />);

        expect(await screen.findByText('Previously synced from your browser.')).toBeInTheDocument();
        expect(screen.getByText('Already imported (1)')).toBeInTheDocument();
    });
});

describe('Chrome login import entry points', () => {
    it('opens the modal from SignedInSitesMenu when supported and hides on unsupported platforms', async () => {
        const { api } = mockPaneApi();
        const onOpen = vi.fn();
        const panel = { open: true, onClose: vi.fn(), anchor: createRef<HTMLElement>() };
        const first = render(<SignedInSitesMenu api={api} activeUrl={null} onOpenChromeImport={onOpen} {...panel} />);

        await userEvent.click(await screen.findByRole('button', { name: 'Import from browser' }));
        expect(onOpen).toHaveBeenCalledTimes(1);
        first.unmount();

        const unsupported = mockPaneApi(makePreview({ supported: false, profiles: [], selectedProfile: null, sites: [] }));
        render(<SignedInSitesMenu api={unsupported.api} activeUrl={null} onOpenChromeImport={vi.fn()} {...panel} />);
        await screen.findByText(/No saved site logins yet/);
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Import from browser' })).toBeNull());
    });

    it('opens from auth-blocked NoticeBar inside BrowserPane with Google highlighted and occludes the live page', async () => {
        const blockedState = makePaneState({
            tabs: [
                {
                    ...makePaneState().tabs[0],
                    url: 'https://accounts.google.com/v3/signin/rejected',
                    title: 'Sign in - Google Accounts',
                    notice: { kind: 'auth-blocked', url: 'https://accounts.google.com/v3/signin/rejected' },
                },
            ],
        });
        const { api, raw } = mockPaneApi(makePreview(), undefined, blockedState);
        act(() => useBrowserPaneStore.setState({ draftOpen: true }));
        render(<BrowserPane api={api} />);

        const noticeButton = await screen.findByRole('button', { name: 'Import Google login' });
        await userEvent.click(noticeButton);

        const dialog = await screen.findByRole('dialog', { name: 'Import from browser' });
        await waitFor(() => expect(raw.setOccluded).toHaveBeenLastCalledWith(true));
        const rows = Array.from(dialog.querySelectorAll('.bp-chrome-import-row'));
        expect(rows[0]).toHaveClass('is-highlighted');

        await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Import from browser' })).toBeNull());
    });

    it('opens from NewTabPage inside BrowserPane when no signed-in sites exist, and hides once signed-in sites exist', async () => {
        let onSitesChanged: () => void = () => {};
        let sites: { site: string; url: string; cookieCount: number }[] = [];
        const { api, raw } = mockPaneApi(makePreview(), undefined, makePaneState());
        raw.listSignedInSites = vi.fn(() => Promise.resolve(sites));
        raw.onSignedInSitesChanged = vi.fn((cb: () => void) => {
            onSitesChanged = cb;
            return () => {};
        });
        act(() => useBrowserPaneStore.setState({ draftOpen: true }));
        render(<BrowserPane api={api} />);

        const newTabImport = await screen.findByRole('button', { name: 'Import from browser' });
        await userEvent.click(newTabImport);
        const dialog = await screen.findByRole('dialog', { name: 'Import from browser' });
        await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Import from browser' })).toBeNull());

        sites = [{ site: 'github.com', url: 'https://github.com', cookieCount: 4 }];
        await act(async () => {
            onSitesChanged();
            await Promise.resolve();
        });
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Import from browser' })).toBeNull());
    });

    it('hides entry points inside BrowserPane when previewChromeLogins reports supported: false', async () => {
        const unsupportedPreview = makePreview({ supported: false, profiles: [], selectedProfile: null, sites: [] });
        const { api } = mockPaneApi(unsupportedPreview, undefined, makePaneState());
        act(() => useBrowserPaneStore.setState({ draftOpen: true }));
        render(<BrowserPane api={api} />);

        await screen.findByRole('complementary', { name: 'Browser pane' });
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Import from browser' })).toBeNull());

        await userEvent.click(screen.getByRole('button', { name: 'More browser actions' }));
        await userEvent.click(screen.getByRole('button', { name: 'Signed-in sites' }));
        expect(screen.queryByRole('button', { name: 'Import from browser' })).toBeNull();
    });

    it('discloses on the consent screen that GAIA can open signed-in sites and cloud models receive page content', async () => {
        const { api } = mockPaneApi(makePreview());
        render(<ChromeLoginImportModal open onClose={() => {}} api={api} />);

        const dialog = await screen.findByRole('dialog', { name: 'Import from browser' });
        expect(
            within(dialog).getByText(
                /GAIA can open your signed-in sites in the browser pane.*cloud model.*page content is sent to that provider/i,
            ),
        ).toBeTruthy();
    });
});
