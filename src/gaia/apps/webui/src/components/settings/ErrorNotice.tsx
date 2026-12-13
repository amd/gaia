// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ChevronDown } from 'lucide-react';
import { useT, type Translate } from '../../i18n/useT';
import { useChatStore } from '../../stores/chatStore';
import { isServerDown } from '../../utils/serverDown';
import type { SystemStatus } from '../../types';

export { isServerDown };

/** True for a remedy that sends a person to a terminal for GAIA's own setup, which the app handles. */
export function namesSetupCommand(text: string | null | undefined): boolean {
    return /gaia init/i.test(text ?? '');
}

/** The backend's sentence for a model server GAIA doesn't run (`OTHER_SERVER_START_HINT`). */
const OTHER_SERVER_START_HINT = "GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.";

/** The same sentence after the address of the server the user chose (`chosen_server_start_hint`). */
const CHOSEN_SERVER_AT = /^The model server GAIA uses is at (\S+)\. (.*)$/s;

/** The backend's English start instruction in the app's language; one with a command or path in it shows as written. */
export function startInstructionText(t: Translate, text: string | null | undefined): string | null {
    if (!text) return null;
    if (text === OTHER_SERVER_START_HINT) return t('server.otherServerStart');
    const chosen = CHOSEN_SERVER_AT.exec(text);
    if (chosen && chosen[2] === OTHER_SERVER_START_HINT) {
        return `${t('server.chosenServerAt', { address: chosen[1] })} ${t('server.otherServerStart')}`;
    }
    return text;
}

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
            return t('server.startHint.serviceContext', { contextSize, command });
        }
        case 'run_command': {
            const command = params.command;
            if (typeof command !== 'string' || !command) break;
            return t('server.startHint.runCommand', { command });
        }
        case 'macos_app_or_command': {
            const command = params.command;
            if (typeof command !== 'string' || !command) break;
            return t('server.startHint.macosAppOrCommand', { command });
        }
        case 'windows_shells': {
            const { command, powershell_command: powershellCommand } = params;
            if (typeof command !== 'string' || !command || typeof powershellCommand !== 'string' || !powershellCommand) break;
            return t('server.startHint.windowsShells', { command, powershellCommand });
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

/** Reopens setup on local models, with a way back. */
export function SetUpLocalButton({ className = 'btn-secondary' }: { className?: string }) {
    const t = useT();
    return (
        <button type="button" className={className} onClick={() => window.dispatchEvent(new CustomEvent('gaia:set-up-local'))}>
            {t('settings.errors.setUpLocal')}
        </button>
    );
}

/** An error in plain words; a server failure keeps its raw text one click away. */
export function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
    const t = useT();
    const setupNeeded = useChatStore((s) => needsLocalSetup(s.systemStatus));
    if (!isServerDown(message)) return <p className="settings-error" role="alert">{message}</p>;
    return (
        <div className="settings-notice" role="alert">
            <strong>{t(setupNeeded ? 'settings.errors.notInstalledTitle' : 'settings.errors.serverDownTitle')}</strong>
            <p>{t(setupNeeded ? 'settings.errors.notInstalled' : 'settings.errors.serverDown')}</p>
            {setupNeeded && <SetUpLocalButton className="btn-primary" />}
            {onRetry && (
                <button type="button" className="btn-secondary" onClick={onRetry}>{t('settings.key.checkAgain')}</button>
            )}
            <details className="settings-more">
                <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.errors.details')}</summary>
                <bdi dir="ltr" className="settings-notice-raw">{message}</bdi>
            </details>
        </div>
    );
}
