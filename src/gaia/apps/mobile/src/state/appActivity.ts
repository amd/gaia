// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';

interface AppActivityState {
    /** The message box has the cursor. */
    composerFocused: boolean;
    /** The message box holds text that was not sent. */
    composerHasText: boolean;
    /** The chat-list drawer is open over the screen. */
    drawerOpen: boolean;
    /** The full-screen voice mode is open. */
    voiceOpen: boolean;
    /** Dictation through the composer mic is listening or working. */
    dictating: boolean;
    /** The mic explainer or the denied-mic card is showing. */
    micPrompt: boolean;
    /** The full-screen image viewer is open. */
    viewerOpen: boolean;
    /** A notification tap or a link opened the app (or moved it) during this launch. */
    openedFromOutside: boolean;
}

/** What the person is doing right now, for the things that wait for a quiet moment (the What's new sheet). */
export const useAppActivity = create<AppActivityState>(() => ({
    composerFocused: false,
    composerHasText: false,
    drawerOpen: false,
    voiceOpen: false,
    dictating: false,
    micPrompt: false,
    viewerOpen: false,
    openedFromOutside: false,
}));

export function setAppActivity(patch: Partial<AppActivityState>): void {
    useAppActivity.setState(patch);
}
