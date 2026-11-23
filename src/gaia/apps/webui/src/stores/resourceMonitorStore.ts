// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Whether chats show the resource usage strip (off until someone turns it on), and which tile's details are open. */

import { create } from 'zustand';
import { log } from '../utils/logger';

const VISIBLE_KEY = 'gaia.resourceMonitor.visible';

function readVisible(): boolean {
    try {
        return window.localStorage.getItem(VISIBLE_KEY) === '1';
    } catch (err) {
        log.ui.warn('Resource usage setting unavailable; hiding it', err);
        return false;
    }
}

interface ResourceMonitorState {
    visible: boolean;
    setVisible: (visible: boolean) => void;
    /** Re-read the remembered setting (tests, and a second window's changes). */
    reload: () => void;
    /** The tile whose details are open, kept while moving between chats; not remembered across restarts. */
    detail: string | null;
    setDetail: (detail: string | null) => void;
}

export const useResourceMonitorStore = create<ResourceMonitorState>((set) => ({
    visible: readVisible(),
    setVisible: (visible) => {
        try {
            window.localStorage.setItem(VISIBLE_KEY, visible ? '1' : '0');
        } catch (err) {
            log.ui.warn('Could not remember the resource usage setting', err);
        }
        set({ visible });
    },
    reload: () => set({ visible: readVisible() }),
    detail: null,
    setDetail: (detail) => set({ detail }),
}));
