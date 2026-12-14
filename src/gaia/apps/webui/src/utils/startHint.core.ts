// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** How the model server's start hint is worded, shared by the web UI and the phone app; no DOM, no stores. */

import { isolate } from '../i18n/registry';
import type { Translate } from '../i18n/translator';
import type { SystemStatus } from '../types';

/** True for a remedy that sends a person to a terminal for GAIA's own setup, which the app handles. */
export function namesSetupCommand(text: string | null | undefined): boolean {
    return /gaia init/i.test(text ?? '');
}

/** The backend's sentence for a model server GAIA doesn't run (`OTHER_SERVER_START_HINT`). */
const OTHER_SERVER_START_HINT = "GAIA doesn't run this model server, so it can't start it. Start it the way you usually do."; // english: matched against the backend's text

/** The same sentence after the address of the server the user chose (`chosen_server_start_hint`). */
const CHOSEN_SERVER_AT = /^The model server GAIA uses is at (\S+)\. (.*)$/s;

/** The backend's English start instruction in the app's language; one with a command or path in it shows as written. */
export function startInstructionText(t: Translate, text: string | null | undefined): string | null {
    if (!text) return null;
    if (text === OTHER_SERVER_START_HINT) return t('server.otherServerStart');
    const chosen = CHOSEN_SERVER_AT.exec(text);
    if (chosen && chosen[2] === OTHER_SERVER_START_HINT) {
        return `${t('server.chosenServerAt', { address: isolate(chosen[1], 'ltr') })} ${t('server.otherServerStart')}`;
    }
    return text;
}

/** A command reads left to right inside any sentence, so an Arabic colon or dash stays on its own side. */
const ltr = (command: string): string => isolate(command, 'ltr');

type StartHintStatus = Pick<SystemStatus, 'start_instruction' | 'start_hint_key' | 'start_hint_params'>;

/** The backend's start hint, worded by its key with its parts; an unknown key, or missing parts, shows the English sentence as sent. */
export function startHintText(t: Translate, status: StartHintStatus | null | undefined): string | null {
    if (!status) return null;
    const params = status.start_hint_params ?? {};
    switch (status.start_hint_key) {
        case 'other_server':
            return t('server.otherServerStart');
        case 'chosen_server': {
            const address = params.address;
            if (typeof address !== 'string' || !address) break;
            return `${t('server.chosenServerAt', { address })} ${t('server.otherServerStart')}`;
        }
        case 'windows_tray':
            return t('server.startHint.windowsTray');
        case 'macos_app':
            return t('server.startHint.macosApp');
        case 'not_installed':
            return t('server.startHint.notInstalled');
        case 'service_context': {
            const contextSize = params.context_size;
            const command = params.command;
            if (contextSize === undefined || typeof command !== 'string' || !command) break;
            return t('server.startHint.serviceContext', { contextSize, command: ltr(command) });
        }
        case 'run_command': {
            const command = params.command;
            if (typeof command !== 'string' || !command) break;
            return t('server.startHint.runCommand', { command: ltr(command) });
        }
        case 'macos_app_or_command': {
            const command = params.command;
            if (typeof command !== 'string' || !command) break;
            return t('server.startHint.macosAppOrCommand', { command: ltr(command) });
        }
        case 'windows_shells': {
            const { command, powershell_command: powershellCommand } = params;
            if (typeof command !== 'string' || !command || typeof powershellCommand !== 'string' || !powershellCommand) break;
            return t('server.startHint.windowsShells', { command: ltr(command), powershellCommand: ltr(powershellCommand) });
        }
        default:
            break;
    }
    return startInstructionText(t, status.start_instruction);
}

/** True when this PC has no model server yet, the one case setup, not waiting, fixes. */
export function needsLocalSetup(status: SystemStatus | null | undefined): boolean {
    return !!status && !status.lemonade_running
        && (status.start_hint_key === 'not_installed'
            || namesSetupCommand(status.start_command) || namesSetupCommand(status.start_instruction));
}
