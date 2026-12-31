// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState } from 'react-native';

import { useQuery, useQueryClient } from '@tanstack/react-query';

import type { AddedSkills, SkillAccess, SkillSetup, SkillSetupRequest } from '@webui/types/api.gen';

import { GaiaApiError } from '@/api/errors';
import { describeError, useT } from '@/i18n/useT';

import { useGaiaClient } from './GaiaClientProvider';
import { requireClient } from './queries';

const LIVE_MS = 1000;
const IDLE_MS = 5000;
/** How often to look whether a check of the scripts has ended. */
const CHECK_MS = 3000;

/** Removed somewhere else: asking again would only fail the same way. */
const removed = (error: unknown) => error instanceof GaiaApiError && error.status === 404;

export const skillKeys = {
    all: ['skills'] as const,
    added: ['skills', 'added'] as const,
    files: ['skills', 'files'] as const,
    reviewer: ['skills', 'reviewer'] as const,
    setup: (name: string) => ['skills', 'setup', name] as const,
    access: (name: string) => ['skills', 'access', name] as const,
    activity: (name: string) => ['skills', 'activity', name] as const,
    chat: (sessionId: string) => ['skills', 'chat', sessionId] as const,
};

export function useSkillsClient() {
    const client = useGaiaClient();
    return useCallback(() => requireClient(client).skills, [client]);
}

/** The added skills, and the agent chats run on. */
export function useAddedSkills() {
    const skills = useSkillsClient();
    return useQuery<AddedSkills>({
        queryKey: skillKeys.added,
        enabled: useGaiaClient() !== null,
        queryFn: ({ signal }) => skills().listAdded(signal),
    });
}

/** Whether a skill may be added from a file. */
export function useSkillFiles() {
    const skills = useSkillsClient();
    return useQuery({ queryKey: skillKeys.files, queryFn: ({ signal }) => skills().getFiles(signal) });
}

export function useSkillReviewer(enabled: boolean) {
    const skills = useSkillsClient();
    return useQuery({ queryKey: skillKeys.reviewer, enabled, queryFn: ({ signal }) => skills().getReviewer(signal) });
}

export function useSkillAccess(name: string) {
    const skills = useSkillsClient();
    return useQuery<SkillAccess>({
        queryKey: skillKeys.access(name),
        queryFn: ({ signal }) => skills().getAccess(name, signal),
        refetchInterval: (q) => (!removed(q.state.error) && q.state.data && !q.state.data.code_on && q.state.data.safety.why === 'running' ? CHECK_MS : false),
    });
}

export function useSkillActivity(name: string) {
    const skills = useSkillsClient();
    return useQuery({ queryKey: skillKeys.activity(name), queryFn: async ({ signal }) => (await skills().getActivity(name, signal)).lines });
}

/** The levels this chat set for itself. */
export function useChatSkillLevels(sessionId: string, enabled: boolean) {
    const skills = useSkillsClient();
    return useQuery({
        queryKey: skillKeys.chat(sessionId),
        enabled,
        queryFn: async ({ signal }) => (await skills().getChatLevels(sessionId, signal)).skill_levels,
    });
}

export type SkillAct = (action: SkillSetupRequest['action'], step?: string, more?: Partial<SkillSetupRequest>) => Promise<boolean>;

/** An added skill's checklist and health, read again while anything is under way. */
export function useSkillSetup(name: string): { setup: SkillSetup | null; error: string | null; act: SkillAct } {
    const t = useT();
    const skills = useSkillsClient();
    const queryClient = useQueryClient();
    const [looked, setLooked] = useState(false);
    const [actError, setActError] = useState<string | null>(null);
    const [lookError, setLookError] = useState<string | null>(null);
    const latest = useRef(0);

    const query = useQuery<SkillSetup>({
        queryKey: skillKeys.setup(name),
        enabled: looked,
        queryFn: ({ signal }) => skills().getSetup(name, signal),
        refetchInterval: (q) => (removed(q.state.error) ? false : q.state.data?.steps.some((s) => s.live) ? LIVE_MS : IDLE_MS),
    });

    // Not a mutation: React Query would keep its variables, and one of them is a token.
    const act = useCallback<SkillAct>(
        async (action, step = '', more = {}) => {
            const mine = ++latest.current;
            const fail = action === 'look' ? setLookError : setActError;
            if (action !== 'look') setActError(null);
            const queryKey = skillKeys.setup(name);
            try {
                const next = await skills().runSetup(name, { action, step, ...more });
                // A read that left before this answer would bring the old state back.
                await queryClient.cancelQueries({ queryKey });
                if (mine === latest.current) {
                    queryClient.setQueryData(queryKey, next);
                    setLookError(null);
                }
                return true;
            } catch (err) {
                const text = describeError(err, t);
                const token = more.token?.trim();
                if (action !== 'look' || mine === latest.current) fail(token ? text.split(token).join('•••') : text);
                return false;
            }
        },
        [name, queryClient, skills, t],
    );

    // Whatever is already on the PC is ticked off before the list shows, and again after a sign-in in the browser.
    const actRef = useRef(act);
    useEffect(() => {
        actRef.current = act;
    }, [act]);
    useEffect(() => {
        void actRef.current('look').then(() => setLooked(true));
        const sub = AppState.addEventListener('change', (state) => {
            if (state === 'active') void actRef.current('look');
        });
        return () => sub.remove();
    }, [name]);

    const setup = query.data ?? null;
    // What the rows and the rest of the screen show follows what the checklist found.
    const state = setup && `${setup.status} ${setup.health.checked_at}`;
    useEffect(() => {
        if (!state) return;
        for (const queryKey of [skillKeys.added, skillKeys.access(name), skillKeys.activity(name)]) void queryClient.invalidateQueries({ queryKey });
    }, [state, name, queryClient]);

    return { setup, error: actError ?? (setup ? null : (lookError ?? (query.error ? describeError(query.error, t) : null))), act };
}
