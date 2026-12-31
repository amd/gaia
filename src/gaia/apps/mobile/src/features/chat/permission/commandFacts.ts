// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { cmdReading, decodedPowerShell } from '@webui/components/shownText';
import type { GaiaNotification } from '@webui/types/agent';
import { unseen, unseenCommand, unseenStrict } from '@webui/utils/calendarApproval.core';
import { askedFiles } from '@webui/utils/permissionFiles.core';
import { COMMAND_SUMMARY_TOOLS, splitCommandSummary, summarize } from '@webui/utils/permissionPrompts.core';

export interface CommandFacts {
    /** The command the call runs, or '' when it runs none. */
    command: string;
    /** What a base64 PowerShell part runs. */
    decoded: string;
    /** How cmd.exe reads a line with `^` escapes, when that differs. */
    reading: string;
    /** Something in it doesn't show as written. */
    hidden: boolean;
    /** The words may stand in for the command until the person asks to see it. */
    canFold: boolean;
}

/** What a call's own text hides, and whether its plain words may stand in for it. */
export function commandFacts(prompt: GaiaNotification, onWindows: boolean): CommandFacts {
    const args = prompt.toolArgs ?? {};
    const relayed = Object.keys(args).length === 0 && COMMAND_SUMMARY_TOOLS.has(prompt.tool ?? '') ? splitCommandSummary(prompt.summary ?? '') : null;
    const command = typeof args.command === 'string' ? args.command : (relayed?.command ?? '');
    const decoded = command ? decodedPowerShell(command) : '';
    const read = onWindows && command.includes('^') ? cmdReading(command) : '';
    const hidden =
        [command, decoded].some(unseenCommand) ||
        [args.code, relayed?.extras, command || askedFiles(prompt) ? '' : summarize(prompt).text].some(unseen) ||
        [args.path, args.working_directory, relayed?.folder].some(unseenStrict);
    const words = prompt.inWords;
    const risky = typeof args._risk_note === 'string' && args._risk_note !== '';
    // This phone's engine may not decode UTF-16, so any PowerShell line is shown rather than trusted to have been read.
    const unread = /\b(powershell|pwsh)\b/i.test(command);
    return {
        command,
        decoded,
        reading: read === command ? '' : read,
        hidden,
        canFold: !!words && !words.showCommand && !risky && !hidden && !decoded && !unread && prompt.skill?.kind !== 'irreversible',
    };
}
