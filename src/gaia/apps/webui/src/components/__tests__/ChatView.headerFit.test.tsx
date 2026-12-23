// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The header folds only when the title would be cut, and says what it folded. */

import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { useHeaderFit } from '../../hooks/useHeaderFit';
import { PrivateChatButton } from '../PrivateChatButton';

/** How wide the title is at each stage; its box is always 100. */
let needs: Record<string, number> = {};

function Header({ title }: { title: string }) {
    const { header, fit } = useHeaderFit(title);
    return (
        <header ref={header} data-testid="header" data-fit={fit}>
            <button type="button" className="task-title"><span ref={(el) => {
                if (!el) return;
                Object.defineProperty(el, 'clientWidth', { configurable: true, get: () => 100 });
                Object.defineProperty(el, 'scrollWidth', { configurable: true, get: () => needs[el.closest('header')!.dataset.fit!] });
            }}>{title}</span></button>
        </header>
    );
}

const fit = () => screen.getByTestId('header').dataset.fit;

afterEach(() => { needs = {}; });

describe('the chat header and its title', () => {
    it('shows everything while the title fits', () => {
        needs = { full: 100, icons: 100, menu: 100 };
        render(<Header title="a" />);
        expect(fit()).toBe('full');
    });

    it('drops the Private label before it moves any button', () => {
        needs = { full: 150, icons: 100, menu: 100 };
        render(<Header title="a" />);
        expect(fit()).toBe('icons');
    });

    it('moves buttons only when the title is still cut, and brings them back for a shorter one', () => {
        needs = { full: 200, icons: 150, menu: 120 };
        const { rerender } = render(<Header title="a long title" />);
        expect(fit()).toBe('menu');
        needs = { full: 100, icons: 100, menu: 100 };
        rerender(<Header title="b" />);
        expect(fit()).toBe('full');
    });
});

describe('the Private button in words', () => {
    it('says whether the chat is private where there is room', () => {
        const { rerender } = render(<PrivateChatButton isPrivate labelled onToggle={() => {}} />);
        expect(screen.getByRole('button', { name: 'Turn off private chat' })).toHaveTextContent('Private chat');
        rerender(<PrivateChatButton isPrivate={false} labelled onToggle={() => {}} />);
        expect(screen.getByRole('button', { name: 'Turn on private chat' })).toHaveTextContent('Private: off');
        rerender(<PrivateChatButton isPrivate={false} labelled={false} onToggle={() => {}} />);
        expect(screen.getByRole('button', { name: 'Turn on private chat' })).toHaveTextContent('');
    });
});
