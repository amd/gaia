// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** How much of this PC GAIA may change. `system`: settings, windows, apps, devices and media. `apps`: also inside app windows. */
export type ComputerUseLevel = 'off' | 'system' | 'apps';

/** Why computer use cannot be turned on here. */
export type ComputerUseUnavailable = 'unsupported' | 'locked' | 'agent' | 'compact_model';

/** GET /api/computer-use. */
export interface ComputerUseView {
    /** The level a person saved on this PC. */
    level: ComputerUseLevel;
    /** Whether chat asks for the tools; the level still decides what they may do. */
    in_chat: boolean;
    unavailable: ComputerUseUnavailable | null;
    chat_model: string | null;
    /** A chat is answering, so turning it on would be refused. */
    busy: boolean;
    /** A change is saved, and the agent restarts once the current answer ends. */
    restart_pending: boolean;
}

/** What `window.gaiaAPI.computerUse.raise` resolves with. `refused` is the app's own reason code. */
export interface ComputerUseRaiseResult {
    /** True only when the person pressed Turn On in the app's dialog. */
    saved: boolean;
    refused?: string;
    message?: string;
}
