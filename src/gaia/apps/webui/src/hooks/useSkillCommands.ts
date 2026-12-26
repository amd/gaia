// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import type { SkillInfo } from '../types';
import { readInstalledSkills, useInstalledSkills } from '../utils/installedSkills';
import { commandAtCaret, filterSkillCommands, type TypedCommand } from '../utils/skillCommand';
import { matchBuiltinCommands } from '../utils/builtinCommands';
import { browserPaneApi } from '../stores/browserPaneStore';
import { useT } from '../i18n/useT';

type Status = 'loading' | 'ready' | 'error';

export interface SkillCommands {
    /** Whether the list shows under the composer's text. */
    open: boolean;
    status: Status;
    error: string | null;
    /** Installed skills matching what is typed after `/`, ranked best-first. */
    matches: SkillInfo[];
    selected: number;
    select: (index: number) => void;
    /** Hide the list until the text changes. */
    dismiss: () => void;
    /** The `/` word at the caret, which a picked name replaces. */
    word: TypedCommand | null;
}

/**
 * The skills a `/` command can run, for the `/` word at the caret: at the
 * start of the text or after a space, anywhere in it. *caret* is null while
 * a range is selected. Read fresh each time a `/` starts, so a skill added a
 * moment ago is offered.
 */
export function useSkillCommands(value: string, caret: number | null): SkillCommands {
    const t = useT();
    const word = caret === null ? null : commandAtCaret(value, caret);
    const typing = word !== null;
    const skills = useInstalledSkills();
    const [status, setStatus] = useState<Status>('loading');
    const [error, setError] = useState<string | null>(null);
    const [selected, setSelected] = useState(0);
    const [dismissedAt, setDismissedAt] = useState<string | null>(null);

    useEffect(() => {
        if (!typing) return;
        let live = true;
        setStatus((s) => (s === 'ready' ? s : 'loading'));
        readInstalledSkills().then(
            () => {
                if (!live) return;
                setStatus('ready');
                setError(null);
            },
            (e: unknown) => {
                if (!live) return;
                setStatus('error');
                setError(e instanceof Error ? e.message : String(e));
            },
        );
        return () => { live = false; };
    }, [typing]);

    const typed = word?.typed.toLowerCase() ?? null;
    useEffect(() => { setSelected(0); }, [typed]);

    // Built-in commands (e.g. /gaia-browser, also matched by /browser) come first on desktop.
    const desktop = !!browserPaneApi();
    const builtins = typed === null ? [] : matchBuiltinCommands(typed, desktop, (key) => t(key));
    const builtinNames = new Set(builtins.map((b) => b.name));
    // An always-on skill (GAIA's voice) shapes every answer; there is nothing to run.
    const skillMatches = typed === null || !skills
        ? []
        : filterSkillCommands(Array.from(skills.values()).filter((s) => !s.always_on && !builtinNames.has(s.name)), typed);
    const matches = [...builtins, ...skillMatches];
    const effectiveStatus: Status = builtins.length > 0 ? 'ready' : status;
    const open = typing && dismissedAt !== value && (effectiveStatus !== 'ready' || matches.length > 0);
    const select = useCallback((index: number) => setSelected(index), []);
    const dismiss = useCallback(() => setDismissedAt(value), [value]);

    return { open, status: effectiveStatus, error, matches, selected: Math.min(selected, Math.max(matches.length - 1, 0)), select, dismiss, word };
}
