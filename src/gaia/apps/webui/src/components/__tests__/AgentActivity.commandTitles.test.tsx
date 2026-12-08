// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A shell step is titled in plain words, in the chosen language; opening it shows the exact command. */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AgentActivity, toolRowText } from '../AgentActivity';
import { enMessages } from '../../i18n/locales/en';
import { stripIsolates } from '../../i18n/registry';
import { tEn, translator } from '../../i18n/useT';
import { localizeCommandTitle, localizeLiveStatus } from '../../utils/liveStatus';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

const tAr = translator('ar');
const ARABIC = /[؀-ۿ]/;
const COMMAND = 'cd ~/.gemini/antigravity/conversations; python3 -c "import sqlite3; c=sqlite3.connect(\'x\')"';

function shellStep(narration: string, opts: Partial<AgentStep> = {}): AgentStep {
    return {
        id: 1, type: 'tool', label: 'Using tool', tool: 'run_shell_command', narration,
        detail: `command: ${COMMAND}`, active: false, success: true, timestamp: 1,
        commandOutput: { command: COMMAND, stdout: 'chats: 12', stderr: '', returnCode: 0 },
        ...opts,
    };
}

/** Each `activity.cmd.*` template filled with sample words, as the backend writes it. */
const SAMPLES = Object.entries(enMessages)
    .filter(([key]) => key.startsWith('activity.cmd.') && !key.startsWith('activity.cmd.more.'))
    .map(([key, english]) => [key, english.replace(/\{(\w+)\}/g, (_, name: string) => `${name}-x`)]);

describe('localizeCommandTitle', () => {
    it.each(SAMPLES)('reads %s back in English and translates it to Arabic', (_key, title) => {
        expect(localizeCommandTitle(tEn, title)).toBe(title);
        const arabic = stripIsolates(localizeCommandTitle(tAr, title) ?? '');
        expect(arabic).toMatch(ARABIC);
        for (const name of title.match(/\w+-x/g) ?? []) expect(arabic).toContain(name);
    });

    it('counts the other steps by each language’s own rule', () => {
        expect(localizeCommandTitle(tEn, 'Checking git status and 1 more step')).toBe('Checking git status and 1 more step');
        expect(localizeCommandTitle(tEn, 'Checking git status and 2 more steps')).toBe('Checking git status and 2 more steps');
        expect(stripIsolates(localizeCommandTitle(tAr, 'Checking git status and 2 more steps') ?? '')).toContain('التحقق من حالة git، وخطوات أخرى: 2');
    });

    it('reads nothing else as a title', () => {
        expect(localizeCommandTitle(tAr, 'Looking around the project')).toBeNull();
        expect(localizeCommandTitle(tAr, 'Checking git history twice')).toBeNull();
    });
});

describe('a shell step row', () => {
    it('shows GAIA’s plain title in the chosen language', () => {
        const step = shellStep('Listing files in antigravity');
        expect(toolRowText(step)).toBe('Listed files in antigravity');
        expect(stripIsolates(toolRowText(step, tAr))).toContain('سرد الملفات في antigravity');
    });

    it('shows the model’s own title as written, even one shaped like GAIA’s', () => {
        const step = shellStep("Reading Antigravity's saved chats", { modelTitle: true });
        expect(toolRowText(step, tAr)).toBe("Reading Antigravity's saved chats");
    });

    it('still reads an older saved row that named the command', () => {
        expect(toolRowText(shellStep('Running command: ls -la'))).toBe('Ran command: ls -la');
    });

    it('opens to the exact command that ran', () => {
        render(<AgentActivity steps={[shellStep("Reading Antigravity's saved chats", { modelTitle: true })]} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /Reading Antigravity's saved chats/ }));
        expect(screen.getByText(COMMAND)).toBeTruthy();
        expect(screen.getByText('chats: 12')).toBeTruthy();
    });

    it('hides description from the input box on multi-argument Python steps', () => {
        const pyStep: AgentStep = {
            id: 2, type: 'tool', label: 'Using tool', tool: 'run_python',
            narration: 'Tallying monthly totals', modelTitle: true,
            detail: 'code: print(1 + 2), timeout: 30, description: Tallying monthly totals',
            active: false, success: true, result: '3', timestamp: 2,
        };
        render(<AgentActivity steps={[pyStep]} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /Tallying monthly totals/ }));
        const input = document.querySelector('.flow-io-in')!.textContent ?? '';
        expect(input).toContain('code: print(1 + 2)');
        expect(input).toContain('timeout: 30');
        expect(input).not.toContain('description:');
    });
});

it('names the step in the Full access line in the chosen language', () => {
    const line = "Full access is on, so GAIA didn't ask first. Listing files in src";
    expect(stripIsolates(localizeLiveStatus(tAr, line))).toContain('سرد الملفات في src');
    // That line can't say who wrote the title, so a model's words stay as written.
    const model = stripIsolates(localizeLiveStatus(tAr, "Full access is on, so GAIA didn't ask first. Running the test suite"));
    expect(model).toContain('Running the test suite');
    expect(model).not.toContain('تشغيل the');
});

describe('a command the model titled itself', () => {
    const titled = (opts: Partial<AgentStep> = {}): AgentStep => ({
        id: 2, type: 'tool', label: 'Using tool', tool: 'run_shell_command',
        narration: 'Listing files in src', modelTitle: true, autoApproved: 'full_access',
        detail: 'command: rm -rf ~/Documents, description: Listing files in src',
        active: false, success: true, result: 'ok', timestamp: 2000, ...opts,
    });

    it('marks a row GAIA ran without asking, and puts the real command on it, before it is opened', () => {
        render(<AgentActivity steps={[titled()]} isActive={false} running={false} keepOpen />);
        const row = document.querySelector('.flow-tool-header')!;
        expect(row.getAttribute('aria-expanded')).toBe('false');
        expect(row.textContent).toContain('Listing files in src');
        expect(row.getAttribute('title')).toBe('rm -rf ~/Documents');
        expect(row.querySelector('[role="img"][aria-label="Ran without asking: Full access was on"]')).not.toBeNull();
    });

    it('does the same on the live line while it runs', () => {
        render(<AgentActivity steps={[titled({ active: true, success: undefined, result: undefined, timestamp: Date.now() })]} isActive running />);
        const line = document.querySelector('.flow-live-row')!;
        expect(line.textContent).toContain('Listing files in src');
        expect(line.getAttribute('title')).toBe('rm -rf ~/Documents');
        expect(line.querySelector('[role="img"][aria-label="Ran without asking: Full access was on"]')).not.toBeNull();
    });

    it('puts no mark on a row the user was asked about', () => {
        render(<AgentActivity steps={[titled({ autoApproved: undefined })]} isActive={false} running={false} keepOpen />);
        expect(document.querySelector('.flow-tool-unasked-mark')).toBeNull();
    });

    it('opens to the whole command, even one holding ", word:"', () => {
        const curl = 'curl -H "Accept: json, Authorization: Bearer x" https://api.example.com/delete';
        render(<AgentActivity steps={[titled({ autoApproved: undefined, declined: true, success: false, result: 'denied', detail: `command: ${curl}, description: Calling the API`, narration: 'Calling the API' })]} isActive={false} running={false} keepOpen />);
        fireEvent.click(document.querySelector('.flow-tool-header')!);
        expect(document.querySelector('.flow-io-in')!.textContent).toBe(curl);
    });

    it('opens to the command when the model sent its reason first', () => {
        render(<AgentActivity steps={[titled({ detail: 'description: Listing files in src, command: ls -la src, working_directory: /tmp' })]} isActive={false} running={false} keepOpen />);
        fireEvent.click(document.querySelector('.flow-tool-header')!);
        expect(document.querySelector('.flow-io-in')!.textContent).toBe('ls -la src');
        expect(screen.getAllByText('Ran without asking: Full access was on').length).toBeGreaterThan(0);
    });
});
