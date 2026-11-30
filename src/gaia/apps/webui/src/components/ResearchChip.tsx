// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect } from 'react';
import { Telescope } from 'lucide-react';
import { useT } from '../i18n/useT';
import { researchOn, useChatStore } from '../stores/chatStore';
import { log } from '../utils/logger';
import { readInstalledSkills } from '../utils/installedSkills';
import { needsInstalledSkills, withResearchCommand } from '../utils/research';

/** Whether research mode is on for *sessionId* (null: the new-chat screen). */
export function useResearchMode(sessionId: string | null): boolean {
    return useChatStore((s) => researchOn(s, sessionId));
}

/** *text* as it is sent from *sessionId*: a `/research` turn while research mode is on. */
export function withResearch(text: string, sessionId: string | null): string {
    return withResearchCommand(text, researchOn(useChatStore.getState(), sessionId));
}

/**
 * Reads the installed skills when sending *text* from *sessionId* needs them:
 * research mode can't tell `/docx` from a topic until it has the list.
 * Rejects when the list can't be read, so the caller keeps the message.
 */
export async function readSkillsForResearch(text: string, sessionId: string | null): Promise<void> {
    if (!researchNeedsSkills(text, sessionId)) return;
    await readInstalledSkills();
}

/** True when `readSkillsForResearch` would have to wait: every other send stays in the same tick. */
export function researchNeedsSkills(text: string, sessionId: string | null): boolean {
    return needsInstalledSkills(text, researchOn(useChatStore.getState(), sessionId));
}

/**
 * Composer toggle: while on, each message is sent as a `/research` turn.
 * `compact` drops the label, for a crowded message box; the tooltip and
 * accessible name still say what it is.
 */
export function ResearchChip({ sessionId, disabled, localOnly, compact = false }: {
    /** The chat it switches; null on the new-chat screen. */
    sessionId: string | null;
    disabled?: boolean;
    localOnly?: boolean;
    compact?: boolean;
}) {
    const t = useT();
    const storeLocalOnly = useChatStore((s) => s.localOnly);
    const isLocalOnly = localOnly ?? storeLocalOnly;
    const on = useResearchMode(sessionId) && !isLocalOnly;
    const setResearch = useChatStore((s) => s.setResearch);
    const setOn = (value: boolean) => setResearch(sessionId, value);
    // Clear active Research mode if Local only turns on after it was armed.
    useEffect(() => {
        if (isLocalOnly && researchOn(useChatStore.getState(), sessionId)) {
            setResearch(sessionId, false);
        }
    }, [isLocalOnly, sessionId, setResearch]);
    // Read ahead, so a `/<skill>` command rarely waits at send; a failure here is reported by that send.
    useEffect(() => {
        if (!on) return;
        readInstalledSkills().catch(
            (e: unknown) => log.chat.warn('Research mode could not read the installed skills; a /<name> message will ask again', e),
        );
    }, [on]);
    const title = isLocalOnly
        ? t('composer.researchLocalOnlyTitle')
        : on ? t('composer.researchOnTitle') : t('composer.researchOffTitle');
    return (
        <button
            type="button"
            className={`composer-chip composer-chip-research${on ? ' is-on' : ''}`}
            onClick={() => { if (!isLocalOnly) setOn(!on); }}
            disabled={disabled || isLocalOnly}
            aria-pressed={on}
            aria-label={t('composer.research')}
            title={title}
        >
            <Telescope size={13} aria-hidden="true" />
            {!compact && <span className="composer-chip-label" dir="auto">{t('composer.research')}</span>}
        </button>
    );
}
