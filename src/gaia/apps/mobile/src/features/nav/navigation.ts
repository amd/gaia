// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ActiveRuns } from '@/api/client.types';
import type { ChatPhases } from '@webui/utils/chatAlerts.core';

import type { LiveRuns } from '@/features/chats/chatList';
import type { ChatTurn } from '@/state/chatStreams';

/** From this width (iPad landscape and up) the chat list stays on screen beside the page; below it the drawer is an overlay. */
export const PERMANENT_DRAWER_MIN_WIDTH = 1024;

/** The permanent sidebar's width. */
export const PERMANENT_DRAWER_WIDTH = 320;

export interface DrawerOptionsInput {
    width: number;
    largeText: boolean;
    /** The web build reads a left-to-right layout manager, so a right-to-left page needs the drawer placed explicitly. */
    webRtl: boolean;
}

/**
 * The sidebar sits on the inline-start side. Native: `drawerPosition` is a physical side that defaults from
 * I18nManager.isRTL, so leave it unset (an explicit value could only disagree with the flipped layout).
 * Web: the overlay slides in by physical `left`/`right`, so rtl needs 'right'; the permanent one is a flex
 * row that the page's dir="rtl" already reverses, so 'left' puts it on the right.
 */
export function drawerPosition(permanent: boolean, webRtl: boolean) {
    if (!webRtl) return undefined;
    return permanent ? ('left' as const) : ('right' as const);
}

export function drawerScreenOptions({ width, largeText, webRtl }: DrawerOptionsInput) {
    const permanent = width >= PERMANENT_DRAWER_MIN_WIDTH;
    return {
        headerShown: false,
        freezeOnBlur: true,
        drawerType: permanent ? ('permanent' as const) : ('front' as const),
        // At large text sizes one word of a label is wider than the default drawer.
        drawerStyle: permanent
            ? { width: PERMANENT_DRAWER_WIDTH, borderLeftWidth: 0, borderRightWidth: 0 }
            : largeText
              ? { width: '100%' as const }
              : undefined,
        drawerPosition: drawerPosition(permanent, webRtl),
    };
}

/** Where back lands from a chat opened cold; also the drawer navigator's first route. */
export const INITIAL_ROUTE = 'index';

export interface Navigator {
    replace(href: { pathname: '/chat/[id]'; params: { id: string } } | '/new' | '/'): void;
}

/** Replaces, so back from a chat never walks through every chat visited. */
export function openChat(router: Navigator, sessionId: string): void {
    router.replace({ pathname: '/chat/[id]', params: { id: sessionId } });
}

export function openNewChat(router: Navigator): void {
    router.replace('/new');
}

export function activeChatId(pathname: string): string | null {
    const match = /^\/chat\/([^/]+)\/?$/.exec(pathname);
    if (!match) return null;
    try {
        return decodeURIComponent(match[1]);
    } catch {
        return null; // Malformed percent-encoding names no chat.
    }
}

/**
 * What the drawer shows live: this phone's own turns, plus the PC's runs (another device's turn,
 * a chat waiting for the GPU) from GET /api/chat/active.
 */
export function liveRunsFromTurns(turns: Readonly<Record<string, ChatTurn>>, active?: ActiveRuns): LiveRuns {
    return liveRunsFromKey(liveTurnsKey(turns), active);
}

/** A primitive digest of the non-idle turns (id and whether each awaits the person), so a store selector re-renders only when it changes. */
export function liveTurnsKey(turns: Readonly<Record<string, ChatTurn>>): string {
    const live: [string, boolean][] = [];
    for (const [id, turn] of Object.entries(turns)) {
        if (turn.status !== 'idle') live.push([id, !!(turn.pendingPermission || turn.pendingQuestion)]);
    }
    return JSON.stringify(live);
}

export function liveRunsFromKey(key: string, active?: ActiveRuns): LiveRuns {
    const running: string[] = [];
    const awaiting: Record<string, unknown> = { ...active?.awaiting_user };
    for (const [id, waits] of JSON.parse(key) as [string, boolean][]) {
        running.push(id);
        if (waits) awaiting[id] = true;
    }
    for (const id of active?.session_ids ?? []) if (!running.includes(id)) running.push(id);
    return { running, queued: active?.queued ?? [], awaiting, prompting: [] };
}

/** The running chats as the drawer's dots read them; one blocked on a prompt is also awaiting. */
export function liveRunsOf(phases: ChatPhases, queued: readonly string[]): LiveRuns {
    const awaiting = Object.fromEntries(Object.entries(phases).filter(([, phase]) => phase !== 'running'));
    return { running: Object.keys(phases), queued: queued.filter((id) => id in phases), awaiting, prompting: [] };
}
