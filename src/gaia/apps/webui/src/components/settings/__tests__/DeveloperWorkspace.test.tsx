// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { developer, type Workspace, type Submission, type Fix } from '../../../services/developer';
import { DeveloperWorkspace } from '../DeveloperWorkspace';

vi.mock('../../../services/developer', () => ({
    developer: {
        status: vi.fn(), doctor: vi.fn(), proposals: vi.fn(), feedback: vi.fn(),
        dismiss: vi.fn(), selfTest: vi.fn(), repair: vi.fn(), review: vi.fn(),
        verify: vi.fn(), correct: vi.fn(), preview: vi.fn(), stop: vi.fn(), open: vi.fn(),
        submission: vi.fn(), publish: vi.fn(), reconcile: vi.fn(), screenshot: vi.fn(),
    },
}));

const api = vi.mocked(developer);
const id = 'f'.repeat(32);
const revision = 'c'.repeat(40);
const ready = {
    git: true, gh: true, gaiacpp: true, fireworks_configured: true, github_signed_in: null,
    writable_fork: null, repair_prerequisites: true, missing: [],
};
const finding = { code: 'inbox/duplicate', task: 'Use two synthetic messages.', count: 2 };
const fix: Fix = { fix_id: id, revision, coder: 'gaia', finding: finding.code, status: 'verified' };
const submission: Submission = {
    fix_id: id, revision, base: 'b'.repeat(40), author: 'contributor',
    email: '1+contributor@users.noreply.github.com', branch: 'gaia/engineering-' + id,
    target: 'amd/gaia:main', remote: 'https://github.com/contributor/gaia.git',
    files: ['src/gaia/example.py'], title: 'Fix an issue', body: 'Verified with synthetic data.',
    approval: 'a'.repeat(64), diff: '-before\n+after\n',
};

let data: Workspace;
function button(name: string | RegExp) { return screen.getByRole('button', { name }); }
async function panel(name: RegExp) {
    fireEvent.click(await screen.findByRole('button', { name }));
}
beforeEach(() => {
    vi.resetAllMocks();
    data = { readiness: ready, proposals: { enabled: false, remaining: 2 }, findings: [finding],
        repairs: [fix], self_tests: [], preview: null };
    api.status.mockImplementation(async () => ({ ...data }));
    api.review.mockResolvedValue({ fix_id: id, revision, base: submission.base, files: submission.files, diff: submission.diff });
    api.submission.mockResolvedValue(submission);
});

describe('Local repair controls', () => {
    it.each([true, false])('checks a pending contribution on request after an upgrade (found %s)', async found => {
        data.repairs = [{ ...fix, status: 'publishing', needs_reconciliation: true }];
        const pr = 'https://github.com/amd/gaia/pull/123';
        api.reconcile.mockImplementation(async () => {
            data.repairs = [found ? { ...fix, status: 'published', pr } : { ...fix, status: 'edited' }];
            return data.repairs[0];
        });
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        const lookup = await screen.findByRole('button', { name: 'Check for an existing PR' });
        expect(api.reconcile).not.toHaveBeenCalled();
        expect(screen.queryByText('Review draft PR')).not.toBeInTheDocument();
        expect(screen.queryByText('View changes')).not.toBeInTheDocument();
        fireEvent.click(lookup);
        expect(api.reconcile).toHaveBeenCalledWith(id);
        if (found) expect(await screen.findByRole('link', { name: pr })).toHaveAttribute('href', pr);
        else expect(await screen.findByText('Needs testing')).toBeInTheDocument();
        expect(api.verify).not.toHaveBeenCalled();
        expect(api.publish).not.toHaveBeenCalled();
        expect(api.submission).not.toHaveBeenCalled();
    });

    it('checks GitHub on demand and does not attach feedback to a repair', async () => {
        api.doctor.mockResolvedValue({ ...ready, writable_fork: true, github_signed_in: true });
        api.feedback.mockResolvedValue({ code: finding.code });
        api.repair.mockResolvedValue({ fix_id: id });
        render(<DeveloperWorkspace native />);
        expect(await screen.findByLabelText('What went wrong?')).toBeInTheDocument();
        expect(api.doctor).not.toHaveBeenCalled();
        fireEvent.click(button('Check access'));
        await waitFor(() => expect(api.doctor).toHaveBeenCalledOnce());
        const input = screen.getByLabelText('What went wrong?');
        fireEvent.change(input, { target: { value: 'private-4491 problem with inbox' } });
        await waitFor(() => expect(button('Review scope')).toBeEnabled());
        fireEvent.click(button('Review scope'));
        await waitFor(() => expect(input).toHaveValue(''));
        expect(api.repair).not.toHaveBeenCalled();
        expect(screen.getByText(finding.task)).toBeInTheDocument();
        fireEvent.click(button('Propose a fix'));
        await waitFor(() => expect(api.repair).toHaveBeenCalledWith({ code: finding.code, allow_code: false }));
        expect(await screen.findByText('Verified')).toBeInTheDocument();
        expect(document.body.textContent).not.toContain('private-4491');
    });

    it('ties permission to run generated code to a single issue', async () => {
        data.findings.push({ ...finding, code: 'activity/layout' });
        api.repair.mockResolvedValue({ fix_id: id });
        render(<DeveloperWorkspace native />);
        const box = await screen.findByRole('checkbox', { name: /Allow generated/ });
        fireEvent.click(box);
        expect(button('Fix and test')).toBeEnabled();
        fireEvent.change(screen.getByRole('combobox', { name: 'Findings' }), { target: { value: 'activity/layout' } });
        expect(box).not.toBeChecked();
        fireEvent.click(box);
        fireEvent.click(button('Fix and test'));
        expect(api.repair).toHaveBeenCalledWith({ code: 'activity/layout', allow_code: true });
        await screen.findByText('Verified');
    });

    it('keeps auto-proposals opt-in and displays the remaining budget', async () => {
        api.proposals.mockImplementation(async body => { data.proposals = { ...body, remaining: 1 }; });
        render(<DeveloperWorkspace native />);
        const toggle = await screen.findByRole('checkbox', { name: /Propose fixes/ });
        expect(toggle).not.toBeChecked();
        fireEvent.click(toggle);
        expect(await screen.findByText(/Remaining proposals.*1$/)).toBeInTheDocument();
        expect(api.proposals).toHaveBeenCalledWith({ enabled: true });
        expect(api.repair).not.toHaveBeenCalled();
    });

    it('shows missing prerequisites and leaves automatic repairs off', async () => {
        data.readiness = { ...ready, git: false, repair_prerequisites: false, missing: ['git', 'upgrade'] };
        render(<DeveloperWorkspace native />);
        expect(await screen.findByText('Install Git and add it to PATH.')).toBeInTheDocument();
        expect(screen.getByText(/Update gaiacpp/)).toBeInTheDocument();
        expect(button('Propose a fix')).toBeDisabled();
        expect(screen.getByRole('checkbox', { name: /Propose fixes/ })).toBeDisabled();
        await panel(/Self-test/);
        expect(button('Run self-test')).toBeDisabled();
    });

    it('uses current local setup after checking the GitHub account', async () => {
        api.doctor.mockResolvedValue({ ...ready, writable_fork: true, github_signed_in: true });
        render(<DeveloperWorkspace native />);
        fireEvent.click(await screen.findByRole('button', { name: 'Check access' }));
        await waitFor(() => expect(button('Check access')).toBeEnabled());
        data.readiness = { ...ready, git: false, repair_prerequisites: false, missing: ['git'] };
        await panel(/Self-test/);
        expect(await screen.findByText('Install Git and add it to PATH.')).toBeInTheDocument();
        expect(button('Run self-test')).toBeDisabled();
        await panel(/Findings/);
        expect(button('Propose a fix')).toBeDisabled();
        expect(api.doctor).toHaveBeenCalledOnce();
    });

    it('allows tests without sending code to a different coder', async () => {
        api.selfTest.mockResolvedValue({ test_id: id });
        render(<DeveloperWorkspace native={false} />);
        expect(await screen.findByRole('button', { name: 'Propose a fix' })).toBeDisabled();
        await panel(/Self-test/);
        expect(screen.getByRole('checkbox', { name: /first reproduced/ })).toBeDisabled();
        fireEvent.change(screen.getByRole('combobox'), { target: { value: 'ui' } });
        fireEvent.click(button('Run self-test'));
        expect(api.selfTest).toHaveBeenCalledWith({ suite: 'ui', allow_code: true, repair: false });
        await waitFor(() => expect(button('Run self-test')).toBeEnabled());
    });

    it('shows only synthetic screenshots for the selected run and releases the URL', async () => {
        data.self_tests = [{ test_id: id, status: 'passed', suite: 'ui',
            checks: [{ suite: 'ui', passed: 6, failed: 0, status: 'passed' }],
            scenes: [{ scene: 'phone-dark', width: 390, height: 844, checked: 20, issues: [], clipped: 0, overflow: 0 }],
        }];
        api.screenshot.mockResolvedValue('blob:synthetic');
        const release = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
        render(<DeveloperWorkspace native />);
        await panel(/Self-test/);
        expect(await screen.findByAltText('phone-dark')).toHaveAttribute('src', 'blob:synthetic');
        expect(screen.getByText(/20 elements.*0 clipped/)).toBeInTheDocument();
        expect(api.screenshot).toHaveBeenCalledWith('tests', id, 'phone-dark', expect.anything());
        await panel(/Findings/);
        expect(release).toHaveBeenCalledWith('blob:synthetic');
        release.mockRestore();
    });

    it.each([
        ['no_changes', /finished without a patch/],
        ['limit', /reached its limit/],
        ['timeout', /reached its limit/],
        ['source_or_privacy', /privacy check blocked/],
    ] as const)('explains %s without exposing process output', async (reason, expected) => {
        data.repairs = [{ ...fix, reason, status: 'failed' }];
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(await screen.findByText(expected)).toBeInTheDocument();
        expect(screen.queryByText('Review draft PR')).not.toBeInTheDocument();
    });

    it('releases the prior screenshot when the same revision is checked again', async () => {
        const scene = { scene: 'phone-dark', width: 390, height: 844, checked: 20, issues: [], clipped: 0, overflow: 0 };
        data.repairs = [{ ...fix, scenes: [{ ...scene, image_id: 'a'.repeat(64) }] }];
        api.screenshot.mockResolvedValueOnce('blob:before').mockResolvedValue('blob:after');
        api.verify.mockImplementation(async () => {
            data.repairs = [{ ...fix, scenes: [{ ...scene, image_id: 'b'.repeat(64), checked: 24 }] }];
            return data.repairs[0];
        });
        const release = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(await screen.findByAltText('phone-dark')).toHaveAttribute('src', 'blob:before');
        fireEvent.click(button('View changes'));
        fireEvent.click(await screen.findByRole('button', { name: 'Run tests' }));
        expect(await screen.findByText(/24 elements/)).toBeInTheDocument();
        await waitFor(() => expect(screen.getByAltText('phone-dark')).toHaveAttribute('src', 'blob:after'));
        expect(release).toHaveBeenCalledWith('blob:before');
        release.mockRestore();
    });

    it('requires a review before testing an unverified proposal', async () => {
        data.repairs = [{ ...fix, status: 'edited' }];
        api.verify.mockResolvedValue(fix);
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(screen.queryByText('Review draft PR')).not.toBeInTheDocument();
        expect(screen.queryByText('Start preview')).not.toBeInTheDocument();
        fireEvent.click(button('View changes'));
        fireEvent.click(await screen.findByRole('button', { name: 'Run tests' }));
        expect(api.verify).toHaveBeenCalledWith(id, { revision, allow_code: true });
        await waitFor(() => expect(button('Run tests')).toBeEnabled());
    });

    it('asks separately before correcting the exact reviewed proposal and retesting', async () => {
        data.repairs = [{
            ...fix, status: 'failed_checks', automatic: true, can_correct: true,
            checks: [{ suite: 'mail_privacy', status: 'assertion', passed: 0, failed: 1 }],
        }];
        api.correct.mockImplementation(async () => {
            data.repairs = [{ ...fix, revision: '1'.repeat(40), attempts: 2 }];
            return data.repairs[0];
        });
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(await screen.findByText('Mail privacy')).toBeInTheDocument();
        expect(screen.getByText(/omit message and thread IDs/)).toBeInTheDocument();
        expect(screen.queryByText('Review draft PR')).not.toBeInTheDocument();
        expect(screen.queryByText('Correct and retest')).not.toBeInTheDocument();
        fireEvent.click(button('View changes'));
        const correct = await screen.findByRole('button', { name: 'Correct and retest' });
        expect(correct).toHaveAccessibleDescription(/Fireworks/);
        expect(api.correct).not.toHaveBeenCalled();
        fireEvent.click(correct);
        expect(api.correct).toHaveBeenCalledWith(id, { revision, allow_code: true, confirmation: 'CORRECT' });
        await waitFor(() => expect(screen.queryByText('Correct and retest')).not.toBeInTheDocument());
        expect(api.verify).not.toHaveBeenCalled();
        expect(api.publish).not.toHaveBeenCalled();
    });

    it.each(['regression', 'ui_regression', 'native_regression'])('reports %s on the original separately from passing tests', async suite => {
        data.repairs = [{ ...fix, checks: [
            { suite: 'pytest', status: 'passed', passed: 55, failed: 0 },
            { suite, status: 'passed', passed: 1, failed: 0 },
        ] }];
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(screen.getByText('Original code')).toBeInTheDocument();
        expect(screen.getByText('Failures reproduced · 1')).toBeInTheDocument();
        expect(screen.getByText('55 passed · 0 failed')).toBeInTheDocument();
        expect(screen.queryByText('1 passed · 0 failed')).not.toBeInTheDocument();
    });

    it('does not claim a baseline failure if the test also passed before the fix', async () => {
        data.repairs = [{ ...fix, status: 'failed_checks', checks: [
            { suite: 'regression', status: 'not_reproduced', passed: 0, failed: 1 },
        ] }];
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(screen.getByText('Could not reproduce')).toBeInTheDocument();
        expect(screen.queryByText('0 passed · 1 failed')).not.toBeInTheDocument();
        expect(screen.queryByText('Review draft PR')).not.toBeInTheDocument();
    });

    it.each([
        ['changed_test', 'Existing test changed. Keep the original and add a separate regression test.'],
        ['wrong_scope', 'This change went beyond the approved inbox skill and its tests.'],
        ['no_tests', 'Missing a runnable regression test.'],
    ])('explains %s without displaying internal codes or claiming that a test ran', async (status, label) => {
        data.repairs = [{ ...fix, status: 'failed_checks', checks: [
            { suite: 'regression', status, passed: 0, failed: 0 },
        ] }];
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(screen.getByText(label)).toBeInTheDocument();
        expect(screen.queryByText(status)).not.toBeInTheDocument();
        expect(screen.queryByText('0 passed · 0 failed')).not.toBeInTheDocument();
        expect(screen.queryByText('Review draft PR')).not.toBeInTheDocument();
    });

    it('distinguishes leftover temporary files from a build failure', async () => {
        data.preview = { fix_id: id, revision, status: 'failed', stage: 'cleanup' };
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        expect(screen.getByText(/could not remove all temporary files/i)).toBeInTheDocument();
        expect(screen.queryByText(/check local build tools/i)).not.toBeInTheDocument();
    });

    it('binds publication to the entire reviewed patch, destination and confirmation', async () => {
        api.publish.mockResolvedValue({ ...fix, status: 'published' });
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        fireEvent.click(button('Review draft PR'));
        const confirmation = await screen.findByLabelText(/Type PUBLISH/);
        expect(screen.getByText(submission.remote)).toBeInTheDocument();
        expect(screen.getByText(/users.noreply.github.com/)).toBeInTheDocument();
        expect(screen.getByText('+after')).toBeInTheDocument();
        expect(button('Push and open draft PR')).toBeDisabled();
        fireEvent.change(confirmation, { target: { value: 'publish' } });
        expect(button('Push and open draft PR')).toBeDisabled();
        expect(api.publish).not.toHaveBeenCalled();
        fireEvent.change(confirmation, { target: { value: 'PUBLISH' } });
        fireEvent.click(button('Push and open draft PR'));
        expect(api.publish).toHaveBeenCalledWith(id, { approval: submission.approval, confirmation: 'PUBLISH' });
        await waitFor(() => expect(screen.queryByLabelText(/Type PUBLISH/)).not.toBeInTheDocument());
    });

    it('forgets confirmation when a candidate changes on refresh', async () => {
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        fireEvent.click(button('Review draft PR'));
        const confirmation = await screen.findByLabelText(/Type PUBLISH/);
        fireEvent.change(confirmation, { target: { value: 'PUBLISH' } });
        data.repairs = [{ ...fix, revision: 'e'.repeat(40) }];
        await panel(/^Fixes/);
        await waitFor(() => expect(screen.queryByLabelText(/Type PUBLISH/)).not.toBeInTheDocument());
        expect(api.publish).not.toHaveBeenCalled();
    });

    it('starts a separate verified preview, requests its local link and can stop it', async () => {
        api.preview.mockImplementation(async () => { data.preview = { fix_id: id, revision, status: 'ready' }; });
        api.open.mockResolvedValue('http://gaia-' + id + '.localhost:1234/?launch=' + 'k'.repeat(32));
        api.stop.mockImplementation(async () => { data.preview = null; });
        render(<DeveloperWorkspace native />);
        await panel(/^Fixes/);
        fireEvent.click(button('Start preview'));
        expect(api.preview).toHaveBeenCalledWith(id, { revision, allow_code: true });
        const link = await screen.findByRole('link', { name: 'Open preview' });
        expect(link).toHaveAttribute('rel', 'noopener noreferrer');
        expect(api.open).toHaveBeenCalledWith(id);
        fireEvent.click(button('Stop preview'));
        expect(await screen.findByText('Start preview')).toBeInTheDocument();
        expect(api.stop).toHaveBeenCalledOnce();
    });

    it('discards all actions on a failed status check without showing a provider error', async () => {
        render(<DeveloperWorkspace native />);
        await screen.findByText(finding.task);
        api.status.mockRejectedValue(new Error('private-0098'));
        await act(async () => { fireEvent.click(button(/^Fixes/)); });
        expect(await screen.findByText(/Open Developer mode on this PC/)).toBeInTheDocument();
        expect(screen.queryByText('Review draft PR')).not.toBeInTheDocument();
        expect(document.body.textContent).not.toContain('private-0098');
    });
});
