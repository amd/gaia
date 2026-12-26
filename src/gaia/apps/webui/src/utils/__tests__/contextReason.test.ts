// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Why the context panel has no figure, in the chosen language. */

import { describe, expect, it } from 'vitest';
import { stripIsolates } from '../../i18n/registry';
import { tEn, translator } from '../../i18n/useT';
import { contextReason } from '../contextReason';

const NATIVE = "Not available yet: gaiacpp doesn't report what fills its context.";
const FAILED = "GAIA couldn't measure this chat's context: tokenizer exploded";

describe('contextReason', () => {
    it('translates a failed measurement and keeps its detail, in English, Arabic and German', () => {
        const unavailable = { reason: FAILED, code: 'measurement_failed', detail: 'tokenizer exploded' };
        expect(contextReason(tEn, unavailable)).toBe(FAILED);
        expect(stripIsolates(contextReason(translator('ar'), unavailable)))
            .toContain('تعذّر على GAIA قياس سياق هذه المحادثة: tokenizer exploded');
        expect(contextReason(translator('de'), unavailable))
            .toBe('GAIA konnte den Kontext dieses Chats nicht messen: tokenizer exploded');
    });

    it('keeps the detail from the reason when the backend sent no detail field', () => {
        expect(contextReason(tEn, { reason: FAILED, code: 'measurement_failed' })).toBe(FAILED);
        expect(contextReason(tEn, { reason: 'tokenizer exploded', code: 'measurement_failed' }))
            .toBe(FAILED);
    });

    it('translates the not-reported case through the native unavailable note', () => {
        expect(contextReason(tEn, { reason: 'No context usage measurement was available for this turn.', code: 'not_reported' }))
            .toBe("No context usage measurement was available for this turn.");
        expect(stripIsolates(contextReason(translator('ar'), { reason: 'No context usage measurement was available for this turn.', code: 'not_reported' })))
            .toContain('لم يتوفّر قياس لاستخدام السياق في هذا الدور.');
    });

    it('keeps the could-not-measure wording for a failed measurement with no detail', () => {
        expect(contextReason(tEn, { reason: "GAIA couldn't measure this chat's context: ", code: 'measurement_failed' }))
            .toBe("GAIA couldn't measure this chat's context.");
        expect(stripIsolates(contextReason(translator('ar'), { reason: '', code: 'measurement_failed' })))
            .toContain('تعذّر على GAIA قياس سياق هذه المحادثة.');
    });

    it('shows the backend sentence as sent in English for a code it does not know', () => {
        const unavailable = { reason: 'A future framing sentence from the backend.', code: 'some_future_code' };
        expect(stripIsolates(contextReason(tEn, unavailable))).toBe(unavailable.reason);
        const arabic = stripIsolates(contextReason(translator('ar'), unavailable));
        expect(arabic).toContain('لم يُقاس سياق هذه المحادثة بعد.');
        expect(arabic).not.toContain('A future framing sentence');
        expect(arabic).not.toContain('تعذّر على GAIA قياس سياق هذه المحادثة');
    });

    it('shows a reworded known code as sent in English and as a neutral note in Arabic', () => {
        const unavailable = { reason: 'Measured once GAIA has answered, reworded.', code: 'not_answered_yet' };
        expect(stripIsolates(contextReason(tEn, unavailable))).toBe(unavailable.reason);
        const arabic = stripIsolates(contextReason(translator('ar'), unavailable));
        expect(arabic).toContain('لم يُقاس سياق هذه المحادثة بعد.');
        expect(arabic).not.toContain('reworded');
        expect(arabic).not.toContain('تعذّر على GAIA قياس سياق هذه المحادثة');
    });

    it('still translates a known code whose English matches the backend', () => {
        const unavailable = { reason: 'Measured once GAIA has answered in this chat.', code: 'not_answered_yet' };
        expect(stripIsolates(contextReason(translator('ar'), unavailable)))
            .toContain('سيُقاس بعد أن يجيب GAIA في هذه المحادثة.');
    });

    it('shows a reason with no code as sent, apart from the native case', () => {
        expect(contextReason(tEn, { reason: NATIVE }))
            .toBe("No context usage measurement was available for this turn.");
        expect(contextReason(translator('ar'), { reason: 'tokenizer exploded' })).toBe('tokenizer exploded');
    });
});
