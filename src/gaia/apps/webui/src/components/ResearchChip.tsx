// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect } from 'react';
import { Telescope, X } from 'lucide-react';
import type { AddItem } from './AddMenu';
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

/** The plus menu's Research switch: while on, each message is sent as a `/research` turn. */
export function useResearchItem(sessionId: string | null, disabled?: boolean): AddItem {
    const t = useT();
    const on = useResearchMode(sessionId);
    const setResearch = useChatStore((s) => s.setResearch);
    // Read ahead, so a `/<skill>` command rarely waits at send; a failure here is reported by that send.
    useEffect(() => {
        if (!on) return;
        readInstalledSkills().catch(
            (e: unknown) => log.chat.warn('Research mode could not read the installed skills; a /<name> message will ask again', e),
        );
    }, [on]);
    return {
        key: 'research', Icon: Telescope, label: t('composer.research'), note: t('composer.researchNote'),
        title: on ? t('composer.researchOnTitle') : t('composer.researchOffTitle'),
        pressed: on, disabled, onPick: () => setResearch(sessionId, !on),
    };
}

/** Beside the plus while research mode is on; a click turns it off. */
export function ResearchChip({ sessionId, disabled }: {
    /** The chat it switches; null on the new-chat screen. */
    sessionId: string | null;
    disabled?: boolean;
}) {
    const t = useT();
    const on = useResearchMode(sessionId);
    const setResearch = useChatStore((s) => s.setResearch);
    if (!on) return null;
    return (
        <button
            type="button"
            className="composer-chip composer-chip-research is-on"
            onClick={() => setResearch(sessionId, false)}
            disabled={disabled}
            aria-pressed={true}
            aria-label={t('composer.research')}
            title={t('composer.researchOnTitle')}
        >
            <Telescope size={13} aria-hidden="true" />
            <span className="composer-chip-label" dir="auto">{t('composer.research')}</span>
            <X size={12} aria-hidden="true" />
        </button>
    );
}
