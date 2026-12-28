// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { AgentActivity, consolidateSteps, failureText, toolRowText } from '../AgentActivity';
import { translator } from '../../i18n/useT';
import type { AgentStep } from '../../types';
import { toolResultUpdates } from '../../utils/toolEvents.core';
import { toolRowText as phoneRowText } from '../../utils/agentActivity.core';

vi.mock('../../services/api');

function step(tool: string, active = false, success = true): AgentStep {
    return { id: 1, type: 'tool', label: `Using ${tool}`, tool, active, success, timestamp: 1 };
}

it.each([
    ['search_web', 'Searched web'],
    ['request_user_input', 'Asked you'],
    ['find_files', 'Found files'],
    ['search_past_conversations', 'Searched past chats'],
    ['index_documents', 'Added documents'],
])('names the GAIA agent\'s %s step instead of "Used tool"', (tool, label) => {
    render(<AgentActivity steps={[step(tool)]} isActive={false} />);

    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.queryByText('Used tool')).toBeNull();
});

it.each([
    ['remember', 'Saved to memory'],
    ['update_memory', 'Updated memory'],
    ['forget', 'Deleted from memory'],
])('shows a successful %s memory write step in the activity list', (tool, label) => {
    render(<AgentActivity steps={[step(tool)]} isActive={false} />);

    expect(screen.getByText(label)).toBeInTheDocument();
});

it("words a skill's tool from the same table, in the UI's language", () => {
    const call = { ...step('send-email/create_draft'), narration: 'Running send email/create draft' };
    expect(toolRowText(call)).toBe('Saved a draft in your mailbox');
    expect(toolRowText({ ...call, active: true, success: undefined })).toBe('Saving a draft in your mailbox');
    expect(toolRowText(call, translator('de'))).toBe('Entwurf in deinem Postfach gespeichert');
});

it('keeps a successful recall step out of the activity list', () => {
    const steps = [step('recall'), { ...step('find_files'), id: 2 }];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByText('Found files')).toBeInTheDocument();
    expect(screen.queryByText(/memory/i)).toBeNull();
});

it('shows nothing when recall was the only activity', () => {
    const { container } = render(
        <AgentActivity steps={[step('recall')]} isActive={false} />,
    );

    expect(container).toBeEmptyDOMElement();
});

it('still shows a background recall step that failed', () => {
    render(<AgentActivity steps={[step('recall', false, false)]} isActive={false} />);

    expect(screen.getByText(/memory/i)).toBeInTheDocument();
});

it.each([
    ['write_file', 'Writing file failed', 'Wrote file'],
    ['read_file', 'Reading file failed', 'Read file'],
    ['some_unknown_tool', 'Using some unknown tool failed', 'Used some unknown tool'],
])('does not give a failed or denied %s step the done label', (tool, label, doneLabel) => {
    render(<AgentActivity steps={[step(tool, false, false)]} isActive={false} />);

    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.queryByText(doneLabel)).toBeNull();
});

it('does not say a step stopped before its result "Wrote file"', () => {
    const stopped: AgentStep = { id: 1, type: 'tool', label: 'Using write_file', tool: 'write_file', active: false, timestamp: 1 };
    render(<AgentActivity steps={[stopped]} isActive={false} />);

    expect(screen.getByText("Writing file didn't finish")).toBeInTheDocument();
    expect(screen.queryByText('Wrote file')).toBeNull();
});

it('keeps the done label for a finished step saved without a success flag', () => {
    const legacy: AgentStep = { id: 1, type: 'tool', label: 'Using write_file', tool: 'write_file', active: false, result: 'success', timestamp: 1 };
    render(<AgentActivity steps={[legacy]} isActive={false} />);

    expect(screen.getByText('Wrote file')).toBeInTheDocument();
});

it('names a running GAIA agent step in the present tense', () => {
    render(<AgentActivity steps={[step('request_user_input', true)]} isActive={true} />);

    expect(screen.getByText('Asking you')).toBeInTheDocument();
});

it('leaves hidden recall steps out of a folded summary', () => {
    const steps = [step('recall'), { ...step('find_files'), id: 2 }, { ...step('read_file'), id: 3 }];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByRole('button', { name: /^Looked for files, read 1 file$/ })).toBeInTheDocument();
});

it('includes memory writes in a folded summary', () => {
    const steps = [step('remember'), { ...step('find_files'), id: 2 }];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByRole('button', { name: /^Saved 1 thing to memory, looked for files$/ })).toBeInTheDocument();
});

it('names a tool it has no label for, rather than "Used tool"', () => {
    render(<AgentActivity steps={[step('frobnicate_widget')]} isActive={false} />);

    expect(screen.getByText('Used frobnicate widget')).toBeInTheDocument();
    expect(screen.queryByText('Used tool')).toBeNull();
});

it.each([
    ['run_python', true, 'Running Python'],
    ['request_user_input', true, 'Asking you'],
    ['answer_question_about_image', false, 'Looking at image failed'],
    ['generate_image', false, 'Made image'],
    ['browser_wait_for_login', true, 'Waiting for sign-in in browser'],
    ['browser_wait_for_login', false, 'Paused for sign-in'],
    ['browser_tabs', true, 'Checking browser tabs'],
    ['browser_tabs', false, 'Checked browser tabs'],
])('gives the flagship\'s %s step a plain label', (tool, active, label) => {
    const failed = label.endsWith('failed');
    render(<AgentActivity steps={[step(tool, active, !failed)]} isActive={active} />);

    expect(screen.getByText(label)).toBeInTheDocument();
});

it('says the user declined a call, not that it failed, even with a narration', () => {
    const declined: AgentStep = {
        ...step('run_python', false, false), declined: true, narration: 'Running Python',
        result: "Error: Tool 'run_python' was denied by the user.",
    };
    const { container } = render(<AgentActivity steps={[declined]} isActive={false} />);

    expect(screen.getByText('You declined: Running Python')).toBeInTheDocument();
    expect(screen.queryByText(/failed|denied by the user/)).toBeNull();
    expect(container.querySelector('.flow-tool')).not.toHaveClass('error');
});

it('says GAIA did not run a call its own rule stopped, not that the user declined', () => {
    const refused: AgentStep = {
        ...step('run_shell_command', false, false), refused: true, narration: 'Running git clone',
        result: 'Not run: this reaches github.com, and `git clone` was refused earlier in this request.',
    };
    const { container } = render(<AgentActivity steps={[refused]} isActive={false} />);

    // It keeps the plain title of what would have run.
    expect(screen.getByText('Blocked by GAIA: Running git clone')).toBeInTheDocument();
    expect(screen.queryByText(/failed|declined/i)).toBeNull();
    expect(container.querySelector('.flow-tool')).not.toHaveClass('error');
});

it('names a call GAIA did not run in a folded summary, not as a decline', () => {
    const steps: AgentStep[] = [
        { ...step('read_file'), id: 1, detail: 'a' },
        { ...step('run_shell_command', false, false), id: 2, refused: true },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByRole('button', { name: /^Read 1 file, a step was blocked by GAIA$/ })).toBeInTheDocument();
});

it('says how many of a folded run of calls failed, not only how many ran', () => {
    const steps: AgentStep[] = [
        { ...step('run_shell_command'), id: 1, detail: 'a' },
        { ...step('run_shell_command', false, false), id: 2, detail: 'b' },
        { ...step('run_shell_command'), id: 3, detail: 'c' },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByRole('button', { name: /^Ran 3 commands, 1 didn't work$/ })).toBeInTheDocument();
});

it('says a call nobody answered timed out and never ran', () => {
    const timedOut: AgentStep = {
        ...step('run_shell_command', false, false), timedOut: true, narration: 'Running ls',
        result: "Nobody answered the confirmation for 'run_shell_command' within 600 s, so it did not run.",
    };
    const { container } = render(<AgentActivity steps={[timedOut]} isActive={false} />);

    expect(screen.getByText('Timed out, nothing ran: Running ls')).toBeInTheDocument();
    expect(screen.queryByText(/failed|declined|Nobody answered/)).toBeNull();
    expect(container.querySelector('.flow-tool')).not.toHaveClass('error');
});

it('says GAIA skipped a call it turned down unasked, not that the user declined', () => {
    const skipped: AgentStep = {
        ...step('run_shell_command', false, false), autoDeclined: true, narration: 'Running echo',
        result: 'Not run: this request hands over text to translate, reword or proofread.',
    };
    const { container } = render(<AgentActivity steps={[skipped]} isActive={false} />);

    expect(screen.getByText('Not run, not needed for this request: Running echo')).toBeInTheDocument();
    expect(screen.queryByText(/You declined|failed/)).toBeNull();
    expect(container.querySelector('.flow-tool')).not.toHaveClass('error');
});

it("names a call GAIA turned down in a folded summary, not as the user's decline", () => {
    const steps: AgentStep[] = [
        { ...step('read_file'), id: 1, detail: 'a' },
        { ...step('run_shell_command', false, false), id: 2, autoDeclined: true },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByRole('button', { name: /^Read 1 file, skipped a step that wasn't needed$/ })).toBeInTheDocument();
    expect(screen.queryByText(/declined/)).toBeNull();
});

it('names a timed-out call in a folded summary, not as a decline', () => {
    const steps: AgentStep[] = [
        { ...step('read_file'), id: 1, detail: 'a' },
        { ...step('run_shell_command', false, false), id: 2, timedOut: true },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByRole('button', { name: /^Read 1 file, a step timed out$/ })).toBeInTheDocument();
});

it('names a declined call in a folded summary', () => {
    const steps: AgentStep[] = [
        { ...step('read_file'), id: 1, detail: 'a' },
        { ...step('run_python', false, false), id: 2, declined: true },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    const summary = screen.getByRole('button', { name: /^Read 1 file, you declined a step$/ });
    // A step that never ran wears the not-run mark, never the done check.
    expect(summary.querySelector('.lucide-circle-check')).toBeNull();
    expect(summary.querySelector('.lucide-ban')).not.toBeNull();
});

it('summarizes automation tools in past tense and gives completed rows past-tense labels with Clock/Bell icons', () => {
    const steps: AgentStep[] = [
        { ...step('list_automations'), id: 1, narration: 'Listing automations' },
        { ...step('create_automation'), id: 2, narration: 'Creating automation' },
        { ...step('edit_automation'), id: 3, narration: 'Editing automation' },
        { ...step('pause_automation'), id: 4, narration: 'Pausing automation' },
        { ...step('resume_automation'), id: 5, narration: 'Resuming automation' },
        { ...step('remove_automation'), id: 6, narration: 'Removing automation' },
    ];
    const { container } = render(<AgentActivity steps={steps} isActive={false} />);

    const summary = screen.getByRole('button', { name: /^Listed automations, created automation, edited automation and 3 more$/ });
    fireEvent.click(summary);
    for (const expected of [
        'Listed automations',
        'Created automation',
        'Edited automation',
        'Paused automation',
        'Resumed automation',
        'Removed automation',
    ]) {
        expect(screen.getByText(expected)).toBeInTheDocument();
    }
    const icons = [...container.querySelectorAll('.flow-tool-left .step-glyph > svg')].map((svg) => svg.getAttribute('class') ?? '');
    expect(icons.filter((c) => c.includes('lucide-clock'))).toHaveLength(5);
    expect(icons.filter((c) => c.includes('lucide-bell'))).toHaveLength(1);
    expect(container.querySelector('.flow-tool .lucide-wrench')).toBeNull();
});

it('keeps an in-progress automation row in present tense until it finishes', () => {
    render(<AgentActivity steps={[{ ...step('edit_automation', true), narration: 'Editing automation' }]} isActive={true} />);

    expect(screen.getByText('Editing automation')).toBeInTheDocument();
});

it('marks a failed search_web row short, and says why inside the step', () => {
    const reason = "The internet is off for this chat, so GAIA didn't search the web. Turn the internet on to search the web.";
    const failedSearch: AgentStep = {
        ...step('search_web', false, false),
        narration: 'Searching web: boiling point of water',
        result: reason,
    };
    render(<AgentActivity steps={[failedSearch]} isActive={false} />);

    const rowBtn = screen.getByRole('button');
    expect(rowBtn).toHaveTextContent('Searching web: boiling point of water');
    expect(rowBtn.querySelector('.flow-tool-failure')).toHaveTextContent(/^failed$/);
    expect(rowBtn).not.toHaveTextContent("didn't search the web");

    fireEvent.click(rowBtn);
    expect(screen.getByText('Searching web failed')).toHaveClass('flow-io-reason');
    expect(screen.getByText(reason)).toBeInTheDocument();
});

it('keeps Arabic bracketed glosses unnested on failed search_web rows', () => {
    const tAr = translator('ar');
    const text = failureText({ ...step('search_web', false, false), result: 'offline' }, tAr);
    expect(text).toContain('Searching web failed');
    expect(text).not.toMatch(/\([^)]*\(/);
});

it('reads a finished command in past tense and keeps what it ran', () => {
    const ran: AgentStep = { ...step('run_shell_command'), narration: 'Running command: echo hello-from-shell', result: 'hello-from-shell' };

    expect(toolRowText(ran)).toBe('Ran command: echo hello-from-shell');
    expect(toolRowText({ ...ran, active: true, success: undefined, result: undefined })).toBe('Running command: echo hello-from-shell');

    const arabic = toolRowText(ran, translator('ar'));
    expect(arabic).toContain('نفّذ أمرًا');
    expect(arabic).toContain('echo hello-from-shell');
    expect(arabic).not.toContain('Running');
});

it.each([
    ['browser_click', 'Clicking in the browser', 'Clicked "Menu"', 'Auf "Menu" geklickt'],
    ['browser_type', 'Typing in the browser', 'Typed into "Menu"', 'In "Menu" getippt'],
    ['browser_upload', 'Uploading files in the browser', 'Uploaded files with "Menu"', 'Dateien über "Menu" hochgeladen'],
])('names what a finished %s used', (tool, narration, english, german) => {
    const done: AgentStep = { ...step(tool), narration, ...toolResultUpdates({ type: 'tool_result', target: '"Menu"' }) };
    const plain = (text: string) => text.replace(/[\u2066-\u2069]/g, '');

    expect(plain(toolRowText(done))).toBe(english);
    expect(plain(toolRowText(done, translator('de')))).toBe(german);
    expect(toolRowText({ ...done, success: false })).not.toContain('Menu');
    expect(toolRowText({ ...done, params: undefined })).not.toContain('Menu');
});

it('keeps clicks on different things apart, and groups repeats of one', () => {
    const click = (id: number, target: string): AgentStep => ({ ...step('browser_click'), id, detail: 'ref: e3', success: true, params: { target } });

    const rows = consolidateSteps([click(1, '"Menu"'), click(2, '"Visit"'), click(3, '"Visit"')], false);

    expect(rows.map((r) => [r.params?.target, r.count ?? 1])).toEqual([['"Menu"', 1], ['"Visit"', 2]]);
});

it('keeps page text out of an unnamed field step on desktop and phone', () => {
    const field = (id: number, target?: string): AgentStep => ({
        ...step('browser_type'), id, detail: 'ref: e3',
        ...toolResultUpdates({ type: 'tool_result', target, data: { snapshot: 'Comment private draft' } }),
    });
    const rows = consolidateSteps([field(1, '"Email address"'), field(2)], false);

    expect(rows).toHaveLength(2);
    for (const title of [toolRowText, phoneRowText]) {
        expect(title(rows[0])).toContain('Email address');
        expect(title(rows[1])).not.toContain('Email address');
    }
    expect(JSON.stringify(rows)).not.toContain('private draft');
});
