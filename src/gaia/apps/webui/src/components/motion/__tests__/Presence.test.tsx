// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AnimatedRows, mergeKeys, Presence, Swap } from '..';
import { DURATION, EXIT_MARGIN, enterFor, exitFor } from '../spec';

function stubReducedMotion(reduced: boolean) {
    vi.stubGlobal('matchMedia', (query: string) => ({
        matches: reduced && query === '(prefers-reduced-motion: reduce)',
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
    }));
}

beforeEach(() => {
    vi.useFakeTimers();
    stubReducedMotion(false);
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe('Presence', () => {
    it('mounts its child when shown, entering', () => {
        render(<Presence show kind="slideUp"><p>hello</p></Presence>);
        const wrapper = screen.getByText('hello').parentElement!;
        expect(wrapper).toHaveClass('presence', 'presence--slideUp', 'is-entering');
    });

    it('renders nothing while hidden from the start', () => {
        const { container } = render(<Presence show={false}><p>hello</p></Presence>);
        expect(container).toBeEmptyDOMElement();
    });

    it('keeps the child through the exit and removes it after animationend', () => {
        const { rerender } = render(<Presence show><p>hello</p></Presence>);
        rerender(<Presence show={false}>{null}</Presence>);
        const wrapper = screen.getByText('hello').parentElement!;
        expect(wrapper).toHaveClass('is-exiting');
        expect(wrapper).toHaveAttribute('aria-hidden', 'true');
        fireEvent.animationEnd(wrapper);
        expect(screen.queryByText('hello')).toBeNull();
    });

    it('ignores the animationend of a child', () => {
        const { rerender } = render(<Presence show><p>hello</p></Presence>);
        rerender(<Presence show={false}>{null}</Presence>);
        fireEvent.animationEnd(screen.getByText('hello'));
        expect(screen.getByText('hello')).toBeInTheDocument();
    });

    it('removes the child after the timeout when no animationend comes', () => {
        const done = vi.fn();
        const { rerender } = render(<Presence show onExited={done}><p>hello</p></Presence>);
        rerender(<Presence show={false} onExited={done}>{null}</Presence>);
        act(() => { vi.advanceTimersByTime(DURATION.fast + EXIT_MARGIN - 1); });
        expect(screen.getByText('hello')).toBeInTheDocument();
        act(() => { vi.advanceTimersByTime(1); });
        expect(screen.queryByText('hello')).toBeNull();
        expect(done).toHaveBeenCalledTimes(1);
    });

    it('comes back when shown again during the exit', () => {
        const { rerender } = render(<Presence show><p>hello</p></Presence>);
        rerender(<Presence show={false}>{null}</Presence>);
        rerender(<Presence show><p>hello</p></Presence>);
        act(() => { vi.advanceTimersByTime(1000); });
        expect(screen.getByText('hello').parentElement).toHaveClass('is-entering');
    });

    it('wraps a height child in an inner clip', () => {
        render(<Presence show kind="height"><p>hello</p></Presence>);
        expect(screen.getByText('hello').parentElement).toHaveClass('presence-inner');
    });

    it('uses the reduced-motion class under prefers-reduced-motion', () => {
        stubReducedMotion(true);
        render(<Presence show kind="slideDown"><p>hello</p></Presence>);
        expect(screen.getByText('hello').parentElement).toHaveClass('presence--reduced');
    });

    it('does not use it otherwise', () => {
        render(<Presence show><p>hello</p></Presence>);
        expect(screen.getByText('hello').parentElement).not.toHaveClass('presence--reduced');
    });

    it('skips the enter animation when appear is false', () => {
        render(<Presence show appear={false}><p>hello</p></Presence>);
        expect(screen.getByText('hello').parentElement).not.toHaveClass('is-entering');
    });
});

describe('spec', () => {
    it('enters at the standard duration and exits at the fast one, sliding 8 px', () => {
        expect(enterFor('slideUp', false)).toEqual({ offset: 8, height: false, duration: 200 });
        expect(exitFor('slideDown', false)).toEqual({ offset: -8, height: false, duration: 120 });
        expect(enterFor('height', false).height).toBe(true);
    });

    it('makes every enter and exit a fast fade under reduced motion', () => {
        for (const kind of ['fade', 'slideUp', 'slideDown', 'height'] as const) {
            expect(enterFor(kind, true)).toEqual({ offset: 0, height: false, duration: 120 });
            expect(exitFor(kind, true)).toEqual({ offset: 0, height: false, duration: 120 });
        }
    });
});

describe('Swap', () => {
    it('cross-fades: the old content leaves while the new one enters', () => {
        const { rerender } = render(<Swap keyed="a"><p>first</p></Swap>);
        expect(screen.getByText('first').parentElement).not.toHaveClass('is-entering');
        rerender(<Swap keyed="b"><p>second</p></Swap>);
        expect(screen.getByText('first').parentElement).toHaveClass('is-exiting');
        expect(screen.getByText('second').parentElement).toHaveClass('is-entering');
        act(() => { vi.advanceTimersByTime(DURATION.fast + EXIT_MARGIN); });
        expect(screen.queryByText('first')).toBeNull();
        expect(screen.getByText('second')).toBeInTheDocument();
    });
});

describe('AnimatedRows', () => {
    const render1 = (items: { id: number; text: string }[]) => (
        <AnimatedRows as="ul" rowAs="li" items={items} getKey={(i) => i.id} render={(i) => <span>{i.text}</span>} />
    );

    it('keeps a removed row through its exit, then drops it and the list', () => {
        const { rerender, container } = render(render1([{ id: 1, text: 'one' }, { id: 2, text: 'two' }]));
        rerender(render1([{ id: 2, text: 'two' }]));
        expect(screen.getByText('one').closest('li')).toHaveClass('is-exiting');
        act(() => { vi.advanceTimersByTime(DURATION.fast + EXIT_MARGIN); });
        expect(screen.queryByText('one')).toBeNull();
        rerender(render1([]));
        act(() => { vi.advanceTimersByTime(DURATION.fast + EXIT_MARGIN); });
        expect(container).toBeEmptyDOMElement();
    });

    it('merges a removed key back at its place', () => {
        expect(mergeKeys(['a', 'b', 'c'], ['a', 'c'])).toEqual(['a', 'b', 'c']);
        expect(mergeKeys(['a', 'b'], ['c'])).toEqual(['a', 'b', 'c']);
    });
});
