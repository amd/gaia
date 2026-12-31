// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render } from '@testing-library/react-native';
import type { ReactElement } from 'react';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import type { AddedSkill, SkillAccess, SkillLinkEntry, SkillSafety, SkillSetup, SkillSetupStep } from '@webui/types/api.gen';

import type { FakeGaiaClient } from '@/api/fake';
import { GaiaClientProvider } from '@/data';
import { UIProvider } from '@/ui';
import { sheetStore } from '@/ui/overlays/sheetStore';

const NAME = 'acme-tracker';

export const addedSkill = (over: Partial<AddedSkill> = {}): AddedSkill => ({ name: NAME, status: 'working', detail: '', level: 'read-write', checked_at: '', ...over });

export const skillStep = (over: Partial<SkillSetupStep>): SkillSetupStep => ({
    id: 's1', kind: 'program', state: '', text: '', detail: '', program: '', path: '', can_run: false, commands: [], approval: '', live: null,
    read_only: false, shared_with: [], skill: '', skill_added: false, url: '', variable: '', ...over,
});

export const skillSetup = (over: Partial<SkillSetup> = {}): SkillSetup => ({
    name: NAME, status: 'working', setup_state: 'done', steps: [], health: { state: 'working', checked_at: '', checks: [] }, ...over,
});

export const skillAccess = (over: Partial<SkillAccess> = {}): SkillAccess => ({
    name: NAME, level: 'read-only', code_on: true, commands: [], always_run: [], overlaps: [], used_instead: false,
    safety: { result: 'passed', why: '', detail: '', model: '', checked_at: '' }, ...over,
});

export const skillSafety = (over: Partial<SkillSafety> = {}): SkillSafety => ({
    result: 'passed', why: '', detail: '', commands: [], unsorted: [], concerns: [], scripted_notes: [], model: 'Test-Model', hosted: false,
    drafted_by: 'author', review: '', scripted: 'passed', setup: [], ...over,
});

export const reviewEntry = (over: Partial<SkillLinkEntry> = {}): SkillLinkEntry => ({
    name: NAME, description: 'Work with Acme Tracker issues.', version: '1.0', path: NAME, verdict: 'ALLOW', findings: [], has_code: false,
    installed: false, installed_from: '', installed_version: '', update: false, error: null, permissions: [], permissions_unreadable: false,
    safety: skillSafety(), ...over,
});

/** Mounts a screen over a fake PC, with the sheets it opens. */
export async function mountWith(client: FakeGaiaClient, ui: ReactElement): Promise<QueryClient> {
    // The store outlives a test, and so would a sheet it left open.
    sheetStore.reset();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    await render(
        <QueryClientProvider client={queryClient}>
            <GaiaClientProvider client={client}>
                <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
                    <UIProvider>{ui}</UIProvider>
                </SafeAreaProvider>
            </GaiaClientProvider>
        </QueryClientProvider>,
    );
    return queryClient;
}
