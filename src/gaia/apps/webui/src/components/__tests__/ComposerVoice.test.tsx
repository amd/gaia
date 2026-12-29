// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef, useState } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { ComposerVoice } from '../ComposerVoice';

vi.mock('../DictationButton', () => ({
    DictationButton: ({ onText, onCommand }: {
        onText: (text: string) => void;
        onCommand?: (text: string) => void;
    }) => <button onClick={() => (onCommand ?? onText)('Read the formula')}>Speak</button>,
}));

function Composer({ send, stale, draft = '' }: {
    send: (text: string) => Promise<boolean>;
    stale: () => boolean;
    draft?: string;
}) {
    const [text, setInput] = useState(draft);
    const inputRef = useRef<HTMLTextAreaElement>(null);
    return <>
        <textarea ref={inputRef} value={text} onChange={e => setInput(e.target.value)} />
        <ComposerVoice inputRef={inputRef} setInput={setInput} canSend={!draft} send={send} isStale={stale} />
    </>;
}

it('appends to an existing draft without running a desktop command', () => {
    const send = vi.fn();
    render(<Composer send={send} stale={() => false} draft="Please" />);
    fireEvent.click(screen.getByText('Speak'));
    expect(send).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox')).toHaveValue('Please Read the formula');
    expect(screen.getByRole('textbox')).toHaveFocus();
});

it('keeps speech from a rejected send alongside what the user typed', async () => {
    let finish!: (ok: boolean) => void;
    const send = vi.fn(() => new Promise<boolean>(resolve => { finish = resolve; }));
    render(<Composer send={send} stale={() => false} />);
    fireEvent.click(screen.getByText('Speak'));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Please' } });
    await act(async () => finish(false));
    expect(send).toHaveBeenCalledExactlyOnceWith('Read the formula');
    expect(screen.getByRole('textbox')).toHaveValue('Please Read the formula');
});

it('ignores late recognition and rejected speech after a session switch', async () => {
    let finish!: (ok: boolean) => void;
    let switched = false;
    const send = vi.fn(() => new Promise<boolean>(resolve => { finish = resolve; }));
    render(<Composer send={send} stale={() => switched} />);
    fireEvent.click(screen.getByText('Speak'));
    switched = true;
    await act(async () => finish(false));
    fireEvent.click(screen.getByText('Speak'));
    expect(send).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('textbox')).toHaveValue('');
    expect(screen.getByRole('textbox')).not.toHaveFocus();
});
