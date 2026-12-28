// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createRef } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AgentStrip, BrowserToolbar, PickStrip } from '../BrowserToolbar';
import { useAppOverlayOpen } from '../../../hooks/useAppOverlayOpen';
import { useChatStore } from '../../../stores/chatStore';
import type { Session } from '../../../types';
import type { DevServerState, GaiaBrowserPaneAPI, HistoryEntry, PaneState, SignedInSite, TabId, TabState } from '../../../../services/browser-pane/contract';

const id = (s: string) => s as TabId;

function tab(over: Partial<TabState> = {}): TabState {
    return {
        id: id('tab-1'),
        url: 'https://example.com/',
        title: 'Example',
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
        ...over,
    };
}

function pane(tabs: TabState[], active = tabs[0].id): PaneState {
    return { chat: 'chat-1', visible: true, occluded: false, tabs, activeTabId: active, recent: [], picking: false, devServers: [] };
}

function fakeApi(): GaiaBrowserPaneAPI {
    const ok = () => vi.fn(() => Promise.resolve());
    return {
        getState: vi.fn(),
        onState: vi.fn(() => () => {}),
        onCommand: vi.fn(() => () => {}),
        setBounds: vi.fn(),
        setView: vi.fn(),
        claimDraft: vi.fn(),
        forgetChat: vi.fn(),
        setOccluded: vi.fn(() => Promise.resolve(null)),
        openTab: vi.fn(() => Promise.resolve(id('tab-9'))),
        closeTab: ok(),
        selectTab: ok(),
        navigate: ok(),
        history: ok(),
        toggleDevTools: ok(),
        clearBrowsingData: ok(),
        listSignedInSites: vi.fn(() => Promise.resolve([])),
        signOutSite: vi.fn(() => Promise.resolve([])),
        onSignedInSitesChanged: vi.fn(() => () => {}),
        openExternal: ok(),
        setControl: ok(),
        setViewport: ok(),
        togglePicking: ok(),
        onPicked: vi.fn(() => () => {}),
        stopDevServer: ok(),
    } as unknown as GaiaBrowserPaneAPI;
}

function renderToolbar(
    state: PaneState,
    api = fakeApi(),
    options?: { onOpenChromeImport?: () => void; importSupported?: boolean },
) {
    const onClosePane = vi.fn();
    render(
        <BrowserToolbar
            pane={state}
            api={api}
            onClosePane={onClosePane}
            addressRef={createRef()}
            onOpenChromeImport={options?.onOpenChromeImport}
            importSupported={options?.importSupported}
        />,
    );
    return { api, onClosePane };
}

describe('BrowserToolbar', () => {
    it('moves keyboard focus and selection together across the ends of the tab strip', async () => {
        const { api } = renderToolbar(pane([tab(), tab({ id: id('last'), title: 'Last' })]));
        screen.getAllByRole('tab')[0].focus();
        await userEvent.keyboard('{ArrowLeft}');
        expect(api.selectTab).toHaveBeenCalledWith('last');
        expect(screen.getByRole('tab', { name: 'Last' })).toHaveFocus();
        await userEvent.keyboard('{Home}');
        expect(api.selectTab).toHaveBeenLastCalledWith('tab-1');
    });

    it('a new tab page has nothing to go back to, reload or inspect', () => {
        renderToolbar(pane([tab({ url: null, title: 'New tab' })]));
        expect(screen.getByRole('button', { name: 'Back' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Forward' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Reload' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Developer tools' })).toBeDisabled();
        expect(screen.getByRole('textbox', { name: 'Address' })).toHaveValue('');
    });

    it('history buttons follow the page and drive the active tab', async () => {
        const { api } = renderToolbar(pane([tab({ canGoBack: true })]));
        expect(screen.getByRole('button', { name: 'Forward' })).toBeDisabled();
        await userEvent.click(screen.getByRole('button', { name: 'Back' }));
        await userEvent.click(screen.getByRole('button', { name: 'Reload' }));
        expect(api.history).toHaveBeenCalledWith('tab-1', 'back');
        expect(api.history).toHaveBeenCalledWith('tab-1', 'reload');
    });

    it('reload turns into stop while the page loads', async () => {
        const { api } = renderToolbar(pane([tab({ loading: true })]));
        expect(screen.queryByRole('button', { name: 'Reload' })).toBeNull();
        await userEvent.click(screen.getByRole('button', { name: 'Stop loading' }));
        expect(api.history).toHaveBeenCalledWith('tab-1', 'stop');
    });

    it('shows every tab, marks the active one, and selects, closes and adds tabs', async () => {
        const tabs = [tab(), tab({ id: id('tab-2'), title: 'Second', url: 'https://two.test/' })];
        const { api } = renderToolbar(pane(tabs, id('tab-2')));
        const [first, second] = screen.getAllByRole('tab');
        expect(first).toHaveAttribute('aria-selected', 'false');
        expect(second).toHaveAttribute('aria-selected', 'true');
        await userEvent.click(first);
        expect(api.selectTab).toHaveBeenCalledWith('tab-1');
        await userEvent.click(screen.getByRole('button', { name: 'Close tab Second' }));
        expect(api.closeTab).toHaveBeenCalledWith('tab-2');
        await userEvent.click(screen.getByRole('button', { name: 'New tab' }));
        expect(api.openTab).toHaveBeenCalledWith(null);
        expect(screen.getByRole('textbox', { name: 'Address' })).toHaveValue('https://two.test/');
    });

    it('a typed host loads over https and a local one over http', async () => {
        const { api } = renderToolbar(pane([tab()]));
        const address = screen.getByRole('textbox', { name: 'Address' });
        await userEvent.clear(address);
        await userEvent.type(address, 'docs.example.com{Enter}');
        expect(api.navigate).toHaveBeenLastCalledWith('tab-1', 'https://docs.example.com/');
        await userEvent.clear(address);
        await userEvent.type(address, 'localhost:5173{Enter}');
        expect(api.navigate).toHaveBeenLastCalledWith('tab-1', 'http://localhost:5173/');
    });

    it('text that is not an address is flagged and never loaded', async () => {
        const { api } = renderToolbar(pane([tab()]));
        const address = screen.getByRole('textbox', { name: 'Address' });
        await userEvent.clear(address);
        await userEvent.type(address, 'what is react{Enter}');
        expect(address).toHaveAttribute('aria-invalid', 'true');
        expect(api.navigate).not.toHaveBeenCalled();
    });

    it('DevTools shows as pressed while open', async () => {
        const { api } = renderToolbar(pane([tab({ devToolsOpen: true })]));
        const devtools = screen.getByRole('button', { name: 'Developer tools' });
        expect(devtools).toHaveAttribute('aria-pressed', 'true');
        await userEvent.click(devtools);
        expect(api.toggleDevTools).toHaveBeenCalledWith('tab-1');
    });

    it('the menu clears browsing data and opens the page in the system browser', async () => {
        const { api } = renderToolbar(pane([tab()]));
        await userEvent.click(screen.getByRole('button', { name: 'More browser actions' }));
        expect(screen.queryByRole('button', { name: /Import from browser/ })).toBeNull();
        await userEvent.click(screen.getByRole('button', { name: /Open in system browser/ }));
        expect(api.openExternal).toHaveBeenCalledWith('tab-1');
        await userEvent.click(screen.getByRole('button', { name: 'More browser actions' }));
        await userEvent.click(screen.getByRole('button', { name: /Clear browsing data/ }));
        expect(api.clearBrowsingData).toHaveBeenCalled();
    });

    it('the menu renders Import from browser above Clear browsing data when onOpenChromeImport is provided', async () => {
        const onOpenChromeImport = vi.fn();
        renderToolbar(pane([tab()]), fakeApi(), { onOpenChromeImport, importSupported: true });

        await userEvent.click(screen.getByRole('button', { name: 'More browser actions' }));
        const menu = await screen.findByRole('dialog', { name: 'Browser actions' });
        const importBtn = within(menu).getByRole('button', { name: 'Import from browser' });
        const clearBtn = within(menu).getByRole('button', { name: /Clear browsing data/ });

        expect(importBtn.compareDocumentPosition(clearBtn) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);

        await userEvent.click(importBtn);
        expect(onOpenChromeImport).toHaveBeenCalledTimes(1);
        expect(screen.queryByRole('dialog', { name: 'Browser actions' })).toBeNull();
    });

    it('the close button closes the pane', async () => {
        const { onClosePane } = renderToolbar(pane([tab()]));
        await userEvent.click(screen.getByRole('button', { name: 'Close browser pane' }));
        expect(onClosePane).toHaveBeenCalled();
    });
});

describe('Address bar history suggestions', () => {
    const entries: HistoryEntry[] = [
        { url: 'https://github.com/amd/gaia', title: 'AMD GAIA Repository', visitCount: 5, lastVisitedAt: 200 },
        { url: 'https://gist.github.com/', title: 'GitHub Gist', visitCount: 2, lastVisitedAt: 100 },
    ];

    it('searches history while typing, joins the overlay registry, and navigates on click', async () => {
        const { result: overlay } = renderHook(() => useAppOverlayOpen());
        const api = fakeApi();
        const searchHistory = vi.fn(() => Promise.resolve(entries));
        api.searchHistory = searchHistory;

        renderToolbar(pane([tab({ url: null, title: 'New tab' })]), api);
        const address = screen.getByRole('textbox', { name: 'Address' });

        await userEvent.click(address);
        expect(searchHistory).not.toHaveBeenCalled();

        await userEvent.type(address, 'git');
        await waitFor(() => expect(searchHistory).toHaveBeenCalledWith('git', 6));

        const listbox = await screen.findByRole('listbox', { name: 'History suggestions' });
        expect(overlay.current).toBe(true);
        const options = within(listbox).getAllByRole('option');
        expect(options).toHaveLength(2);
        expect(options[0]).toHaveTextContent('AMD GAIA Repository');
        expect(options[0]).toHaveTextContent('https://github.com/amd/gaia');

        await userEvent.click(within(options[1]).getByRole('button'));
        expect(api.navigate).toHaveBeenCalledWith('tab-1', 'https://gist.github.com/');
        await waitFor(() => expect(screen.queryByRole('listbox')).toBeNull());
        expect(overlay.current).toBe(false);
    });

    it('supports ArrowDown/ArrowUp wrapping, Enter to navigate, and Escape to dismiss suggestions first', async () => {
        const { result: overlay } = renderHook(() => useAppOverlayOpen());
        const api = fakeApi();
        api.searchHistory = vi.fn(() => Promise.resolve(entries));

        renderToolbar(pane([tab({ url: null, title: 'New tab' })]), api);
        const address = screen.getByRole('textbox', { name: 'Address' });

        await userEvent.type(address, 'git');
        const listbox = await screen.findByRole('listbox', { name: 'History suggestions' });
        const options = () => within(listbox).getAllByRole('option');

        await userEvent.keyboard('{ArrowDown}');
        expect(options()[0]).toHaveAttribute('aria-selected', 'true');
        expect(options()[1]).toHaveAttribute('aria-selected', 'false');

        await userEvent.keyboard('{ArrowDown}');
        expect(options()[1]).toHaveAttribute('aria-selected', 'true');

        await userEvent.keyboard('{ArrowDown}');
        expect(options()[0]).toHaveAttribute('aria-selected', 'true');

        await userEvent.keyboard('{ArrowUp}');
        expect(options()[1]).toHaveAttribute('aria-selected', 'true');

        // First Escape closes the dropdown while keeping focus and the typed draft.
        await userEvent.keyboard('{Escape}');
        expect(screen.queryByRole('listbox')).toBeNull();
        expect(overlay.current).toBe(false);
        expect(address).toHaveFocus();
        expect(address).toHaveValue('git');

        // Typing again reopens suggestions; ArrowDown + Enter navigates directly.
        await userEvent.type(address, 'h');
        await screen.findByRole('listbox', { name: 'History suggestions' });
        await userEvent.keyboard('{ArrowDown}{Enter}');
        expect(api.navigate).toHaveBeenCalledWith('tab-1', 'https://github.com/amd/gaia');
        expect(screen.queryByRole('listbox')).toBeNull();
        expect(address).not.toHaveFocus();
    });
});

describe('Responsive', () => {
    const open = () => userEvent.click(screen.getByRole('button', { name: 'Responsive' }));

    it('a device preset emulates its screen, keeping the color scheme', async () => {
        const { api } = renderToolbar(pane([tab({ viewport: { size: null, colorScheme: 'dark', source: 'user' } })]));
        await open();
        await userEvent.click(screen.getByRole('button', { name: 'iPad Air' }));
        expect(api.setViewport).toHaveBeenCalledWith('tab-1', { size: { width: 820, height: 1180, mobile: true }, colorScheme: 'dark' });
    });

    it('rotate swaps width and height, and an exact size can be typed', async () => {
        const size = { width: 390, height: 844, mobile: true };
        const { api } = renderToolbar(pane([tab({ viewport: { size, colorScheme: null, source: 'user' } })]));
        await open();
        await userEvent.click(screen.getByRole('button', { name: 'Rotate' }));
        expect(api.setViewport).toHaveBeenLastCalledWith('tab-1', { size: { width: 844, height: 390, mobile: true }, colorScheme: null });
        const width = screen.getByRole('textbox', { name: 'Width' });
        await userEvent.clear(width);
        await userEvent.type(width, '1024');
        expect(width).toHaveValue('1024');
        expect(screen.getByRole('button', { name: 'Set' })).toBeEnabled();
        await userEvent.click(screen.getByRole('button', { name: 'Set' }));
        expect(api.setViewport).toHaveBeenLastCalledWith('tab-1', { size: { width: 1024, height: 844, mobile: false }, colorScheme: null });
    });

    it('dark mode alone keeps the pane size; back to fill and system gives control back', async () => {
        const { api } = renderToolbar(pane([tab()]));
        await open();
        await userEvent.click(screen.getByRole('button', { name: 'Dark' }));
        expect(api.setViewport).toHaveBeenLastCalledWith('tab-1', { size: null, colorScheme: 'dark' });
        await userEvent.click(screen.getByRole('button', { name: 'Fill pane' }));
        expect(api.setViewport).toHaveBeenLastCalledWith('tab-1', null);
    });

    it('says when GAIA chose the size', async () => {
        renderToolbar(pane([tab({ viewport: { size: { width: 390, height: 844, mobile: true }, colorScheme: null, source: 'agent' } })]));
        await open();
        expect(screen.getByText(/GAIA chose this/)).toBeInTheDocument();
    });
});

describe('private tabs', () => {
    it('the menu makes a tab private and shares it again, and the tab shows a lock', async () => {
        const { api } = renderToolbar(pane([tab()]));
        await userEvent.click(screen.getByRole('button', { name: 'More browser actions' }));
        await userEvent.click(screen.getByRole('button', { name: /Make this tab private/ }));
        expect(api.setControl).toHaveBeenCalledWith('tab-1', 'private');
    });

    it('a private tab offers to share it again', async () => {
        const { api } = renderToolbar(pane([tab({ control: 'private' })]));
        expect(screen.getByLabelText('Private')).toBeInTheDocument();
        await userEvent.click(screen.getByRole('button', { name: 'More browser actions' }));
        await userEvent.click(screen.getByRole('button', { name: /Share this tab with GAIA/ }));
        expect(api.setControl).toHaveBeenCalledWith('tab-1', 'shared');
    });
});

describe('AgentStrip', () => {
    const strip = (over: Partial<TabState>, turnRunning = true) => {
        const api = fakeApi();
        render(<AgentStrip tab={tab(over)} api={api} turnRunning={turnRunning} />);
        return api;
    };

    it('says GAIA is using the tab while it acts, and Pause hands it to the user', async () => {
        const api = strip({ agentActing: true, agentBusy: true });
        expect(screen.getByRole('status')).toHaveTextContent('GAIA is using this tab');
        await userEvent.click(screen.getByRole('button', { name: 'Pause' }));
        expect(api.setControl).toHaveBeenCalledWith('tab-1', 'user');
    });

    it('stays up while GAIA thinks between steps, and goes when the turn is over', () => {
        strip({ agentActing: true });
        expect(screen.getByRole('status')).toHaveTextContent('GAIA is using this tab');
        cleanup();
        strip({ agentActing: true }, false);
        expect(screen.queryByRole('status')).toBeNull();
        // A step still finishing in the page is shown whatever the turn says.
        strip({ agentActing: true, agentBusy: true }, false);
        expect(screen.getByRole('status')).toHaveTextContent('GAIA is using this tab');
        cleanup();
        // And a paused tab still offers its way back.
        strip({ agentActing: true, control: 'user' }, false);
        expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument();
    });

    it('keeps "reading" for reads', () => {
        strip({ agentBusy: true });
        expect(screen.getByRole('status')).toHaveTextContent('GAIA is reading this page');
    });

    it('a paused tab offers Resume', async () => {
        const api = strip({ control: 'user' });
        expect(screen.getByRole('status')).toHaveTextContent('GAIA is paused in this tab');
        await userEvent.click(screen.getByRole('button', { name: 'Resume' }));
        expect(api.setControl).toHaveBeenCalledWith('tab-1', 'shared');
    });

    it('a login-paused tab asks the user to sign in and offers Resume', async () => {
        const api = strip({ control: 'user', pauseReason: 'login' });
        const status = screen.getByRole('status');
        expect(status).toHaveTextContent('Sign in in this tab, then click Resume so GAIA can continue.');
        expect(status).toHaveClass('is-paused', 'is-login');
        await userEvent.click(screen.getByRole('button', { name: 'Resume' }));
        expect(api.setControl).toHaveBeenCalledWith('tab-1', 'shared');
    });

    it('a login-paused tab with a reason shows the model reason and offers Resume', async () => {
        const api = strip({ control: 'user', pauseReason: 'login', loginReason: 'Sign in with GitHub' });
        const status = screen.getByRole('status');
        expect(status).toHaveTextContent('Sign in in this tab (Sign in with GitHub), then click Resume so GAIA can continue.');
        expect(status).toHaveClass('is-paused', 'is-login');
        await userEvent.click(screen.getByRole('button', { name: 'Resume' }));
        expect(api.setControl).toHaveBeenCalledWith('tab-1', 'shared');
    });

    it('shows nothing while GAIA is idle in a shared tab', () => {
        strip({});
        expect(screen.queryByRole('status')).toBeNull();
    });
});

describe('Select element', () => {
    it('has nothing to pick on a new tab page', () => {
        renderToolbar(pane([tab({ url: null, title: 'New tab' })]));
        expect(screen.getByRole('button', { name: 'Select element' })).toBeDisabled();
    });

    it('starts and ends picking, and shows when it is on', async () => {
        const { api } = renderToolbar({ ...pane([tab()]), picking: true });
        const button = screen.getByRole('button', { name: 'Select element' });
        expect(button).toHaveAttribute('aria-pressed', 'true');
        await userEvent.click(button);
        expect(api.togglePicking).toHaveBeenCalledTimes(1);
    });

    it('the strip says how to pick, and Done ends it', async () => {
        const api = fakeApi();
        render(<PickStrip api={api} />);
        expect(screen.getByRole('status')).toHaveTextContent('Shift-click adds');
        await userEvent.click(screen.getByRole('button', { name: 'Done' }));
        expect(api.togglePicking).toHaveBeenCalledTimes(1);
    });
});

describe('Dev servers', () => {
    const server = (over: Partial<DevServerState> = {}): DevServerState => ({
        key: '0123456789abcdef',
        name: 'web',
        argv: ['npm', 'run', 'dev'],
        cwd: '/Users/ada/site',
        port: 5173,
        env: {},
        url: 'http://localhost:5173/',
        status: 'ready',
        pid: 4242,
        startedAt: 1,
        exitCode: null,
        logFile: '/tmp/web.log',
        chats: ['chat-1'],
        ...over,
    });

    afterEach(() => {
        act(() => useChatStore.setState({ currentSessionId: null, sessions: [] }));
    });

    it('names the chat that started each server', async () => {
        act(() => useChatStore.setState({
            currentSessionId: 'chat-1',
            sessions: [{ id: 'chat-2', title: 'Fix the login page' }] as Session[],
        }));
        renderToolbar({ ...pane([tab()]), devServers: [server(), server({ key: 'fedcba9876543210', name: 'api', chats: ['chat-2', 'chat-1'] })] });
        await userEvent.click(screen.getByRole('button', { name: 'Dev servers' }));
        expect(screen.getByRole('group', { name: 'Dev server web' })).toHaveTextContent('Started in this chat');
        expect(screen.getByRole('group', { name: 'Dev server api' })).toHaveTextContent('Started in Fix the login page');
    });

    it('lists each server with its status and port, opens it in the pane and stops it', async () => {
        const { api } = renderToolbar({ ...pane([tab()]), devServers: [server()] });
        const button = screen.getByRole('button', { name: 'Dev servers' });
        expect(button).toHaveAttribute('title', 'Dev servers: 1 running');
        await userEvent.click(button);
        const row = screen.getByRole('group', { name: 'Dev server web' });
        expect(row).toHaveTextContent('Running');
        expect(row).toHaveTextContent(':5173');
        expect(row).toHaveTextContent('npm run dev');
        await userEvent.click(screen.getByRole('button', { name: 'Stop' }));
        expect(api.stopDevServer).toHaveBeenCalledWith('0123456789abcdef');
        await userEvent.click(screen.getByRole('button', { name: 'Open in pane' }));
        expect(api.openTab).toHaveBeenCalledWith('http://localhost:5173/');
    });

    it('a stopped server can neither be opened nor stopped again', async () => {
        renderToolbar({ ...pane([tab()]), devServers: [server({ status: 'stopped', pid: null })] });
        await userEvent.click(screen.getByRole('button', { name: 'Dev servers' }));
        expect(screen.getByRole('group', { name: 'Dev server web' })).toHaveTextContent('Stopped');
        expect(screen.getByRole('button', { name: 'Open in pane' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Stop' })).toBeDisabled();
    });

    it('with none it says how to get one', async () => {
        renderToolbar(pane([tab()]));
        await userEvent.click(screen.getByRole('button', { name: 'Dev servers' }));
        expect(screen.getByText(/reads .gaia\/launch.json/)).toBeInTheDocument();
    });
});

describe('Signed-in sites', () => {
    const github: SignedInSite = { site: 'github.com', url: 'https://github.com/', cookieCount: 4 };
    const posthog: SignedInSite = { site: 'posthog.com', url: 'https://posthog.com/', cookieCount: 2 };
    const google: SignedInSite = { site: 'google.com', url: 'https://mail.google.com/', cookieCount: 8 };

    it('shows the empty state when no sites have saved cookies', async () => {
        renderToolbar(pane([tab()]));
        await userEvent.click(screen.getByRole('button', { name: 'Signed-in sites' }));
        expect(screen.getByText(/No saved site logins yet/)).toBeInTheDocument();
    });

    it('lists compact single-row signed-in sites without cookie counts, opens a site in the pane, and signs out', async () => {
        const api = fakeApi();
        api.listSignedInSites = vi.fn(() => Promise.resolve([github, posthog]));
        api.signOutSite = vi.fn(() => Promise.resolve([posthog]));
        renderToolbar(pane([tab()]), api);

        const button = screen.getByRole('button', { name: 'Signed-in sites' });
        await userEvent.click(button);

        const popover = await screen.findByRole('dialog', { name: 'Signed-in sites' });
        const githubRow = await within(popover).findByRole('group', { name: 'Saved session for github.com' });
        expect(githubRow).toHaveTextContent('github.com');
        expect(githubRow).not.toHaveTextContent(/cookies/i);
        expect(popover.querySelector('.bp-signed-sites-count')).toHaveTextContent('2');
        expect(button).toHaveAttribute('title', 'Signed-in sites (2)');

        await userEvent.click(within(githubRow).getByRole('button', { name: 'Open in pane' }));
        expect(api.openTab).toHaveBeenCalledWith('https://github.com/');

        await userEvent.click(button);
        const reopened = await screen.findByRole('dialog', { name: 'Signed-in sites' });
        const githubReopened = await within(reopened).findByRole('group', { name: 'Saved session for github.com' });

        // First click asks for confirmation instead of signing out immediately.
        await userEvent.click(within(githubReopened).getByRole('button', { name: 'Sign out' }));
        expect(api.signOutSite).not.toHaveBeenCalled();
        expect(within(githubReopened).getByRole('button', { name: 'Confirm sign out of github.com' })).toBeInTheDocument();

        // Cancel restores the default row actions without signing out.
        await userEvent.click(within(githubReopened).getByRole('button', { name: 'Cancel sign out' }));
        expect(api.signOutSite).not.toHaveBeenCalled();
        expect(within(githubReopened).getByRole('button', { name: 'Sign out' })).toBeInTheDocument();

        // Clicking Sign out then confirming signs out the site.
        await userEvent.click(within(githubReopened).getByRole('button', { name: 'Sign out' }));
        await userEvent.click(within(githubReopened).getByRole('button', { name: 'Confirm sign out of github.com' }));
        expect(api.signOutSite).toHaveBeenCalledWith('github.com');
        expect(within(reopened).queryByRole('group', { name: 'Saved session for github.com' })).toBeNull();
        expect(within(reopened).getByRole('group', { name: 'Saved session for posthog.com' })).toBeInTheDocument();
        expect(reopened.querySelector('.bp-signed-sites-count')).toHaveTextContent('1');
    });

    it('shows Import from browser in the Key popover only when empty, and hides it once signed-in sites exist', async () => {
        const onOpenEmpty = vi.fn();
        const emptyApi = fakeApi();
        emptyApi.listSignedInSites = vi.fn(() => Promise.resolve([]));
        emptyApi.previewChromeLogins = vi.fn(() => Promise.resolve({
            supported: true,
            profiles: [{ dir: 'Default', name: 'Personal' }],
            selectedProfile: 'Default',
            sites: [],
        }));
        renderToolbar(pane([tab()]), emptyApi, { onOpenChromeImport: onOpenEmpty, importSupported: true });

        await userEvent.click(screen.getByRole('button', { name: 'Signed-in sites' }));
        const emptyPopover = await screen.findByRole('dialog', { name: 'Signed-in sites' });
        const importBtn = await within(emptyPopover).findByRole('button', { name: 'Import from browser' });
        await userEvent.click(importBtn);
        expect(onOpenEmpty).toHaveBeenCalledTimes(1);
        cleanup();

        const populatedApi = fakeApi();
        populatedApi.listSignedInSites = vi.fn(() => Promise.resolve([github, posthog]));
        populatedApi.previewChromeLogins = vi.fn(() => Promise.resolve({
            supported: true,
            profiles: [{ dir: 'Default', name: 'Personal' }],
            selectedProfile: 'Default',
            sites: [],
        }));
        renderToolbar(pane([tab()]), populatedApi, { onOpenChromeImport: vi.fn(), importSupported: true });

        await userEvent.click(screen.getByRole('button', { name: 'Signed-in sites' }));
        const popover = await screen.findByRole('dialog', { name: 'Signed-in sites' });
        await within(popover).findByRole('group', { name: 'Saved session for github.com' });
        expect(within(popover).queryByRole('button', { name: 'Import from browser' })).toBeNull();
    });

    it('shows inline search only when more than 6 sites exist, filters sites and gmail, and resets on close', async () => {
        const sixSites: SignedInSite[] = [
            github,
            posthog,
            { site: 'slack.com', url: 'https://slack.com/', cookieCount: 1 },
            { site: 'notion.so', url: 'https://notion.so/', cookieCount: 1 },
            { site: 'linear.app', url: 'https://linear.app/', cookieCount: 1 },
            { site: 'figma.com', url: 'https://figma.com/', cookieCount: 1 },
        ];
        const sevenSites: SignedInSite[] = [
            google,
            ...sixSites,
        ];

        const sixApi = fakeApi();
        sixApi.listSignedInSites = vi.fn(() => Promise.resolve(sixSites));
        const firstView = render(<BrowserToolbar pane={pane([tab()])} api={sixApi} onClosePane={vi.fn()} addressRef={createRef()} />);
        await userEvent.click(screen.getByRole('button', { name: 'Signed-in sites' }));
        await screen.findByRole('group', { name: 'Saved session for github.com' });
        expect(screen.queryByRole('searchbox', { name: 'Filter sites…' })).toBeNull();
        firstView.unmount();

        const sevenApi = fakeApi();
        sevenApi.listSignedInSites = vi.fn(() => Promise.resolve(sevenSites));
        renderToolbar(pane([tab()]), sevenApi);

        const trigger = screen.getByRole('button', { name: 'Signed-in sites' });
        await userEvent.click(trigger);

        const search = await screen.findByRole('searchbox', { name: 'Filter sites…' });
        expect(screen.getByRole('group', { name: 'Saved session for google.com' })).toHaveTextContent('Google & Gmail');
        expect(screen.getAllByRole('group')).toHaveLength(7);

        await userEvent.type(search, 'git');
        expect(search).toHaveFocus();
        expect(screen.getAllByRole('group')).toHaveLength(1);
        expect(screen.getByRole('group', { name: 'Saved session for github.com' })).toBeInTheDocument();

        await userEvent.clear(search);
        await userEvent.type(search, 'gmail');
        expect(screen.getAllByRole('group')).toHaveLength(1);
        expect(screen.getByRole('group', { name: 'Saved session for google.com' })).toBeInTheDocument();

        await userEvent.clear(search);
        await userEvent.type(search, 'no-such-domain');
        expect(screen.queryByRole('group')).toBeNull();
        expect(screen.getByText('No matching sites')).toBeInTheDocument();

        await userEvent.keyboard('{Escape}');
        await userEvent.click(trigger);
        const reopenedSearch = await screen.findByRole('searchbox', { name: 'Filter sites…' });
        expect(reopenedSearch).toHaveValue('');
        expect(screen.getAllByRole('group')).toHaveLength(7);
    });

    it('live-refreshes when onSignedInSitesChanged fires', async () => {
        let onChanged: () => void = () => {};
        const api = fakeApi();
        let currentSites: SignedInSite[] = [github];
        api.listSignedInSites = vi.fn(() => Promise.resolve(currentSites));
        api.onSignedInSitesChanged = vi.fn((cb) => {
            onChanged = cb;
            return () => {};
        });
        renderToolbar(pane([tab()]), api);

        const button = screen.getByRole('button', { name: 'Signed-in sites' });
        await userEvent.click(button);
        expect(await screen.findByRole('group', { name: 'Saved session for github.com' })).toBeInTheDocument();

        currentSites = [];
        await act(async () => {
            onChanged();
            await Promise.resolve();
        });
        expect(screen.queryByRole('group', { name: 'Saved session for github.com' })).toBeNull();
        expect(screen.getByText(/No saved site logins yet/)).toBeInTheDocument();
    });
});
