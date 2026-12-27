// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The words on what an automation delivered. Pure, so the phone app shares it. */

import { dateLocale, type Translate } from '../i18n/translator';
import type { MessageKey } from '../i18n/registry';
import type { AutomationOrigin } from '../types';

/** "14:05" today, "Mon, Dec 21, 14:05" on another day. */
function dueTime(epochSeconds: number, t: Translate): string {
    const at = new Date(epochSeconds * 1000);
    const today = at.toDateString() === new Date().toDateString();
    return new Intl.DateTimeFormat(dateLocale(t), {
        ...(today ? {} : { weekday: 'short', day: 'numeric', month: 'short' }), hour: '2-digit', minute: '2-digit',
    }).format(at);
}

/** "Reminder", or "Automations" for a notice from GAIA itself. */
export function automationKind(kind: string, t: Translate): string {
    return kind ? t(`settings.automations.kind.${kind}` as MessageKey) : t('settings.section.automations');
}

/** The automation's name, or '' when the text already says it. */
export function automationName(origin: AutomationOrigin, text: string): string {
    return origin.kind && !text.toLowerCase().includes(origin.name.toLowerCase()) ? origin.name : '';
}

export function automationDue(origin: AutomationOrigin, t: Translate): string {
    return t(origin.late ? 'automation.late' : 'automation.due', { time: dueTime(origin.due_at, t) });
}
