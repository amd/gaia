// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as mainApi from '../../../services/api';
import { ApiError } from '../../../services/apiErrors';
import * as api from '../../../services/skillsApi';
import { useActiveAgentStore } from '../../../stores/activeAgentStore';
import { useSkillDialogStore } from '../../../stores/skillDialogStore';
import type { SkillAccess, SkillLinkEntry, SkillSafety, SkillSetup, SkillSetupStep } from '../../../types/api.gen';
import { SkillDialog } from '../SkillDialog';
import { SkillDropArea } from '../SkillDropArea';
import { SkillsChip } from '../SkillsChip';

vi.mock('../../../services/skillsApi');
vi.mock('../../../services/api');
const mocked = vi.mocked(api);

const safety = (over: Partial<SkillSafety> = {}): SkillSafety => ({
    commands: [
        { id: 'list', command: 'python list.py', flagged: '', kind: 'read', label: 'List tickets', template: '' },
        { id: 'add', command: 'python add.py {text}', flagged: '', kind: 'change', label: 'Add a comment', template: '' },
    ],
    concerns: [], detail: '', drafted_by: 'gaia', hosted: false, model: 'Qwen', result: 'review', review: 'review', scripted: 'passed',
    scripted_notes: [], setup: [], unsorted: [], why: 'unproven_model', ...over,
});
const entry = (over: Partial<SkillLinkEntry> = {}): SkillLinkEntry => ({
    description: 'Works with tickets', error: null, findings: [], has_code: true, installed: false, installed_from: '', installed_version: '',
    name: 'acme-tracker', path: 'acme-tracker', permissions: [], permissions_unreadable: false, safety: safety(), update: false, verdict: 'WARN', version: '1.0.0', ...over,
} as SkillLinkEntry);
const step = (over: Partial<SkillSetupStep>): SkillSetupStep => ({
    id: 's1', kind: 'token', state: '', text: '', detail: '', url: '', program: '', skill: '', skill_added: false, commands: [], can_run: false,
    approval: '', shared_with: [], read_only: false, live: null, ...over,
} as SkillSetupStep);
const setup = (over: Partial<SkillSetup> = {}): SkillSetup => ({
    name: 'acme-tracker', status: 'needs_setup', detail: '', steps: [step({})], health: { checked_at: '', checks: [], state: '' }, ...over,
} as SkillSetup);
const access = (over: Partial<SkillAccess> = {}): SkillAccess => ({
    always_run: [], code_on: true, commands: [], level: 'read-only', name: 'acme-tracker', overlaps: [],
    safety: { checked_at: '', detail: '', model: '', result: 'passed', why: '' }, used_instead: false, ...over,
});

const drop = () => useSkillDialogStore.setState({ view: { kind: 'add', file: new File(['z'], 'acme-tracker.zip') } });
const manage = () => useSkillDialogStore.setState({ view: { kind: 'skill', name: 'acme-tracker' } });

beforeEach(() => {
    vi.clearAllMocks();
    useSkillDialogStore.setState({ view: null, waiting: [], filesOn: true, revision: 0 });
    mocked.runSkillSetup.mockResolvedValue(setup());
    mocked.getSkillSetup.mockResolvedValue(setup());
    mocked.getSkillAccess.mockResolvedValue(access());
    mocked.getSkillActivity.mockResolvedValue({ name: 'acme-tracker', lines: [] });
});

describe('the drop box in Settings', () => {
    const zip = new File(['z'], 'acme-tracker.zip');
    beforeEach(() => {
        useSkillDialogStore.setState({ filesOn: false });
        mocked.getSkillReviewer.mockResolvedValue({ hosted: false, model: 'Qwen' } as never);
    });

    it('turns adding from a file on when a skill is dropped, then opens its review', async () => {
        mocked.setSkillFiles.mockResolvedValue({ enabled: true });
        const { container } = render(<SkillDropArea title="Drop it" turnsOn />);
        fireEvent.drop(container.querySelector('.skill-drop')!, { dataTransfer: { files: [zip], items: [], types: ['Files'] } });
        await waitFor(() => expect(useSkillDialogStore.getState().view).toEqual({ kind: 'add', file: zip }));
        expect(mocked.setSkillFiles).toHaveBeenCalledWith(true);
        expect(useSkillDialogStore.getState().filesOn).toBe(true);
    });

    it('says why and opens nothing when that cannot be turned on', async () => {
        mocked.setSkillFiles.mockRejectedValue(new Error('down'));
        render(<SkillDropArea title="Drop it" turnsOn />);
        fireEvent.change(screen.getByLabelText('Choose file', { selector: 'input' }), { target: { files: [zip] } });
        expect(await screen.findByRole('alert')).toBeInTheDocument();
        expect(useSkillDialogStore.getState().view).toBeNull();
    });

    it('changes nothing when no file was chosen, and stays hidden elsewhere while off', () => {
        const { rerender, container } = render(<SkillDropArea title="Drop it" turnsOn />);
        fireEvent.change(screen.getByLabelText('Choose file', { selector: 'input' }), { target: { files: [] } });
        expect(mocked.setSkillFiles).not.toHaveBeenCalled();
        rerender(<SkillDropArea title="Drop it" />);
        expect(container).toBeEmptyDOMElement();
    });
});

describe('reviewing a dropped skill', () => {
    it('says what it does and that its scripts stay off, then lands on setup', async () => {
        mocked.previewSkillPackage.mockResolvedValue({ skills: [entry()], pin: 'p1' } as never);
        mocked.addSkillPackage.mockResolvedValue({ added: [{ name: 'acme-tracker' }], failed: {} } as never);
        drop();
        render(<SkillDialog onTry={vi.fn()} />);
        const add = await screen.findByRole('button', { name: 'Add without scripts' });
        expect(screen.getByText(/look things up and make changes.*starts read-only/)).toBeInTheDocument();
        expect(screen.getByText(/isn't proven for checking scripts yet.*Its scripts stay off/)).toBeInTheDocument();
        fireEvent.click(add);
        await waitFor(() => expect(useSkillDialogStore.getState().view).toEqual({ kind: 'setup', name: 'acme-tracker' }));
        expect(mocked.addSkillPackage).toHaveBeenCalledWith(expect.any(File), 'p1', ['acme-tracker'], []);
    });

    it('offers no way to add one the check blocked', async () => {
        mocked.previewSkillPackage.mockResolvedValue({ skills: [entry({ safety: safety({ result: 'blocked', why: 'review_harmful' }) })], pin: 'p1' } as never);
        drop();
        render(<SkillDialog onTry={vi.fn()} />);
        expect(await screen.findByText(/could do harm/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /^Add|^Replace/ })).not.toBeInTheDocument();
    });

    it('replaces a same-named skill only by name', async () => {
        mocked.previewSkillPackage.mockResolvedValue({ skills: [entry({ installed: true, installed_from: 'github.com/a/b' })], pin: 'p1' } as never);
        mocked.addSkillPackage.mockResolvedValue({ added: [{ name: 'acme-tracker' }], failed: {} } as never);
        drop();
        render(<SkillDialog onTry={vi.fn()} />);
        fireEvent.click(await screen.findByRole('button', { name: 'Replace' }));
        await waitFor(() => expect(mocked.addSkillPackage).toHaveBeenCalledWith(expect.any(File), 'p1', ['acme-tracker'], ['acme-tracker']));
    });
});

describe('setup and the skill page', () => {
    it('sends a pasted token once and never leaves it on screen', async () => {
        useSkillDialogStore.setState({ view: { kind: 'setup', name: 'acme-tracker' } });
        render(<SkillDialog onTry={vi.fn()} />);
        const box = await screen.findByLabelText('Paste the token');
        expect(box).toHaveAttribute('type', 'password');
        fireEvent.change(box, { target: { value: 'tok-secret' } });
        mocked.runSkillSetup.mockResolvedValue(setup({ status: 'working', steps: [step({ state: 'done' })] }));
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        await waitFor(() => expect(mocked.runSkillSetup).toHaveBeenCalledWith('acme-tracker', { action: 'token', step: 's1', token: 'tok-secret' }));
        expect(document.body.innerHTML).not.toContain('tok-secret');
        await waitFor(() => expect(screen.queryByDisplayValue('tok-secret')).not.toBeInTheDocument());
    });

    it('asks before letting a skill make changes, and not before taking that away', async () => {
        mocked.runSkillSetup.mockResolvedValue(setup({ status: 'working', steps: [] }));
        mocked.setSkillAccess.mockResolvedValue(access({ level: 'read-write' }));
        manage();
        render(<SkillDialog onTry={vi.fn()} />);
        fireEvent.click(await screen.findByRole('button', { name: 'Read and write' }));
        expect(mocked.setSkillAccess).not.toHaveBeenCalled();
        fireEvent.click(await screen.findByRole('button', { name: 'Allow changes' }));
        await waitFor(() => expect(mocked.setSkillAccess).toHaveBeenCalledWith('acme-tracker', 'read-write', true));
        mocked.setSkillAccess.mockResolvedValue(access({ level: 'off' }));
        await waitFor(() => expect(screen.getByRole('button', { name: 'Off' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Off' }));
        await waitFor(() => expect(mocked.setSkillAccess).toHaveBeenLastCalledWith('acme-tracker', 'off'));
    });

    it('takes one kept answer back without touching the others', async () => {
        mocked.runSkillSetup.mockResolvedValue(setup({ status: 'working', steps: [] }));
        const kept = [{ action: 'add', all_changes: false, granted_at: '', label: 'Add a comment', via: 'desktop' }, { action: '', all_changes: true, granted_at: '', label: '', via: 'phone' }];
        mocked.getSkillAccess.mockResolvedValue(access({ level: 'read-write', always_run: kept }));
        mocked.dropSkillAlwaysRun.mockResolvedValue(access({ level: 'read-write', always_run: [kept[1]] }));
        manage();
        render(<SkillDialog onTry={vi.fn()} />);
        fireEvent.click(await screen.findByRole('button', { name: 'Ask again before: Add a comment' }));
        await waitFor(() => expect(mocked.dropSkillAlwaysRun).toHaveBeenCalledWith('acme-tracker', 'add', false));
        await waitFor(() => expect(screen.queryByText('Add a comment')).not.toBeInTheDocument());
        expect(screen.getByText('All its changes')).toBeInTheDocument();
    });

    it('keeps a change when a load that began before it ends after it', async () => {
        const kept = [{ action: 'add', all_changes: false, granted_at: '', label: 'Add a comment', via: 'desktop' }];
        let endLoad = () => {};
        let checked = (_: SkillSetup) => {};
        mocked.runSkillSetup.mockReturnValue(new Promise((done) => { checked = done; }));
        mocked.getSkillAccess
            .mockResolvedValueOnce(access({ level: 'read-write', always_run: kept }))
            .mockReturnValue(new Promise((done) => { endLoad = () => done(access({ level: 'read-write', always_run: kept })); }));
        mocked.dropSkillAlwaysRun.mockResolvedValue(access({ level: 'read-write', always_run: [] }));
        manage();
        render(<SkillDialog onTry={vi.fn()} />);
        const again = await screen.findByRole('button', { name: 'Ask again before: Add a comment' });
        await act(async () => checked(setup({ status: 'working', steps: [], health: { ...setup({}).health, checked_at: 'later' } })));
        expect(mocked.getSkillAccess).toHaveBeenCalledTimes(2);
        fireEvent.click(again);
        await waitFor(() => expect(screen.queryByText('Add a comment')).not.toBeInTheDocument());
        await act(async () => endLoad());
        expect(screen.queryByText('Add a comment')).not.toBeInTheDocument();
    });

    it('waits for a check of the scripts, then shows how it ended', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        try {
            const off = (why: string) => access({ code_on: false, safety: { checked_at: '', detail: '', model: 'Qwen', result: 'review', why } });
            mocked.runSkillSetup.mockResolvedValue(setup({ status: 'working', steps: [] }));
            mocked.getSkillAccess.mockResolvedValue(off('unproven_model'));
            mocked.trustSkillCode.mockResolvedValue({ name: 'acme-tracker', trusted: false, verdict: 'CHECKING', reason: 'Still running.', findings: [] });
            manage();
            render(<SkillDialog onTry={vi.fn()} />);
            const check = await screen.findByRole('button', { name: 'Check scripts' });
            mocked.getSkillAccess.mockResolvedValue(off('running'));
            fireEvent.click(check);
            expect(await screen.findByText(/Checking its scripts/)).toBeInTheDocument();
            expect(screen.queryByRole('alert')).not.toBeInTheDocument();
            expect(screen.getByRole('button', { name: 'Check scripts' })).toBeDisabled();
            mocked.getSkillAccess.mockResolvedValue(access());
            await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
            expect(screen.queryByRole('button', { name: 'Check scripts' })).not.toBeInTheDocument();
        } finally {
            vi.useRealTimers();
        }
    });

    it('stops asking once the skill was removed somewhere else during a check', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        try {
            mocked.runSkillSetup.mockResolvedValue(setup({ status: 'working', steps: [] }));
            mocked.getSkillAccess.mockResolvedValue(access({ code_on: false, safety: { checked_at: '', detail: '', model: '', result: 'review', why: 'running' } }));
            manage();
            render(<SkillDialog onTry={vi.fn()} />);
            expect(await screen.findByText(/Checking its scripts/)).toBeInTheDocument();
            const removed = new ApiError('It is not there.', 404, 'It is not there.', null);
            mocked.getSkillAccess.mockRejectedValue(removed);
            mocked.getSkillSetup.mockRejectedValue(removed);
            await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
            expect(screen.getByRole('alert')).toBeInTheDocument();
            expect(screen.queryByText(/Checking its scripts/)).not.toBeInTheDocument();
            const asked = [mocked.getSkillAccess.mock.calls.length, mocked.getSkillSetup.mock.calls.length];
            await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
            expect([mocked.getSkillAccess.mock.calls.length, mocked.getSkillSetup.mock.calls.length]).toEqual(asked);
        } finally {
            vi.useRealTimers();
        }
    });

    it('removes a skill after asking, and closes', async () => {
        mocked.runSkillSetup.mockResolvedValue(setup({ status: 'working', steps: [] }));
        manage();
        render(<SkillDialog onTry={vi.fn()} />);
        fireEvent.click(await screen.findByRole('button', { name: 'Remove' }));
        const sure = screen.getAllByRole('button', { name: 'Remove' });
        fireEvent.click(sure[sure.length - 1]);
        await waitFor(() => expect(vi.mocked(mainApi.removeSkill)).toHaveBeenCalledWith('acme-tracker'));
        await waitFor(() => expect(useSkillDialogStore.getState().view).toBeNull());
    });
});

describe('SkillsChip', () => {
    beforeEach(() => {
        useActiveAgentStore.setState({ current: 'gaiacpp' } as never);
        mocked.getChatSkillLevels.mockResolvedValue({ session_id: 'c1', skill_levels: {} });
    });
    const added = (level: 'read-only' | 'read-write') => mocked.listAddedSkills.mockResolvedValue({ skills: [{ name: 'acme-tracker', level, status: 'working', detail: '', checked_at: '' }], agent: 'gaiacpp' });

    it('stays away until a skill was added', async () => {
        mocked.listAddedSkills.mockResolvedValue({ skills: [], agent: 'gaiacpp' });
        const { container } = render(<SkillsChip sessionId="c1" />);
        await waitFor(() => expect(mocked.listAddedSkills).toHaveBeenCalled());
        expect(container).toBeEmptyDOMElement();
    });

    it('lowers a skill for this chat, and never offers more than its own level', async () => {
        added('read-only');
        mocked.setChatSkillLevel.mockResolvedValue({ session_id: 'c1', skill_levels: { 'acme-tracker': 'off' } });
        render(<SkillsChip sessionId="c1" />);
        fireEvent.click(await screen.findByRole('button', { name: /Skills 1\/1/ }));
        const levels = await screen.findByRole('group', { name: /What acme-tracker may do/ });
        expect(within(levels).queryByRole('button', { name: 'Read and write' })).not.toBeInTheDocument();
        fireEvent.click(within(levels).getByRole('button', { name: 'Off' }));
        await waitFor(() => expect(mocked.setChatSkillLevel).toHaveBeenCalledWith('c1', 'acme-tracker', 'off'));
        expect(await screen.findByRole('button', { name: /Skills 0\/1/ })).toBeInTheDocument();
    });
});
