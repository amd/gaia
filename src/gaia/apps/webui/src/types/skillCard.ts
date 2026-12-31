// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What the agent sends about an added skill's command: on its approval card, and with its result. */
export interface SkillCard {
    name: string;
    kind?: 'read' | 'change' | 'irreversible';
    /** The reviewed action's name, e.g. "Add a comment"; empty for a command its review doesn't list. */
    label?: string;
    /** `label` with this command's values filled in. */
    sentence?: string;
    action?: string;
    always_label?: string;
    /** The skill's service signed the person out and the step waits for them. */
    sign_in?: boolean;
    outcome?: 'ran' | 'failed' | 'not_approved' | 'not_done';
    why?: string;
}
