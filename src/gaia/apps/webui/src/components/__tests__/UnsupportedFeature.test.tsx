// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, it, expect, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { isolate } from '../../i18n/registry';
import { tEn, translator } from '../../i18n/translator';
import { describeUploadError } from '../../utils/uploadErrors.core';
import {
    getUnsupportedCategory,
    isExtensionSupported,
    UploadErrorToast,
} from '../UnsupportedFeature';
import { useChatStore } from '../../stores/chatStore';

// ── Pure utility tests ─────────────────────────────────────────────────

describe('getUnsupportedCategory', () => {
    it('returns "Image" for .heic', () => {
        const cat = getUnsupportedCategory('.heic');
        expect(cat).not.toBeNull();
        expect(cat!.label).toBe('Image');
    });

    it('is case-insensitive', () => {
        expect(getUnsupportedCategory('.HEIC')?.label).toBe('Image');
    });

    it('returns null for raster images — the vision model reads them', () => {
        for (const ext of ['.png', '.jpg', '.jpeg', '.webp']) {
            expect(getUnsupportedCategory(ext)).toBeNull();
        }
    });

    it('works without leading dot', () => {
        expect(getUnsupportedCategory('mp4')?.label).toBe('Video');
    });

    it('returns null for a supported extension', () => {
        expect(getUnsupportedCategory('.pdf')).toBeNull();
    });

    it('returns null for .docx — Word indexing is supported', () => {
        expect(getUnsupportedCategory('.docx')).toBeNull();
    });

    it('returns null for .pptx — PowerPoint indexing is supported', () => {
        expect(getUnsupportedCategory('.pptx')).toBeNull();
    });

    it('keeps legacy Office formats (.ppt, .doc, .xls) blocked', () => {
        expect(getUnsupportedCategory('.ppt')?.label).toBe('Microsoft Office');
        expect(getUnsupportedCategory('.doc')?.label).toBe('Microsoft Office');
        expect(getUnsupportedCategory('.xls')?.label).toBe('Microsoft Office');
    });
});

describe('isExtensionSupported', () => {
    it('returns true for .pdf', () => {
        expect(isExtensionSupported('.pdf')).toBe(true);
    });

    it('returns true for .py', () => {
        expect(isExtensionSupported('.py')).toBe(true);
    });

    it('returns true for .pptx — modern PowerPoint is indexable', () => {
        expect(isExtensionSupported('.pptx')).toBe(true);
    });

    it('returns true for .docx — modern Word is indexable', () => {
        expect(isExtensionSupported('.docx')).toBe(true);
    });

    it('returns true for .png and .JPG — images are indexable', () => {
        expect(isExtensionSupported('.png')).toBe(true);
        expect(isExtensionSupported('.JPG')).toBe(true);
    });

    it('returns false for .exe', () => {
        expect(isExtensionSupported('.exe')).toBe(false);
    });

    it('is case-insensitive', () => {
        expect(isExtensionSupported('.PDF')).toBe(true);
    });
});

// ── Component render tests ─────────────────────────────────────────────

describe('UploadErrorToast', () => {
    it('stays on screen until it is dismissed', () => {
        vi.useFakeTimers();
        try {
            const onDismiss = vi.fn();
            render(<UploadErrorToast filename="notes.pdf" error="The file could not be read" onDismiss={onDismiss} />);
            vi.advanceTimersByTime(60_000);
            expect(onDismiss).not.toHaveBeenCalled();
        } finally {
            vi.useRealTimers();
        }
    });

    it('renders file type error with dismiss button', async () => {
        const user = userEvent.setup();
        const onDismiss = vi.fn();

        render(
            <UploadErrorToast
                filename="photo.heic"
                error="Unsupported file type"
                onDismiss={onDismiss}
                timeout={0}
            />
        );

        expect(screen.getByText('Image files not supported')).toBeInTheDocument();
        expect(screen.getByRole('link', { name: /request this feature/i })).toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: /dismiss/i }));
        expect(onDismiss).toHaveBeenCalledOnce();
    });

    it('says what to do with a refused video or image, not only that it was refused', () => {
        const { rerender } = render(
            <UploadErrorToast filename="call.mp4" error="Unsupported file type" onDismiss={() => {}} timeout={0} />
        );
        expect(screen.getByText(/Attach the video to a chat, and GAIA will transcribe it\./)).toBeInTheDocument();
        // Attaching already works, so there is no feature to request.
        expect(screen.queryByRole('link')).toBeNull();

        rerender(<UploadErrorToast filename="IMG_1.heic" error="Unsupported file type" onDismiss={() => {}} timeout={0} />);
        expect(screen.getByText(/Convert it to PNG or JPEG/)).toBeInTheDocument();
        expect(screen.getByRole('link')).toBeInTheDocument();
    });

    it('renders connection error correctly', () => {
        render(
            <UploadErrorToast
                filename="doc.pdf"
                error="Failed to fetch"
                onDismiss={() => {}}
                timeout={0}
            />
        );

        expect(screen.getByText('Connection error')).toBeInTheDocument();
    });

    it('renders generic error with bug report link', () => {
        render(
            <UploadErrorToast
                filename="doc.pdf"
                error="Internal server error"
                onDismiss={() => {}}
                timeout={0}
            />
        );

        expect(screen.getByText(/failed to index/i)).toBeInTheDocument();
        expect(screen.getByRole('link', { name: /report this issue/i })).toBeInTheDocument();
    });

    it('says a missing file does not exist, with no bug report link', () => {
        render(
            <UploadErrorToast
                filename="missing.pdf"
                error="File not found: there is no file at C:\Users\me\missing.pdf. Check the path for typos."
                status={404}
                onDismiss={() => {}}
                timeout={0}
            />
        );

        expect(screen.getByText(`"missing.pdf" doesn't exist`)).toBeInTheDocument();
        expect(screen.getByText('Check the path for typos, then add it again.')).toBeInTheDocument();
        expect(screen.queryByRole('link')).toBeNull();
    });

    it('explains the readable folders without claiming the file exists', () => {
        render(
            <UploadErrorToast
                filename="missing.pdf"
                error="GAIA can only read documents under C:\Users\me, and C:\nope\missing.pdf is outside them. Check the path is right."
                status={403}
                onDismiss={() => {}}
                timeout={0}
            />
        );

        expect(screen.getByText(tEn('docs.locationRefused'))).toBeInTheDocument();
        expect(screen.getByText(new RegExp(`can only read documents under.*${tEn('docs.dropInstead').replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`))).toBeInTheDocument();
        expect(screen.queryByText(/Access denied/)).toBeNull();
        expect(screen.queryByRole('link')).toBeNull();
    });

    it('names a file with no extension plainly', () => {
        render(
            <UploadErrorToast
                filename="README"
                error="File type not allowed: 'README' has no file extension, so GAIA can't tell what kind of document it is."
                status={400}
                onDismiss={() => {}}
                timeout={0}
            />
        );

        expect(screen.getByText(tEn('docs.noExtension', { name: 'README' }))).toBeInTheDocument();
        expect(screen.queryByText(/File type not supported: $/)).toBeNull();
        expect(screen.queryByRole('link')).toBeNull();
    });

    it('tells the user to re-save a legacy or password-protected workbook, with no bug report link', () => {
        render(
            <UploadErrorToast
                filename="labs.xlsx"
                error="Could not read labs.xlsx: it is a legacy .xls workbook or is protected with a password."
                status={422}
                kind="unsupported_workbook"
                onDismiss={() => {}}
                timeout={0}
            />
        );

        expect(screen.getByText(tEn('docs.cantReadFile', { name: 'labs.xlsx' }))).toBeInTheDocument();
        expect(screen.getByText(/save a copy as \.xlsx without a password/)).toBeInTheDocument();
        expect(screen.queryByRole('link')).toBeNull();
    });
});

describe('describeUploadError drop hint', () => {
    const refused = { filename: 'a.pdf', error: 'Outside the readable folders.', status: 403 };

    it('offers dropping the file on the desktop only', () => {
        expect(describeUploadError(tEn, { ...refused, canDrop: true }).detail).toContain(tEn('docs.dropInstead'));
        expect(describeUploadError(tEn, refused).detail).toBe(refused.error);
    });
});

describe('describeUploadError file type', () => {
    it('isolates the extension inside the Arabic sentence', () => {
        const view = describeUploadError(translator('ar'), { filename: 'a.xyz', error: 'Unsupported file type', status: 400 });
        expect(view.title).toContain(isolate('.xyz', 'ltr'));
    });
});

describe('UploadErrorToast in Arabic', () => {
    afterEach(() => act(() => useChatStore.getState().setLocale('en')));

    // The 403 detail opens with the server's own sentence, which is English until the backend sends a kind.
    const cases: Array<{ name: string; filename: string; error: string; status?: number; serverDetail?: boolean }> = [
        { name: 'outside the readable folders', filename: 'win.ini', error: 'GAIA can only read documents under C:\\Users\\me.', status: 403, serverDetail: true },
        { name: 'an unsupported image', filename: 'photo.heic', error: 'Unsupported file type' },
        { name: 'no extension', filename: 'README', error: 'File type not allowed: no extension', status: 400 },
        { name: 'an unknown type', filename: 'data.xyz', error: 'File type not allowed: .xyz' },
        { name: 'a connection error', filename: 'doc.pdf', error: 'Failed to fetch' },
        { name: 'an unexpected error', filename: 'doc.pdf', error: '' },
    ];

    it.each(cases)('leads with Arabic for $name', ({ filename, error, status, serverDetail }) => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<UploadErrorToast filename={filename} error={error} status={status} onDismiss={() => {}} />);

        // Arabic first, English after it as the gloss.
        const leadsArabic = /^[\u0600-\u06FF]/;
        const lead = (el: Element | null) => (el?.textContent ?? '').replace(/[\u2066-\u2069]/g, '').trim();
        expect(lead(document.querySelector('.upload-error-title'))).toMatch(leadsArabic);
        const detail = lead(document.querySelector('.upload-error-detail'));
        expect(detail).toMatch(serverDetail ? /[\u0600-\u06FF]/ : leadsArabic);
        expect((screen.getByRole('button').getAttribute('aria-label') ?? '').replace(/[\u2066-\u2069]/g, '')).toMatch(leadsArabic);
        for (const link of screen.queryAllByRole('link')) expect(lead(link)).toMatch(leadsArabic);
    });
});
