// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ChatPhases } from '@webui/utils/chatAlerts.core';

import type { LiveRuns } from '@/features/chats/chatList';

/** From this width the chat list stays on screen beside the page, as the web sidebar does. */
export const PERMANENT_DRAWER_MIN_WIDTH = 768;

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

/** The running chats as the drawer's dots read them; one blocked on a prompt is also awaiting. */
export function liveRunsOf(phases: ChatPhases, queued: readonly string[]): LiveRuns {
    const awaiting = Object.fromEntries(Object.entries(phases).filter(([, phase]) => phase !== 'running'));
    return { running: Object.keys(phases), queued: queued.filter((id) => id in phases), awaiting, prompting: [] };
}
