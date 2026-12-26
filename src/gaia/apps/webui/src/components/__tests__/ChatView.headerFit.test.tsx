// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The title and the buttons both need room in the chat header. */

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

/** A 400px chat beside a wide sidebar, with 138px of native controls and a 12px gap. */
function WindowHeader({ editing, iconsEnd }: { editing: boolean; iconsEnd: number }) {
    const { header, fit } = useHeaderFit('Chat');
    return (
        <header ref={header} data-testid="header" data-fit={fit} style={{ paddingRight: 150 }}>
            {editing
                ? <input className="title-edit" defaultValue="Chat" />
                : <button className="task-title"><span>Chat</span></button>}
            <div className="task-header-right" ref={(row) => {
                if (!row) return;
                const end = { full: 310, icons: iconsEnd, menu: 250 }[fit];
                row.parentElement!.getBoundingClientRect = () => new DOMRect(0, 0, 400, 48);
                row.getBoundingClientRect = () => new DOMRect(28, 8, end - 28, 28);
            }} />
        </header>
    );
}

afterEach(() => { needs = {}; });

describe('the chat header and its title', () => {
    it.each([
        [58, 58, 'nowrap', 'menu'],
        [120, 120, 'nowrap', 'full'],
        [0, 0, 'nowrap', 'full'],
        [58, 58, 'wrap', 'full'],
        [280, 520, 'nowrap', 'full'],
    ] as const)('uses the rename box width, even for a long name (%ipx box, %ipx text, %s)', (width, textWidth, flexWrap, expected) => {
        function RenameHeader() {
            const { header, fit } = useHeaderFit('Chat');
            return (
                <header ref={header} data-testid="header" data-fit={fit} style={{ flexWrap }}>
                    <input className="title-edit" defaultValue={textWidth > width ? 'Quarterly planning and follow-up notes for next year' : 'Chat'} ref={(input) => {
                        if (!input) return;
                        Object.defineProperty(input, 'clientWidth', { configurable: true, value: width });
                        Object.defineProperty(input, 'scrollWidth', { configurable: true, value: textWidth });
                    }} />
                </header>
            );
        }
        render(<RenameHeader />);
        expect(fit()).toBe(expected);
    });

    it('keeps the last action clear of the window controls even when the title fits', () => {
        render(<WindowHeader editing={false} iconsEnd={294} />);
        expect(fit()).toBe('menu');
    });

    it('checks the buttons while renaming and keeps them out of the menu when they fit', () => {
        render(<WindowHeader editing iconsEnd={250} />);
        expect(fit()).toBe('icons');
    });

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
