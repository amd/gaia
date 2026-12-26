// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { motion } from '../tokens/generated';
import { enterFor, exitFor, moveFor, SLIDE_OFFSET, type PresenceKind } from './spec';

const KINDS: PresenceKind[] = ['fade', 'slideUp', 'slideDown', 'height'];

describe('motion specs', () => {
    it('enters at the standard duration and exits at the fast one, with the standard easing', () => {
        for (const kind of KINDS) {
            expect(enterFor(kind, false).duration).toBe(motion.duration.standard);
            expect(exitFor(kind, false).duration).toBe(motion.duration.Fast);
            expect(enterFor(kind, false).easing).toEqual(motion.easing.standard);
            expect(exitFor(kind, false).easing).toEqual(motion.easing.standard);
        }
        expect(exitFor('fade', false).duration).toBeLessThan(enterFor('fade', false).duration);
    });

    it('moves 8 pt for a slide and grows the height for a height kind', () => {
        expect(enterFor('slideUp', false)).toMatchObject({ offset: SLIDE_OFFSET, height: false });
        expect(enterFor('slideDown', false)).toMatchObject({ offset: -SLIDE_OFFSET, height: false });
        expect(exitFor('slideDown', false)).toMatchObject({ offset: -SLIDE_OFFSET });
        expect(enterFor('height', false)).toMatchObject({ offset: 0, height: true });
        expect(exitFor('height', false)).toMatchObject({ height: true });
        expect(enterFor('fade', false)).toMatchObject({ offset: 0, height: false });
    });

    it('is a fast opacity-only cross-fade for every kind under Reduce Motion', () => {
        for (const kind of KINDS) {
            for (const spec of [enterFor(kind, true), exitFor(kind, true)]) {
                expect(spec).toMatchObject({ offset: 0, height: false, duration: motion.duration.Fast });
            }
        }
    });

    it('moves rows at the standard duration, and not at all under Reduce Motion', () => {
        expect(moveFor(false)?.duration).toBe(motion.duration.standard);
        expect(moveFor(true)).toBeNull();
    });
});
