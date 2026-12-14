// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { checkVoiceSettings, VoiceReplyInvalidError } from '../voiceReply.core';

const GOOD = {
    language: null, asr_model: 'auto', turn_taking: 'hands_free', silence_ms: 500,
    status_updates: true, captions: true, wake_word: true, volume: 100, chime: true,
};

describe('checkVoiceSettings', () => {
    it('passes a full answer, with a null language', () => {
        expect(checkVoiceSettings(GOOD)).toBe(GOOD);
    });

    it('names every missing or out-of-range field', () => {
        const { chime, wake_word, ...rest } = GOOD;
        const err = (() => { try { checkVoiceSettings({ ...rest, volume: 140 }); } catch (e) { return e; } })();
        expect(err).toBeInstanceOf(VoiceReplyInvalidError);
        expect((err as VoiceReplyInvalidError).fields).toEqual(['chime', 'volume', 'wake_word']);
    });
});
