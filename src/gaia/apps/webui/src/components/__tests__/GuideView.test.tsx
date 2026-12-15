// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { GuideView } from '../GuideView';
import { useChatStore } from '../../stores/chatStore';
import { GUIDE, guideHref, resolveGuideLink, type GuideBlock } from '../../guide/guide';

function blocksOf(type: string, blocks: GuideBlock[] = GUIDE.pages.flatMap((p) => p.blocks)): GuideBlock[] {
    return blocks.flatMap((b) => [...(b.type === type ? [b] : []), ...blocksOf(type, b.children ?? [])]);
}

describe('GuideView', () => {
    beforeEach(() => {
        act(() => useChatStore.setState({ guide: { page: '', seq: 1 }, locale: 'en' }));
    });

    it('opens on the overview with every page listed', () => {
        render(<GuideView />);
        const nav = screen.getByRole('navigation', { name: 'Guide pages' });
        expect(within(nav).getAllByRole('button')).toHaveLength(GUIDE.pages.length);
        expect(within(nav).getByRole('button', { name: 'Overview' })).toHaveAttribute('aria-current', 'page');
        expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(GUIDE.pages[0].heading);
    });

    it('moves between pages from the list and the pager', () => {
        render(<GuideView />);
        const nav = screen.getByRole('navigation', { name: 'Guide pages' });
        fireEvent.click(within(nav).getByRole('button', { name: 'Getting started' }));
        expect(useChatStore.getState().guide?.page).toBe('getting-started');
        const next = GUIDE.pages[2];
        const matches = screen.getAllByRole('button', { name: next.title });
        fireEvent.click(matches[matches.length - 1]);
        expect(useChatStore.getState().guide?.page).toBe(next.id);
    });

    it('follows a link to another guide page inside the app', () => {
        render(<GuideView />);
        const card = screen.getByRole('button', { name: /Get started in minutes/ });
        fireEvent.click(card);
        expect(useChatStore.getState().guide?.page).toBe('getting-started');
    });

    it('shows every page without throwing, pictures included', () => {
        for (const page of GUIDE.pages) {
            act(() => useChatStore.setState({ guide: { page: page.id, seq: 1 } }));
            const { unmount } = render(<GuideView />);
            expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(page.heading);
            unmount();
        }
        expect(blocksOf('image').length).toBeGreaterThan(0);
    });

    it('closes on the close button', () => {
        render(<GuideView />);
        fireEvent.click(screen.getByRole('button', { name: 'Close the user guide' }));
        expect(useChatStore.getState().guide).toBeNull();
    });

    it('says the guide is in English when the app is not', () => {
        act(() => useChatStore.setState({ locale: 'de' }));
        render(<GuideView />);
        expect(screen.getByText('Das Benutzerhandbuch ist auf Englisch.')).toBeInTheDocument();
        expect(screen.getByRole('article')).toHaveAttribute('lang', 'en');
    });

    it('links the open page to the same page online', () => {
        act(() => useChatStore.setState({ guide: { page: 'chat', seq: 1 } }));
        render(<GuideView />);
        expect(screen.getByRole('link', { name: 'Open online' })).toHaveAttribute('href', 'https://amd-gaia.ai/docs/guides/agent-ui/chat');
    });
});

describe('resolveGuideLink', () => {
    it('keeps guide pages in the app and sends the rest of the docs online', () => {
        expect(resolveGuideLink('/guides/agent-ui/chat#the-message-box')).toEqual({ kind: 'page', page: 'chat', anchor: 'the-message-box' });
        expect(resolveGuideLink('/guides/agent-ui#what-you-need')).toEqual({ kind: 'page', page: '', anchor: 'what-you-need' });
        expect(resolveGuideLink('#shortcuts', 'documents')).toEqual({ kind: 'page', page: 'documents', anchor: 'shortcuts' });
        expect(resolveGuideLink('/guides/tui')).toEqual({ kind: 'external', url: 'https://amd-gaia.ai/docs/guides/tui' });
        expect(resolveGuideLink('https://github.com/amd/gaia')).toEqual({ kind: 'external', url: 'https://github.com/amd/gaia' });
        expect(guideHref('', 'what-you-need')).toBe('https://amd-gaia.ai/docs/guides/agent-ui#what-you-need');
    });

    it('resolves every in-guide link to a page and heading the bundle has', () => {
        const ids = new Map(GUIDE.pages.map((p) => [p.id, new Set(blocksOf('heading', p.blocks).map((h) => h.id))]));
        const hrefs = [
            ...blocksOf('card').map((c) => c.href).filter((h): h is string => !!h && h.startsWith('/guides/agent-ui')),
            ...blocksOf('md').flatMap((b) => [...(b.md ?? '').matchAll(/\]\((\/guides\/agent-ui[^)\s]*)\)/g)].map((m) => m[1])),
        ];
        expect(hrefs.length).toBeGreaterThan(0);
        for (const href of hrefs) {
            const link = resolveGuideLink(href);
            expect(link.kind, href).toBe('page');
            if (link.kind === 'page' && link.anchor) expect(ids.get(link.page)?.has(link.anchor), href).toBe(true);
        }
    });
});
