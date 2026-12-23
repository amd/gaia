// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** One button that says what it does, and a plus menu for everything that can go with a message. */

import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState, type ComponentProps } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Composer } from '../Composer';
import { useAttachments } from '../../hooks/useAttachments';
import * as api from '../../services/api';
import { addMenuRow, openAddMenu, pickFromAddMenu } from '../../test/addMenu';

vi.mock('../../services/api');

type Props = Partial<ComponentProps<typeof Composer>> & { initial?: string };

function Box({ initial = '', ...props }: Props) {
    const [value, setValue] = useState(initial);
    const attachments = useAttachments();
    return <Composer value={value} onChange={setValue} onSubmit={vi.fn()} queueWhileStreaming attachments={attachments} {...props} />;
}

const main = () => document.querySelector('.composer-send') as HTMLButtonElement;

beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listSkills).mockResolvedValue({ skills: [], invalid: {} } as never);
});

describe('the one main button', () => {
    it('says Send, then Stop, then Queue, and is the same button throughout', () => {
        const { rerender } = render(<Box initial="hello" />);
        const button = main();
        expect(button).toHaveTextContent('Send');
        rerender(<Box initial="hello" streaming />);
        expect(main()).toBe(button);
        expect(button).toHaveTextContent('Queue');
        expect(button).toHaveAccessibleName('Queue message');
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: '' } });
        expect(main()).toBe(button);
        expect(button).toHaveTextContent('Stop');
        rerender(<Box streaming stopping />);
        expect(button).toHaveTextContent('Stopping…');
        expect(button).toBeDisabled();
    });

    it('says Answer while GAIA waits for one', () => {
        render(<Box initial="blue" streaming answering />);
        expect(main()).toHaveTextContent('Answer');
        expect(main()).toHaveAccessibleName('Send answer');
    });

    it('keeps Stop in reach while a message is being typed', () => {
        const onStop = vi.fn();
        const onSubmit = vi.fn();
        render(<Box initial="next" streaming onStop={onStop} onSubmit={onSubmit} />);
        fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
        expect(onStop).toHaveBeenCalledOnce();
        expect(onSubmit).not.toHaveBeenCalled();
    });

    it('does not stop the reply on the second click of a double-click on Send', () => {
        const onStop = vi.fn();
        render(<Box streaming onStop={onStop} />);
        fireEvent.click(main(), { detail: 2 });
        expect(onStop).not.toHaveBeenCalled();
        fireEvent.click(main(), { detail: 1 });
        expect(onStop).toHaveBeenCalledOnce();
    });

    it('says a message is on its way, and sends it only once, while a check runs', () => {
        const onSubmit = vi.fn();
        render(<Box initial="hello" preparing onSubmit={onSubmit} />);
        expect(main()).toHaveTextContent('Sending…');
        fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Enter' });
        expect(onSubmit).not.toHaveBeenCalled();
    });
});

describe('the plus menu', () => {
    const row = (key: string, over = {}) => ({ key, Icon: () => null, label: key, onPick: vi.fn(), ...over }) as never;

    it('lists files, what the screen adds, skills, then the switches', async () => {
        render(<Box addItems={[row('Folder')]} addSwitches={[row('Research', { pressed: true })]} />);
        const menu = await openAddMenu();
        expect([...menu.querySelectorAll('button')].map((b) => b.getAttribute('aria-label')))
            .toEqual(['Attach files', 'Folder', 'Use a skill', 'Research']);
        expect(await addMenuRow('Research')).toHaveAttribute('aria-pressed', 'true');
    });

    it('opens the file chooser', async () => {
        render(<Box />);
        const click = vi.spyOn(document.querySelector('input[type="file"]') as HTMLInputElement, 'click').mockImplementation(() => {});
        await pickFromAddMenu('Attach files');
        expect(click).toHaveBeenCalledOnce();
    });

    it('starts a skill where the caret is, and gives the box the focus', async () => {
        render(<Box initial="hello there" />);
        const box = screen.getByLabelText('Message') as HTMLTextAreaElement;
        box.setSelectionRange(5, 5);
        await pickFromAddMenu('Use a skill');
        expect(box).toHaveValue('hello / there');
        expect(box).toHaveFocus();
        expect(box.selectionStart).toBe(7);
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('works from the keyboard: arrows move, Enter picks, Escape goes back to the plus', async () => {
        const folder = vi.fn();
        render(<Box addItems={[row('Folder', { onPick: folder })]} />);
        const plus = screen.getByRole('button', { name: 'Add files, a folder or a skill' });
        plus.focus();
        await userEvent.keyboard('{Enter}');
        expect(await addMenuRow('Attach files')).toHaveFocus();
        await userEvent.keyboard('{ArrowUp}');
        expect(await addMenuRow('Use a skill')).toHaveFocus();
        await userEvent.keyboard('{Escape}');
        expect(plus).toHaveFocus();
        await userEvent.keyboard('{Enter}{ArrowDown}{Enter}');
        expect(folder).toHaveBeenCalledOnce();
        expect(screen.getByLabelText('Message')).toHaveFocus();
    });
});
