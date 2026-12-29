// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Composer, MAX_MESSAGE_CHARS } from '../Composer';
import { useAttachments } from '../../hooks/useAttachments';
import * as api from '../../services/api';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

function Harness({ suggestion = undefined as { key: string; text: string } | undefined, initial = '', streaming = false, disabledReason = null as string | null, onSubmit = vi.fn(), onStop = vi.fn() }) {
    const [value, setValue] = useState(initial);
    const attachments = useAttachments();
    return (
        <Composer
            value={value}
            suggestion={suggestion}
            onChange={setValue}
            onSubmit={onSubmit}
            onStop={onStop}
            streaming={streaming}
            disabledReason={disabledReason}
            attachments={attachments}
        />
    );
}

beforeEach(() => {
    vi.clearAllMocks();
    // jsdom has no object URLs; image attachments ask for one.
    URL.createObjectURL = vi.fn(() => 'blob:preview');
    URL.revokeObjectURL = vi.fn();
});

describe('Composer follow-up', () => {
    const suggestion = { key: 'work:42', text: 'Which tests cover this change?' };

    it('leaves Enter, Tab and IME input alone and inserts an editable draft on the forward arrow', () => {
        const onSubmit = vi.fn();
        render(<Harness suggestion={suggestion} onSubmit={onSubmit} />);
        const box = screen.getByRole('textbox', { name: 'Message' });
        expect(box).toHaveAttribute('placeholder', suggestion.text);
        fireEvent.keyDown(box, { key: 'Enter' });
        fireEvent.keyDown(box, { key: 'Tab' });
        fireEvent.keyDown(box, { key: 'ArrowRight', isComposing: true });
        fireEvent.keyDown(box, { key: 'ArrowRight', shiftKey: true });
        expect(box).toHaveValue('');
        fireEvent.keyDown(box, { key: 'ArrowRight' });
        expect(box).toHaveValue(suggestion.text);
        expect(box).toHaveFocus();
        expect(onSubmit).not.toHaveBeenCalled();
        fireEvent.change(box, { target: { value: 'Just the UI tests' } });
        expect(box).toHaveValue('Just the UI tests');
        fireEvent.keyDown(box, { key: 'Enter' });
        expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    it('lets me ignore a suggestion, then click to take one from a later reply', () => {
        const { rerender } = render(<Harness suggestion={suggestion} />);
        const box = screen.getByRole('textbox', { name: 'Message' });
        fireEvent.click(screen.getByLabelText('Dismiss this suggestion'));
        expect(box).toHaveFocus();
        expect(box).not.toHaveAttribute('placeholder', suggestion.text);
        rerender(<Harness suggestion={{ ...suggestion, key: 'work:43' }} />);
        fireEvent.click(screen.getByLabelText('Use suggestion'));
        expect(box).toHaveValue(suggestion.text);
        expect(screen.queryByLabelText('Use suggestion')).toBeNull();
    });

    it('stays out of drafts, uploads and active replies', () => {
        const { rerender } = render(<Harness suggestion={suggestion} initial="My answer" />);
        expect(screen.queryByLabelText('Use suggestion')).toBeNull();
        const box = screen.getByRole('textbox', { name: 'Message' });
        fireEvent.change(box, { target: { value: '' } });
        expect(screen.getByLabelText('Use suggestion')).toBeVisible();
        rerender(<Harness streaming suggestion={suggestion} />);
        expect(screen.queryByLabelText('Use suggestion')).toBeNull();
        rerender(<Harness suggestion={suggestion} />);
        mockedApi.uploadFile.mockReturnValue(new Promise(() => {}));
        fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [new File(['memo'], 'memo.txt')] } });
        expect(screen.queryByLabelText('Use suggestion')).toBeNull();
    });
});

describe('Composer file shelf', () => {
    it.each([['Attach anyway', 2], ['Skip', 1]] as const)('asks about a possible repeat from a later pick (%s)', async (choice, count) => {
        mockedApi.uploadFile.mockResolvedValue({ url: '/api/files/uploads/plan.txt' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const onSubmit = vi.fn();
        render(<Harness initial="Compare these" onSubmit={onSubmit} />);
        const fileInput = document.querySelector('input[type="file"]')!;
        for (const text of ['East', 'West']) {
            const files = [new File([text], 'plan.txt', { lastModified: 500 })];
            fireEvent.change(fileInput, { target: { files } });
        }
        expect(screen.getByText('Possible repeats (1)')).toBeVisible();
        expect(mockedApi.uploadFile).toHaveBeenCalledTimes(1);
        const box = screen.getByRole('textbox', { name: 'Message' });
        fireEvent.keyDown(box, { key: 'Enter' });
        expect(onSubmit).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: choice }));
        expect(box).toHaveFocus();
        await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
        expect(mockedApi.uploadFile).toHaveBeenCalledTimes(count);
        expect(screen.getAllByRole('listitem')).toHaveLength(count);
        expect(screen.queryByText('Possible repeats (1)')).toBeNull();
    });

    it('surfaces late failures in a collapsed batch and removes only those files on request', async () => {
        mockedApi.uploadFile.mockImplementation(async (file) => {
            if (file.name.endsWith('.bad')) throw new Error('Unreadable file');
            return { filename: file.name, original_name: file.name, url: '/api/files/uploads/' + file.name,
                size: 1, content_type: 'text/plain', is_image: false };
        });
        const onSubmit = vi.fn();
        render(<Harness initial="Compare all receipts" onSubmit={onSubmit} />);
        const files = Array.from({ length: 24 }, (_, i) => new File(['x'], `receipt-${i}.${i < 22 ? 'txt' : 'bad'}`));
        fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files } });
        const remove = await screen.findByRole('button', { name: 'Remove failed uploads (2)' });
        expect(screen.getByRole('button', { name: /24 files/ })).toHaveAttribute('aria-expanded', 'false');
        expect(screen.getAllByRole('listitem')).toHaveLength(2);
        expect(screen.getByText('receipt-23.bad')).toBeVisible();
        const input = screen.getByRole('textbox', { name: 'Message' });
        fireEvent.keyDown(input, { key: 'Enter' });
        expect(onSubmit).not.toHaveBeenCalled();
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
        fireEvent.click(remove);
        expect(input).toHaveFocus();
        expect(input).toHaveValue('Compare all receipts');
        expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
        expect(screen.queryByText('receipt-23.bad')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: /22 files/ }));
        expect(screen.getAllByRole('listitem')).toHaveLength(22);
        expect(onSubmit).not.toHaveBeenCalled();
    });

    it('summarizes identical failures once and lets the user review or clear just those files', async () => {
        mockedApi.uploadFile.mockImplementation(async (file) => {
            if (file.name !== 'keep.pdf') throw new Error('Try a smaller file.');
            return { url: '/api/files/uploads/keep.pdf' } as Awaited<ReturnType<typeof api.uploadFile>>;
        });
        render(<Harness initial="Keep this draft" />);
        const files = ['keep.pdf', 'one.pdf', 'two.pdf', 'three.pdf'].map((name) => new File(['x'], name));
        fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files } });
        const remove = await screen.findByRole('button', { name: 'Remove failed uploads (3)' });
        const batch = screen.getByRole('button', { name: /4 files.*1 ready/ });
        expect(batch).toHaveAttribute('aria-expanded', 'false');
        expect(screen.getByRole('alert')).toHaveTextContent('Try a smaller file.');
        expect(screen.queryAllByRole('listitem')).toHaveLength(0);
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
        fireEvent.click(batch);
        expect(screen.getAllByRole('listitem')).toHaveLength(4);
        expect(screen.getByRole('alert')).toHaveTextContent('Try a smaller file.');
        expect(screen.getAllByText('Try a smaller file.', { selector: '.composer-attachment-state' })).toHaveLength(3);
        expect(screen.getAllByRole('listitem')[0]).toHaveTextContent('one.pdf');
        fireEvent.click(remove);
        const draft = screen.getByRole('textbox', { name: 'Message' });
        expect(draft).toHaveFocus();
        expect(draft).toHaveValue('Keep this draft');
        expect(screen.getByText('keep.pdf')).toBeVisible();
        expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    });

    it('keeps the individual reasons when failures differ and returns focus after removing one', async () => {
        mockedApi.uploadFile.mockImplementation(async (file) => {
            throw new Error(file.name === 'bad.bin' ? 'Unsupported type' : 'File too big');
        });
        render(<Harness initial="My question" />);
        const files = ['bad.bin', 'two.pdf', 'three.pdf'].map((name) => new File(['x'], name));
        fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files } });
        const batch = await screen.findByRole('button', { name: /3 files.*0 ready/ });
        expect(screen.getByRole('alert')).toHaveTextContent('Open the file list');
        fireEvent.click(batch);
        expect(screen.getByText('Unsupported type')).toBeVisible();
        expect(screen.getAllByText('File too big')).toHaveLength(2);
        const remove = screen.getByRole('button', { name: 'Remove bad.bin' });
        remove.focus();
        fireEvent.click(remove);
        expect(screen.getByRole('textbox', { name: 'Message' })).toHaveFocus();
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
        expect(screen.queryByText('Unsupported type')).toBeNull();
    });

    it('announces one failure after a retry with the shelf expanded', async () => {
        mockedApi.uploadFile.mockRejectedValue(new TypeError('Failed to fetch'));
        render(<Harness initial="Keep this draft" />);
        const files = Array.from({ length: 6 }, (_, i) => new File(['x'], `part-${i}.txt`));
        fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files } });
        const retry = await screen.findByRole('button', { name: 'Retry uploads (6)' });
        const batch = screen.getByRole('button', { name: /6 files.*0 ready/ });
        fireEvent.click(batch);
        fireEvent.click(retry);
        await screen.findByRole('button', { name: 'Retry uploads (6)' });
        expect(batch).toHaveAttribute('aria-expanded', 'true');
        expect(screen.getAllByRole('listitem')).toHaveLength(6);
        expect(screen.getByRole('alert')).toHaveTextContent('GAIA couldn’t confirm the upload.');
        expect(screen.getByRole('textbox', { name: 'Message' })).toHaveFocus();
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
        expect(mockedApi.uploadFile).toHaveBeenCalledTimes(12);
    });

    it('offers a short choice for one interrupted transfer without losing the draft on a double click', async () => {
        mockedApi.uploadFile.mockRejectedValueOnce(new TypeError('Network failure'))
            .mockResolvedValueOnce({ url: '/api/files/uploads/map.pdf' } as Awaited<ReturnType<typeof api.uploadFile>>);
        render(<Harness initial="Find the trailhead" />);
        const files = [new File(['x'], 'map.pdf')];
        fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files } });
        const retry = await screen.findByRole('button', { name: 'Try again' });
        fireEvent.click(screen.getByRole('button', { name: 'Remove' }), { detail: 2 });
        expect(screen.getByText('map.pdf')).toBeVisible();
        fireEvent.click(retry);
        await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
        expect(screen.getByRole('textbox', { name: 'Message' })).toHaveValue('Find the trailhead');
        expect(mockedApi.uploadFile).toHaveBeenCalledTimes(2);
    });

    it('does not accept a file drop when the composer is unavailable', () => {
        const { container } = render(<Harness disabledReason="Starting" />);
        fireEvent.drop(container.querySelector('.composer')!, { dataTransfer: { files: [new File(['x'], 'a.txt')] } });
        expect(mockedApi.uploadFile).not.toHaveBeenCalled();
    });

    it('keeps a batch compact and lets the user check every file before sending', async () => {
        mockedApi.uploadFile.mockImplementation(async (file) => ({
            filename: file.name, original_name: file.name, url: '/api/files/uploads/' + file.name,
            size: 1, content_type: 'text/plain', is_image: false,
        }));
        render(<Harness />);
        const files = Array.from({ length: 6 }, (_, i) => new File(['x'], `report-${i}.txt`, { type: 'text/plain' }));
        fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files } });
        const batch = await screen.findByRole('button', { name: /6 files/ });
        expect(batch).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(batch);
        expect(screen.getByText('report-5.txt')).toBeVisible();
        fireEvent.click(screen.getByText('report-0.txt', { selector: '.composer-attachment-name' }).closest('li')!.querySelector('button')!);
        expect(screen.getByText('report-5.txt')).toBeVisible();
        fireEvent.click(batch);
        expect(screen.queryByText('report-5.txt')).toBeNull();
    });
});

describe('Composer with an Arabic-named file', () => {
    it('reads the name left to right so the extension stays last', async () => {
        const name = 'ملاحظات الاجتماع.txt';
        mockedApi.uploadFile.mockResolvedValue({ filename: 'n-ab.txt', original_name: name, url: '/api/files/uploads/n-ab.txt', size: 5, content_type: 'text/plain', is_image: false });
        render(<Harness />);
        fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, { target: { files: [new File(['x'], name, { type: 'text/plain' })] } });

        expect(await screen.findByText(name)).toHaveAttribute('dir', 'ltr');
    });

    it('links the Arabic name to its encoded file', async () => {
        const name = 'ملاحظات الاجتماع.txt';
        mockedApi.uploadFile.mockResolvedValue({ filename: name, original_name: name, url: `/api/files/uploads/${encodeURIComponent(name)}`, size: 5, content_type: 'text/plain', is_image: false });
        const { result } = renderHook(() => useAttachments());

        act(() => result.current.addFiles([new File(['x'], name, { type: 'text/plain' })]));
        await waitFor(() => expect(result.current.hasUploaded).toBe(true));

        expect(result.current.compose('go')).toBe(
            `go\n\n[${name}](/api/files/uploads/${encodeURIComponent(name)})`,
        );
    });
});

describe('Composer with a recording', () => {
    const video = new File(['media'], 'class.mp4', { type: 'video/mp4' });
    const uploaded = { filename: 'class-ab.mp4', original_name: 'class.mp4', url: '/api/files/uploads/class-ab.mp4', size: 5, content_type: 'video/mp4', is_image: false };

    function attach(file: File) {
        fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, { target: { files: [file] } });
    }

    it('uploads it with progress and says it is ready', async () => {
        let report: (percent: number) => void = () => undefined;
        let finish: (value: typeof uploaded) => void = () => undefined;
        mockedApi.uploadMedia.mockImplementation((_file, onProgress) => {
            report = onProgress;
            return new Promise((resolve) => { finish = resolve; });
        });
        render(<Harness />);
        attach(video);
        expect(mockedApi.uploadFile).not.toHaveBeenCalled();

        act(() => report(42));
        expect(await screen.findByText('Uploading… 42%')).toBeInTheDocument();

        act(() => finish(uploaded));
        expect(await screen.findByText('Ready to transcribe')).toBeInTheDocument();
    });

    it('asks for a transcript when sent with no words', async () => {
        mockedApi.uploadMedia.mockResolvedValue(uploaded);
        const { result } = renderHook(() => useAttachments());

        act(() => result.current.addFiles([video]));
        await waitFor(() => expect(result.current.hasUploaded).toBe(true));

        const message = result.current.compose('');
        expect(message).toContain('Transcribe this recording');
        expect(message).toContain('(/api/files/uploads/class-ab.mp4)');
        expect(result.current.compose('list the recipes')).toMatch(/^list the recipes\n\n/);
    });

    it('keeps a bracket in a file name from breaking the link to the file', async () => {
        mockedApi.uploadMedia.mockResolvedValue(uploaded);
        const { result } = renderHook(() => useAttachments());

        act(() => result.current.addFiles([new File(['m'], 'Class [abc123].mp4')]));
        await waitFor(() => expect(result.current.hasUploaded).toBe(true));

        expect(result.current.compose('go')).toContain('[Class  abc123 .mp4](/api/files/uploads/class-ab.mp4)');
    });

    it('cancels the upload when the recording is removed', async () => {
        let aborted = false;
        mockedApi.uploadMedia.mockImplementation((_file, _onProgress, signal) => new Promise((_resolve, reject) => {
            signal?.addEventListener('abort', () => { aborted = true; reject(new Error('cancelled')); });
        }));
        const { result } = renderHook(() => useAttachments());

        act(() => result.current.addFiles([video]));
        act(() => result.current.remove(result.current.attachments[0].id));

        await waitFor(() => expect(aborted).toBe(true));
        expect(result.current.attachments).toEqual([]);
    });

    it('treats TypeScript as a document, not a recording', async () => {
        mockedApi.uploadFile.mockResolvedValue({ ...uploaded, url: '/api/files/uploads/a.ts' });
        render(<Harness />);
        attach(new File(['x'], 'app.ts', { type: 'video/mp2t' }));

        await waitFor(() => expect(mockedApi.uploadFile).toHaveBeenCalled());
        expect(mockedApi.uploadMedia).not.toHaveBeenCalled();
    });

    it('keeps a document on the plain upload', async () => {
        mockedApi.uploadFile.mockResolvedValue({ ...uploaded, url: '/api/files/uploads/a.txt' });
        render(<Harness />);
        attach(new File(['x'], 'notes.txt', { type: 'text/plain' }));

        await waitFor(() => expect(mockedApi.uploadFile).toHaveBeenCalled());
        expect(mockedApi.uploadMedia).not.toHaveBeenCalled();
        expect(screen.queryByText('Ready to transcribe')).not.toBeInTheDocument();
    });

    it('shows why an upload was refused', async () => {
        mockedApi.uploadMedia.mockRejectedValue(new Error('Could not save this recording'));
        render(<Harness />);
        attach(video);

        expect(await screen.findByRole('alert')).toHaveTextContent('Could not save this recording');
    });
});

describe('Composer', () => {
    it('follows the page direction while empty, so an Arabic placeholder starts at the right, and the text once typed', () => {
        render(<Harness />);
        const box = screen.getByRole('textbox', { name: 'Message' });
        expect(box).not.toHaveAttribute('dir');
        fireEvent.change(box, { target: { value: 'hello' } });
        expect(box).toHaveAttribute('dir', 'auto');
        fireEvent.change(box, { target: { value: '' } });
        expect(box).not.toHaveAttribute('dir');
    });

    it('sends on Enter', () => {
        const onSubmit = vi.fn();
        render(<Harness initial="hello" onSubmit={onSubmit} />);
        fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Enter' });
        expect(onSubmit).toHaveBeenCalledOnce();
    });

    it('does not send on Shift+Enter', () => {
        const onSubmit = vi.fn();
        render(<Harness initial="hello" onSubmit={onSubmit} />);
        fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Enter', shiftKey: true });
        expect(onSubmit).not.toHaveBeenCalled();
    });

    it('disables Send and ignores Enter while the message is empty', () => {
        const onSubmit = vi.fn();
        render(<Harness initial="   " onSubmit={onSubmit} />);
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
        fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Enter' });
        expect(onSubmit).not.toHaveBeenCalled();
    });

    it('enables Send once text is typed', () => {
        render(<Harness />);
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'hi' } });
        expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    });

    it('shows Stop instead of Send while streaming', () => {
        const onStop = vi.fn();
        render(<Harness initial="next" streaming onStop={onStop} />);
        expect(screen.queryByRole('button', { name: 'Send' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
        expect(onStop).toHaveBeenCalledOnce();
    });

    it('blocks typing and shows the reason when disabled', () => {
        render(<Harness initial="x" disabledReason="GAIA is starting…" />);
        const box = screen.getByLabelText('Message');
        expect(box).toBeDisabled();
        expect(box).toHaveAttribute('placeholder', 'GAIA is starting…');
        expect(screen.getByRole('button', { name: 'Add files, a folder or a skill' })).toBeDisabled();
    });

    it('uploads attached files, lists them, and allows sending a file alone', async () => {
        let finish!: (v: Awaited<ReturnType<typeof api.uploadFile>>) => void;
        mockedApi.uploadFile.mockImplementation(() => new Promise((r) => { finish = r; }));
        const { container } = render(<Harness />);
        const input = container.querySelector('input[type="file"]') as HTMLInputElement;
        const file = new File(['a,b'], 'data.csv', { type: 'text/csv' });

        fireEvent.change(input, { target: { files: [file] } });

        expect(mockedApi.uploadFile).toHaveBeenCalledWith(file, expect.any(AbortSignal));
        const list = screen.getByRole('list', { name: 'Attached files' });
        expect(list).toHaveTextContent('data.csv');
        expect(list).toHaveTextContent('Uploading…');
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();

        finish({ url: '/api/files/uploads/data.csv' } as Awaited<ReturnType<typeof api.uploadFile>>);
        await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
        expect(list).not.toHaveTextContent('Uploading…');
    });

    it('shows an upload failure on the attachment', async () => {
        mockedApi.uploadFile.mockRejectedValue(new Error('File too large'));
        const { container } = render(<Harness />);
        const input = container.querySelector('input[type="file"]') as HTMLInputElement;
        fireEvent.change(input, { target: { files: [new File(['x'], 'big.bin')] } });

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('File too large');
        expect(alert).toHaveAttribute('title', 'File too large');
        expect(screen.getByRole('button', { name: 'Remove big.bin' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    });

    it('removes an attachment', async () => {
        mockedApi.uploadFile.mockResolvedValue({ url: '/u/a.txt' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const { container } = render(<Harness />);
        const input = container.querySelector('input[type="file"]') as HTMLInputElement;
        fireEvent.change(input, { target: { files: [new File(['x'], 'a.txt')] } });

        fireEvent.click(await screen.findByRole('button', { name: 'Remove a.txt' }));
        expect(screen.queryByRole('list', { name: 'Attached files' })).not.toBeInTheDocument();
    });
});

type ClipItem = { kind: 'file'; file: File } | { kind: 'string'; type: string };

/** Pastes into the message box; returns false when the paste was prevented. */
function paste(items: ClipItem[], text = ''): boolean {
    const clipboardData = {
        getData: (type: string) => type === 'text/plain' ? text : '',
        items: items.map((i) => (i.kind === 'file'
            ? { kind: 'file', type: i.file.type, getAsFile: () => i.file }
            : { kind: 'string', type: i.type, getAsFile: () => null })),
    };
    return fireEvent.paste(screen.getByLabelText('Message'), { clipboardData });
}

describe('Composer paste', () => {
    beforeEach(() => {
        mockedApi.uploadFile.mockResolvedValue({ url: '/api/files/uploads/x' } as Awaited<ReturnType<typeof api.uploadFile>>);
    });

    it('attaches and uploads a pasted text file', async () => {
        render(<Harness />);
        const file = new File(['notes'], 'notes.txt', { type: 'text/plain' });

        expect(paste([{ kind: 'file', file }])).toBe(false);

        expect(mockedApi.uploadFile).toHaveBeenCalledWith(file, expect.any(AbortSignal));
        expect(screen.getByRole('list', { name: 'Attached files' })).toHaveTextContent('notes.txt');
        await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    });

    it('attaches a pasted PDF', () => {
        render(<Harness />);
        const file = new File(['%PDF'], 'report.pdf', { type: 'application/pdf' });
        paste([{ kind: 'file', file }]);
        expect(mockedApi.uploadFile).toHaveBeenCalledWith(file, expect.any(AbortSignal));
        expect(screen.getByRole('list', { name: 'Attached files' })).toHaveTextContent('report.pdf');
    });

    it('prefers the file over the filename text pasted alongside it', () => {
        render(<Harness />);
        const file = new File(['a,b'], 'data.csv', { type: '' });
        expect(paste([{ kind: 'string', type: 'text/plain' }, { kind: 'file', file }])).toBe(false);
        expect(mockedApi.uploadFile).toHaveBeenCalledOnce();
        expect(mockedApi.uploadFile).toHaveBeenCalledWith(file, expect.any(AbortSignal));
    });

    it('leaves a plain-text paste to the browser', () => {
        render(<Harness />);
        expect(paste([{ kind: 'string', type: 'text/plain' }, { kind: 'string', type: 'text/html' }])).toBe(true);
        expect(mockedApi.uploadFile).not.toHaveBeenCalled();
        expect(screen.queryByRole('list', { name: 'Attached files' })).not.toBeInTheDocument();
    });

    it('offers to attach a large paste while leaving the pasted text editable', async () => {
        render(<Harness initial={'Question: compare these\n'} />);
        const text = Array.from({ length: 205 }, (_, i) => `line ${i + 1}`).join('\n');
        const box = screen.getByLabelText('Message') as HTMLTextAreaElement;
        box.setSelectionRange(box.value.length, box.value.length);
        expect(paste([{ kind: 'string', type: 'text/plain' }], text)).toBe(true);
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: `Question: compare these\n${text}\nThanks` } });
        expect(screen.getByText('Pasted text · 205 lines')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Attach as a text file' }));
        expect(screen.getByLabelText('Message')).toHaveValue('Question: compare these\nThanks');
        const file = mockedApi.uploadFile.mock.calls[0][0];
        expect(file.name).toBe('pasted-text-205-lines.txt');
        expect(await file.text()).toBe(text);
        expect(screen.getByRole('list', { name: 'Attached files' })).toHaveTextContent(file.name);
    });

    it('offers an attachment for a Windows CRLF paste', async () => {
        render(<Harness initial="Question: " />);
        const windowsText = Array.from({ length: 40 }, (_, i) => `line ${i + 1}`).join('\r\n');
        const normalizedText = windowsText.replace(/\r\n/g, '\n');
        const box = screen.getByLabelText('Message') as HTMLTextAreaElement;
        box.setSelectionRange(box.value.length, box.value.length);
        expect(paste([{ kind: 'string', type: 'text/plain' }], windowsText)).toBe(true);
        fireEvent.change(box, { target: { value: `Question: ${normalizedText}` } });

        expect(screen.getByText('Pasted text · 40 lines')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Attach as a text file' }));
        expect(box).toHaveValue('Question: ');
        expect(await mockedApi.uploadFile.mock.calls[0][0].text()).toBe(normalizedText);
    });

    it('leaves no blank line where an attached paste was', () => {
        render(<Harness />);
        const text = Array.from({ length: 40 }, (_, i) => `line ${i}`).join('\n');
        paste([{ kind: 'string', type: 'text/plain' }], text);
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: `${text}\nWhat changed?` } });
        fireEvent.click(screen.getByRole('button', { name: 'Attach as a text file' }));
        expect(screen.getByLabelText('Message')).toHaveValue('What changed?');
    });

    it('keeps a large paste in the message when requested', () => {
        render(<Harness />);
        const text = Array.from({ length: 40 }, (_, i) => `line ${i}`).join('\n');
        paste([{ kind: 'string', type: 'text/plain' }], text);
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: text } });
        fireEvent.click(screen.getByRole('button', { name: 'Keep in message' }));
        expect(screen.getByLabelText('Message')).toHaveValue(text);
        expect(mockedApi.uploadFile).not.toHaveBeenCalled();
    });

    it('shows the upload error for an unsupported or oversized file', async () => {
        mockedApi.uploadFile.mockRejectedValue(new Error("Upload failed: File type '.exe' is not allowed."));
        render(<Harness />);
        paste([{ kind: 'file', file: new File(['MZ'], 'setup.exe', { type: 'application/x-msdownload' }) }]);
        expect(await screen.findByRole('alert')).toHaveTextContent("File type '.exe' is not allowed.");
        expect(screen.getByRole('list', { name: 'Attached files' })).toHaveTextContent('setup.exe');
    });

    it('still attaches a pasted screenshot as an image', () => {
        const { container } = render(<Harness />);
        const file = new File(['png'], '', { type: 'image/png' });
        expect(paste([{ kind: 'file', file }])).toBe(false);
        expect(mockedApi.uploadFile).toHaveBeenCalledWith(file, expect.any(AbortSignal));
        expect(container.querySelector('img.composer-attachment-thumb')).toHaveAttribute('src', 'blob:preview');
        expect(screen.getByRole('list', { name: 'Attached files' })).toHaveTextContent(/screenshot-.*\.png/);
    });
});

describe('Composer height', () => {
    it('leaves growing to the browser where it sizes the box itself', () => {
        const spy = vi.spyOn(CSS, 'supports').mockImplementation((p: string) => p === 'field-sizing');
        render(<Harness initial={'a long line '.repeat(40)} />);
        // Measuring by hand would force a layout of the whole page on every key.
        expect((screen.getByLabelText('Message') as HTMLTextAreaElement).style.height).toBe('');
        spy.mockRestore();
    });

    it('shrinks back when a long disabled-reason placeholder clears', () => {
        // An engine without field-sizing: the box is measured by hand.
        const supports = vi.spyOn(CSS, 'supports').mockReturnValue(false);
        // Chrome counts the placeholder in scrollHeight; jsdom has no layout.
        const spy = vi.spyOn(HTMLTextAreaElement.prototype, 'scrollHeight', 'get')
            .mockImplementation(function (this: HTMLTextAreaElement) {
                return this.value ? 24 : Math.min(24 * Math.ceil(this.placeholder.length / 20), 400);
            });
        const reason = 'Checking whether GAIA is set up and the model server is reachable';
        const { rerender } = render(<Harness disabledReason={reason} />);
        const box = screen.getByLabelText('Message') as HTMLTextAreaElement;
        expect(parseInt(box.style.height, 10)).toBeGreaterThan(24);
        rerender(<Harness disabledReason={null} />);
        expect(box.style.height).toBe('24px');
        spy.mockRestore();
        supports.mockRestore();
    });
});

describe('Composer message length (#5716)', () => {
    it('blocks a message over the limit and says what to do instead', () => {
        const onSubmit = vi.fn();
        render(<Harness initial={'x'.repeat(MAX_MESSAGE_CHARS + 1)} onSubmit={onSubmit} />);

        expect(screen.getByRole('alert')).toHaveTextContent('Too long to send');
        expect(screen.getByRole('alert')).toHaveTextContent('attach it');
        expect(screen.getByLabelText('Send')).toBeDisabled();
        fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Enter' });
        expect(onSubmit).not.toHaveBeenCalled();
    });

    it("counts an attached file's link, which goes out with the text", async () => {
        mockedApi.uploadFile.mockResolvedValue({ url: '/u/a.txt' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const { container } = render(<Harness initial={'x'.repeat(MAX_MESSAGE_CHARS - 5)} />);
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();

        const input = container.querySelector('input[type="file"]') as HTMLInputElement;
        fireEvent.change(input, { target: { files: [new File(['x'], 'a.txt')] } });

        expect(await screen.findByRole('alert')).toHaveTextContent('Too long to send');
        expect(screen.getByLabelText('Send')).toBeDisabled();
    });

    it('sends a message right at the limit', () => {
        const onSubmit = vi.fn();
        render(<Harness initial={'x'.repeat(MAX_MESSAGE_CHARS)} onSubmit={onSubmit} />);

        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Enter' });
        expect(onSubmit).toHaveBeenCalledTimes(1);
    });
});

describe('Composer with a refused file', () => {
    it('does not send until the refused file is removed, and says which one', async () => {
        mockedApi.uploadFile.mockRejectedValue(new Error('GAIA can\'t read .exe files.'));
        const onSubmit = vi.fn();
        render(<Harness initial="Compare them" onSubmit={onSubmit} />);
        fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, { target: { files: [new File(['x'], 'thing.exe')] } });

        expect(await screen.findByRole('alert', { name: '' })).toHaveTextContent("Remove thing.exe before sending: GAIA can't read it, so it would be left out.");
        expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
        fireEvent.keyDown(screen.getByRole('textbox', { name: 'Message' }), { key: 'Enter' });
        expect(onSubmit).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole('button', { name: 'Remove thing.exe' }));
        expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    });

    it('says "them" when several files are refused', async () => {
        mockedApi.uploadFile.mockRejectedValue(new Error('GAIA can\'t read .exe files.'));
        render(<Harness initial="Compare them" onSubmit={vi.fn()} />);
        fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
            target: { files: [new File(['x'], 'a.exe'), new File(['x'], 'b.exe')] },
        });

        expect(await screen.findByRole('alert', { name: '' })).toHaveTextContent("Remove a.exe, b.exe before sending: GAIA can't read them, so they would be left out.");
    });
});
