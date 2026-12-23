// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render } from '@testing-library/react-native';
import { Profiler } from 'react';
import { AppState, Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { tEn } from '@webui/i18n/translator';

import type { WhatsNewStatus } from '@/api/client.types';
import { GaiaApiError } from '@/api/errors';
import { createFakeClient } from '@/api/fake';
import { GaiaClientProvider } from '@/data';
import { setAppActivity } from '@/state/appActivity';
import { applyEvent, beginTurn, useChatStreamStore } from '@/state/chatStreams';
import { ThemeProvider } from '@/ui';
import { sheetStore } from '@/ui/overlays/sheetStore';

import { launchedFromOutside } from './launchOrigin';
import { QUIET_MS } from './quietMoment';
import { WhatsNewHost } from './WhatsNewHost';

let mockPath = '/chat/abc';
jest.mock('expo-router', () => ({ useIsFocused: () => true, usePathname: () => mockPath }));
jest.mock('./launchOrigin', () => ({ launchedFromOutside: jest.fn() }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const DUE: WhatsNewStatus = {
    due: true,
    version: '0.26.0',
    releases: [{ version: '0.26.0', url: 'https://github.com/amd/gaia/releases/tag/v0.26.0', new: ['A new thing'], fixed: ['A fixed thing'], more: 2 }],
    earlier: 0,
    releases_url: 'https://github.com/amd/gaia/releases',
};

function mount(client: ReturnType<typeof createFakeClient>) {
    return render(
        <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
            <GaiaClientProvider client={client}>
                <ThemeProvider>
                    <WhatsNewHost />
                </ThemeProvider>
            </GaiaClientProvider>
        </SafeAreaProvider>,
    );
}

const shownTitles = () => Object.values(sheetStore.getState().entries).filter((e) => e.open).map((e) => e.title);

const advance = async (ms: number) => {
    await act(async () => {
        await jest.advanceTimersByTimeAsync(ms);
    });
    await act(async () => {
        await Promise.resolve();
    });
};
const flush = () => advance(0);

describeNative('WhatsNewHost', () => {
    beforeEach(() => {
        jest.useFakeTimers();
        sheetStore.reset();
        mockPath = '/chat/abc';
        (launchedFromOutside as jest.Mock).mockResolvedValue(false);
        setAppActivity({ composerFocused: false, composerHasText: false, drawerOpen: false, voiceOpen: false, dictating: false, micPrompt: false, viewerOpen: false, openedFromOutside: false });
    });
    afterEach(() => {
        jest.restoreAllMocks();
        jest.useRealTimers();
    });

    it('opens after 5 quiet seconds and records it as shown only then', async () => {
        const client = createFakeClient({ whatsNew: DUE });
        await mount(client);
        await flush();
        await advance(QUIET_MS - 1);
        expect(client.whatsNewMarks.count).toBe(0);
        expect(shownTitles()).toEqual([]);
        await advance(1);
        expect(client.whatsNewMarks.count).toBe(1);
        expect(shownTitles()).toEqual([tEn('whatsNew.title')]);
    });

    it('stays closed while the person types, and the 5 s start over once they stop', async () => {
        const client = createFakeClient({ whatsNew: DUE });
        await mount(client);
        await flush();
        await advance(QUIET_MS - 1000);
        await act(async () => { setAppActivity({ composerFocused: true, composerHasText: true }); });
        await advance(QUIET_MS * 3);
        expect(shownTitles()).toEqual([]);
        expect(client.whatsNewMarks.count).toBe(0);
        await act(async () => { setAppActivity({ composerFocused: false, composerHasText: false }); });
        await advance(QUIET_MS - 1);
        expect(shownTitles()).toEqual([]);
        await advance(1);
        expect(shownTitles()).toEqual([tEn('whatsNew.title')]);
    });

    it('waits on screens that are not a chat', async () => {
        mockPath = '/settings';
        const client = createFakeClient({ whatsNew: DUE });
        await mount(client);
        await flush();
        await advance(QUIET_MS * 2);
        expect(client.whatsNewMarks.count).toBe(0);
    });

    it('is skipped for the launch when a notification or link opened the app', async () => {
        (launchedFromOutside as jest.Mock).mockResolvedValue(true);
        const client = createFakeClient({ whatsNew: DUE });
        await mount(client);
        await flush();
        await advance(QUIET_MS * 2);
        expect(shownTitles()).toEqual([]);
        expect(client.whatsNewMarks.count).toBe(0);
    });

    it('is not marked shown when the app goes to the background before a quiet moment', async () => {
        let listener: (state: string) => void = () => undefined;
        jest.spyOn(AppState, 'addEventListener').mockImplementation(((_: string, fn: (state: string) => void) => {
            listener = fn;
            return { remove: () => undefined };
        }) as never);
        const client = createFakeClient({ whatsNew: DUE });
        await mount(client);
        await flush();
        await advance(QUIET_MS - 1000);
        await act(async () => { listener('background'); });
        await advance(QUIET_MS * 2);
        expect(client.whatsNewMarks.count).toBe(0);
        expect(shownTitles()).toEqual([]);
    });

    it('shows nothing when no list is due, and never marks one shown', async () => {
        const client = createFakeClient({ whatsNew: { due: false, version: '0.26.0', releases: null, earlier: 0, releases_url: 'https://github.com/amd/gaia/releases' } });
        await mount(client);
        await flush();
        await advance(QUIET_MS * 2);
        expect(shownTitles()).toEqual([]);
        expect(client.whatsNewMarks.count).toBe(0);
    });

    it('stays quiet when the PC says another app already showed it (409)', async () => {
        const client = createFakeClient({ whatsNew: DUE, whatsNewShownError: new GaiaApiError(409, 'settled') });
        await mount(client);
        await flush();
        await advance(QUIET_MS);
        expect(shownTitles()).toEqual([]);
    });

    it('opens at the next quiet moment when quiet broke while the shown POST was in flight, without a second POST', async () => {
        const client = createFakeClient({ whatsNew: DUE });
        let release: () => void = () => undefined;
        const gate = new Promise<void>((r) => { release = r; });
        const mark = client.markWhatsNewShown.bind(client);
        client.markWhatsNewShown = jest.fn(async () => { await gate; return mark(); });
        await mount(client);
        await flush();
        await advance(QUIET_MS);
        expect(client.markWhatsNewShown).toHaveBeenCalledTimes(1);
        await act(async () => { setAppActivity({ composerFocused: true, composerHasText: true }); });
        await act(async () => { release(); });
        await flush();
        expect(shownTitles()).toEqual([]);
        await advance(QUIET_MS * 2);
        expect(shownTitles()).toEqual([]);
        await act(async () => { setAppActivity({ composerFocused: false, composerHasText: false }); });
        await advance(QUIET_MS - 1);
        expect(shownTitles()).toEqual([]);
        await advance(1);
        expect(shownTitles()).toEqual([tEn('whatsNew.title')]);
        expect(client.markWhatsNewShown).toHaveBeenCalledTimes(1);
    });

    it('does not re-render for each token of a reply, only when a chat becomes busy or idle', async () => {
        const commits = jest.fn();
        await render(
            <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
                <GaiaClientProvider client={createFakeClient({})}>
                    <ThemeProvider>
                        <Profiler id="host" onRender={commits}>
                            <WhatsNewHost />
                        </Profiler>
                    </ThemeProvider>
                </GaiaClientProvider>
            </SafeAreaProvider>,
        );
        await flush();
        await act(async () => { useChatStreamStore.setState({ turns: { a: beginTurn() }, resolved: {} }); });
        const started = commits.mock.calls.length;
        for (let i = 0; i < 20; i++) {
            await act(async () => {
                useChatStreamStore.setState((s) => ({ turns: { a: applyEvent(s.turns.a!, { type: 'chunk', content: `t${i} ` }) } }));
            });
        }
        expect(commits.mock.calls.length).toBe(started);
        useChatStreamStore.setState({ turns: {}, resolved: {} });
    });
});
