// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { Suspense } from 'react';
import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

afterEach(() => { vi.resetModules(); });

const Hello = ({ name }: { name: string }) => <p>Hello {name}</p>;

describe('lazyPage', () => {
    it('shows a fetched page in the first frame, with no loading state before it', async () => {
        const { lazyPage } = await import('../lazyPage');
        const Page = lazyPage(async () => Hello);
        await Page.load();
        render(<Suspense fallback={<p>Loading</p>}><Page name="GAIA" /></Suspense>);
        // No await: React.lazy would still show its fallback here, and hold it for 300 ms.
        expect(screen.getByText('Hello GAIA')).toBeInTheDocument();
        expect(screen.queryByText('Loading')).not.toBeInTheDocument();
    });

    it('still opens a page that was not fetched ahead, and keeps it mounted afterwards', async () => {
        const { lazyPage } = await import('../lazyPage');
        const Page = lazyPage(async () => Hello);
        const view = render(<Suspense fallback={<p>Loading</p>}><Page name="GAIA" /></Suspense>);
        const shown = await screen.findByText('Hello GAIA');
        view.rerender(<Suspense fallback={<p>Loading</p>}><Page name="again" /></Suspense>);
        expect(screen.getByText('Hello again')).toBe(shown);
    });

    it('fetches every page once the app is up, except those left out, and tries a failed one again on opening', async () => {
        const { lazyPage, warmPages } = await import('../lazyPage');
        const terminal = vi.fn(async () => Hello);
        const flaky = vi.fn<() => Promise<typeof Hello>>().mockRejectedValueOnce(new Error('offline')).mockResolvedValue(Hello);
        const last = vi.fn(async () => Hello);
        lazyPage(terminal, { warm: false });
        const Flaky = lazyPage(flaky);
        lazyPage(last);
        await warmPages();
        await warmPages();
        expect(terminal).not.toHaveBeenCalled();
        expect(last).toHaveBeenCalledTimes(1);
        render(<Suspense fallback={<p>Loading</p>}><Flaky name="GAIA" /></Suspense>);
        expect(await screen.findByText('Hello GAIA')).toBeInTheDocument();
    });

    it('keeps going when the window is gone, as it is once a test file ends', async () => {
        const { lazyPage, warmPages } = await import('../lazyPage');
        const fetched = vi.fn(async () => Hello);
        lazyPage(fetched);
        vi.stubGlobal('window', undefined);
        try { await warmPages(); } finally { vi.unstubAllGlobals(); }
        expect(fetched).toHaveBeenCalledTimes(1);
    });

    it('is the only way a page loads late, so none waits out the fallback of React.lazy', () => {
        const src = join(import.meta.dirname, '..', '..');
        const users = readdirSync(src, { recursive: true, encoding: 'utf8' })
            .filter((f) => /\.tsx?$/.test(f) && !f.includes('__tests__'))
            .filter((f) => /import [^;]*\blazy\b[^;]* from 'react'/.test(readFileSync(join(src, f), 'utf8')))
            .map((f) => relative('.', f).replace(/\\/g, '/'));
        expect(users).toEqual(['utils/lazyPage.tsx']);
    });
});
