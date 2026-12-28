// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useAttachments } from '../useAttachments';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';

vi.mock('../../services/api', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../services/api')>()),
    uploadFile: vi.fn(),
}));

function refusal(status: string, httpStatus: number, body: Record<string, unknown>) {
    return new api.ApiError(String(body.message), httpStatus, String(body.message), status, [], { status, ...body });
}

async function attachRefused(name: string, err: unknown): Promise<string | undefined> {
    vi.mocked(api.uploadFile).mockRejectedValue(err);
    const { result } = renderHook(() => useAttachments());
    act(() => result.current.addFiles([new File(['x'], name)]));
    await waitFor(() => expect(result.current.attachments[0].error).toBeTruthy());
    return result.current.attachments[0].error;
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => useChatStore.setState({ locale: 'en' }));

describe('useAttachments upload refusals', () => {
    it('explains a file with no extension in plain words', async () => {
        const msg = await attachRefused('noext', refusal('no_extension', 400, { message: 'server english', extension: '' }));
        expect(msg).toBe("This file has no extension. Add one, such as .txt, and try again.");
    });

    it('names the unsupported extension', async () => {
        const msg = await attachRefused('a.xyz', refusal('unsupported_type', 400, { message: 'server english', extension: '.xyz' }));
        expect(msg).toContain('.xyz');
        expect(msg).not.toContain("''");
    });

    it('says how big the file is and what the limit is', async () => {
        const msg = await attachRefused('big.txt', refusal('too_large', 413, { message: 'server english', size_mb: '25.0', max_mb: '20' }));
        expect(msg).toBe('This file is 25.0 MB. The limit is 20 MB.');
    });

    it('shows refusals in Arabic, not the server English', async () => {
        useChatStore.setState({ locale: 'ar' });
        const empty = await attachRefused('blank.txt', refusal('empty_file', 400, { message: 'Uploaded file is empty' }));
        expect(empty).toContain('فارغ');
        expect(empty).not.toContain('Uploaded file is empty');
    });

    it('keeps the server words for a refusal it has no translation for', async () => {
        const msg = await attachRefused('a.txt', refusal('something_new', 400, { message: 'Brand new refusal' }));
        expect(msg).toBe('Brand new refusal');
    });
});

describe('useAttachments the same file twice', () => {
    it('keeps one chip when the same file is attached again', async () => {
        vi.mocked(api.uploadFile).mockResolvedValue({ url: '/files/notes.txt' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const { result } = renderHook(() => useAttachments());
        const file = new File(['hello'], 'notes.txt', { lastModified: 1000 });
        act(() => result.current.addFiles([file]));
        act(() => result.current.addFiles([new File(['hello'], 'notes.txt', { lastModified: 1000 })]));
        act(() => result.current.addFiles([file, file]));
        await waitFor(() => expect(result.current.hasUploaded).toBe(true));
        expect(result.current.attachments).toHaveLength(1);
        expect(api.uploadFile).toHaveBeenCalledTimes(1);
    });

    it('still adds a different file with the same name', () => {
        vi.mocked(api.uploadFile).mockResolvedValue({ url: '/files/x' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const { result } = renderHook(() => useAttachments());
        act(() => result.current.addFiles([new File(['one'], 'notes.txt', { lastModified: 1 })]));
        act(() => result.current.addFiles([new File(['two!'], 'notes.txt', { lastModified: 2 })]));
        expect(result.current.attachments).toHaveLength(2);
    });

    it('preserves distinct files with identical metadata from a single drop', async () => {
        vi.mocked(api.uploadFile).mockResolvedValue({ url: '/files/x' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const { result } = renderHook(() => useAttachments());
        const files = ['East', 'West'].map((text) => new File([text], 'plan.txt', { lastModified: 1000 }));
        await act(async () => result.current.addFiles([...files, files[0]]));
        expect(result.current.attachments.map((a) => a.file)).toEqual(files);
        expect(result.current.similar).toEqual([]);
        expect(api.uploadFile).toHaveBeenCalledTimes(2);
    });

    it('asks about a second pick while the first copy is available for retry', async () => {
        vi.mocked(api.uploadFile).mockRejectedValueOnce(new api.ApiError('Busy', 503, '', null))
            .mockResolvedValue({ url: '/api/files/uploads/notes.txt' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const { result } = renderHook(() => useAttachments());
        const pick = () => new File(['a'], 'notes.txt', { lastModified: 4 });
        const original = pick();
        const duplicate = pick();
        act(() => result.current.addFiles([original]));
        await waitFor(() => expect(result.current.attachments[0].retryable).toBe(true));
        act(() => result.current.addFiles([original, duplicate]));
        expect(result.current.similar).toEqual([duplicate]);
        expect(api.uploadFile).toHaveBeenCalledTimes(1);
        await act(async () => result.current.retryFailed());
        expect(result.current.similar).toEqual([duplicate]);
        act(() => result.current.resolveSimilar(false));
        expect(result.current.compose('')).toBe('[notes.txt](/api/files/uploads/notes.txt)');
        expect(api.uploadFile).toHaveBeenCalledTimes(2);
    });

    it('drops unconfirmed files with the rest of a cleared draft', async () => {
        vi.mocked(api.uploadFile).mockResolvedValue({ url: '/files/x' } as Awaited<ReturnType<typeof api.uploadFile>>);
        const { result } = renderHook(() => useAttachments());
        const files = ['East', 'West'].map((text) => new File([text], 'plan.txt', { lastModified: 1000 }));
        await act(async () => result.current.addFiles([files[0]]));
        act(() => result.current.addFiles([files[1]]));
        expect(result.current.similar).toEqual([files[1]]);
        act(() => result.current.clear());
        expect(result.current.similar).toEqual([]);
        expect(api.uploadFile).toHaveBeenCalledTimes(1);
    });
});

describe('useAttachments large selections', () => {
    function holdUploads() {
        type Uploaded = Awaited<ReturnType<typeof api.uploadFile>>;
        const finish = new Map<string, () => void>();
        vi.mocked(api.uploadFile).mockImplementation((file, signal) => new Promise<Uploaded>((resolve, reject) => {
            finish.set(file.name, () => resolve({ url: '/uploads/' + file.name } as Uploaded));
            signal?.addEventListener('abort', () => reject(new Error('cancelled')), { once: true });
        }));
        return finish;
    }
    const files = Array.from({ length: 100 }, (_, i) => new File(['x'], `receipt-${i}.txt`));

    it('retries only interrupted uploads, once per activation, in their original slots', async () => {
        vi.mocked(api.uploadFile).mockImplementation(async (file) => {
            if (file === files[1]) return { url: '/uploads/kept' } as Awaited<ReturnType<typeof api.uploadFile>>;
            if (file === files[2]) throw refusal('too_large', 413, { size_mb: 21, max_mb: 20 });
            if (file === files[3]) throw new TypeError('Failed to fetch');
            throw new api.ApiError('Temporarily unavailable', 503, '', null);
        });
        const { result } = renderHook(() => useAttachments());
        act(() => result.current.addFiles(files.slice(0, 8)));
        await waitFor(() => expect(result.current.uploading).toBe(false));
        expect(result.current.attachments.filter((a) => a.retryable)).toHaveLength(6);
        const ids = result.current.attachments.map((a) => a.id);
        const finish = holdUploads();
        act(() => {
            result.current.retryFailed();
            result.current.retryFailed();
        });
        expect([...finish.keys()]).toEqual([0, 3, 4, 5].map((i) => files[i].name));
        await act(async () => { for (const done of [...finish.values()].reverse()) done(); });
        await act(async () => { finish.get(files[7].name)!(); finish.get(files[6].name)!(); });
        expect(api.uploadFile).toHaveBeenCalledTimes(14);
        expect(result.current.attachments.map((a) => a.id)).toEqual(ids);
        expect(result.current.attachments.filter((a) => a.error).map((a) => a.id)).toEqual([ids[2]]);
        expect(result.current.attachments[1].serverUrl).toBe('/uploads/kept');
        expect(result.current.compose('Read')).toMatch(/receipt-0.*receipt-1.*receipt-3.*receipt-4.*receipt-5.*receipt-6.*receipt-7/s);
    });

    it('limits in-flight uploads across drops, skips a removed file and composes in selection order', async () => {
        const finish = holdUploads();
        const { result } = renderHook(() => useAttachments());
        act(() => {
            result.current.addFiles(files.slice(0, 5));
            result.current.addFiles(files.slice(4, 7));
        });
        expect(result.current.attachments).toHaveLength(7);
        expect(api.uploadFile).toHaveBeenCalledTimes(4);
        await act(async () => {
            result.current.remove(result.current.attachments[4].id);
            finish.get(files[3].name)!();
        });
        expect([...finish.keys()]).toEqual([0, 1, 2, 3, 5].map((i) => files[i].name));
        await act(async () => result.current.remove(result.current.attachments[2].id));
        expect(vi.mocked(api.uploadFile).mock.calls[2][1]?.aborted).toBe(true);
        expect(finish.has(files[6].name)).toBe(true);
        await act(async () => { for (const done of [...finish.values()].reverse()) done(); });
        expect(result.current.uploading).toBe(false);
        const message = result.current.compose('Read');
        expect(message).toMatch(/receipt-0.*receipt-1.*receipt-3.*receipt-5.*receipt-6/s);
        expect(message).not.toMatch(/receipt-[24]/);
    });

    it('discards the queue on clear and aborts the next batch on unmount', async () => {
        holdUploads();
        const { result, unmount } = renderHook(() => useAttachments());
        act(() => result.current.addFiles(files));
        expect(result.current.attachments).toHaveLength(100);
        expect(api.uploadFile).toHaveBeenCalledTimes(4);
        await act(async () => {
            result.current.clear();
            result.current.addFiles(files.slice(50));
        });
        expect(result.current.attachments).toHaveLength(50);
        expect(api.uploadFile).toHaveBeenCalledTimes(8);
        expect(vi.mocked(api.uploadFile).mock.calls.slice(0, 4).every(([, s]) => s?.aborted)).toBe(true);
        await act(async () => unmount());
        expect(api.uploadFile).toHaveBeenCalledTimes(8);
        expect(vi.mocked(api.uploadFile).mock.calls.every(([, s]) => s?.aborted)).toBe(true);
    });
});

describe('useAttachments old Office files', () => {
    it.each([['.doc', '.docx'], ['.xls', '.xlsx'], ['.ppt', '.pptx']])('tells the user to save %s as %s', async (ext, modern) => {
        const msg = await attachRefused(`old${ext}`, refusal('unsupported_type', 400, { message: 'server english', extension: ext }));
        expect(msg).toContain(`save it as ${modern}`);
        expect(msg).not.toContain('Attach an image');
    });
});
