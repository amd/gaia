// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createElement, lazy, useState, type ComponentType, type FunctionComponent } from 'react';
import { log } from './logger';

export type LazyPage<P> = FunctionComponent<P> & {
    /** Fetch the page's code; opening it afterwards shows it in the first frame. */
    load: () => Promise<void>;
};

const pages: Array<() => Promise<void>> = [];

/**
 * A page whose code stays out of the startup bundle. `React.lazy` alone shows
 * its fallback for at least 300 ms, however fast the code arrives, so a page
 * already fetched is rendered directly instead.
 *
 * `warm: false` leaves it out of `warmPages`, for code most people never need.
 */
export function lazyPage<P extends object>(fetchPage: () => Promise<ComponentType<P>>, { warm = true } = {}): LazyPage<P> {
    let ready: ComponentType<P> | null = null;
    const get = async () => (ready ??= await fetchPage());
    const Suspending = lazy(async () => ({ default: await get() })) as unknown as ComponentType<P>;
    const load = async () => { await get(); };
    if (warm) pages.push(load);
    // One component per opening: swapping it mid-way would remount the page.
    const Page = (props: P) => createElement(useState(() => ready ?? Suspending)[0], props);
    return Object.assign(Page, { load });
}

const whenIdle = (): Promise<void> => new Promise((resolve) => {
    // Safari has no requestIdleCallback.
    if (typeof window.requestIdleCallback === 'function') window.requestIdleCallback(() => resolve(), { timeout: 5000 });
    else setTimeout(resolve, 200);
});

async function fetchAll(): Promise<void> {
    for (const load of pages) {
        await whenIdle();
        try {
            await load();
        } catch (err) {
            log.ui.warn('A page could not be fetched ahead; opening it tries again', err);
        }
    }
}

let warming: Promise<void> | null = null;

/** Fetch every page's code, one per idle moment, so the first open is as quick as the next. */
export function warmPages(): Promise<void> {
    return (warming ??= fetchAll());
}
