// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { GaiaEyes } from '../GaiaEyes';
import { StartEyes } from '../StartEyes';
import { endingMood } from '../../utils/gaiaEyes';

const eyes = () => document.querySelector<HTMLElement>('.start-eyes .gaia-eyes')!;
let reduced = false;

beforeEach(() => {
    reduced = false;
    vi.useFakeTimers();
    vi.stubGlobal('matchMedia', () => ({ matches: reduced, addEventListener() {}, removeEventListener() {} }));
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});
const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });

describe("the start screen's eyes", () => {
    it('greet once, then rest', () => {
        render(<StartEyes text="" />);
        expect(eyes().dataset.eyes).toBe('happy');
        expect(eyes().dataset.playing).toBe('');
        wait(4000);
        expect(eyes().dataset.eyes).toBe('happy');
        expect(eyes().dataset.playing).toBeUndefined();
    });

    it('read along while you type, and rest soon after, without greeting again', () => {
        const { rerender } = render(<StartEyes text="" />);
        wait(4000);
        rerender(<StartEyes text="Pl" />);
        expect(eyes().dataset.eyes).toBe('read');
        wait(1000);
        rerender(<StartEyes text="Plan" />);
        wait(1000);
        expect(eyes().dataset.eyes).toBe('read');
        wait(600);
        expect(eyes().dataset.eyes).toBe('happy');
        wait(100);
        expect(eyes().dataset.playing).toBeUndefined();
    });

    it('do not read a draft that was already there, or an emptied box', () => {
        const { rerender } = render(<StartEyes text="A saved draft" />);
        expect(eyes().dataset.eyes).toBe('happy');
        rerender(<StartEyes text="" />);
        expect(eyes().dataset.eyes).toBe('happy');
    });

    it('step aside when another pair appears', () => {
        render(<><StartEyes text="" /></>);
        render(<GaiaEyes phase="think" />);
        expect(document.querySelectorAll('.gaia-eyes:not([data-offstage])')).toHaveLength(1);
        expect(eyes().dataset.offstage).toBe('');
    });

    it('hold still under reduced motion', () => {
        reduced = true;
        const { rerender } = render(<StartEyes text="" />);
        expect(eyes().dataset.playing).toBeUndefined();
        rerender(<StartEyes text="Plan" />);
        expect(eyes().dataset.playing).toBeUndefined();
    });
});

describe('how a reply ends', () => {
    const plain = 'The report is in your folder.';
    it('thanks you for waiting on a long job, once it says nothing stronger itself', () => {
        expect(endingMood(plain, 90_000)).toBe('love');
        expect(endingMood(plain, 20_000)).toBeNull();
        expect(endingMood("I'm sorry, I could not finish the report.", 90_000)).not.toBe('love');
        expect(endingMood('Done. Which folder should it go in?', 90_000)).toBe('curious');
    });
});
