// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { isBackchannel, yesOrNo } from '../conversationRules.core';

describe('yesOrNo', () => {
    it('reads a yes, a no and neither', () => {
        expect(yesOrNo('yeah go ahead')).toBe(true);
        expect(yesOrNo('no, cancel that')).toBe(false);
        expect(yesOrNo('the weather')).toBeNull();
    });
});

describe('isBackchannel', () => {
    it('treats short acknowledgments as backchannels', () => {
        expect(isBackchannel('mhm')).toBe(true);
        expect(isBackchannel('yeah ok')).toBe(true);
        expect(isBackchannel('got it')).toBe(true);
    });
    it('never treats a floor word or a long phrase as one', () => {
        expect(isBackchannel('yeah wait')).toBe(false);
        expect(isBackchannel('yeah ok sure right')).toBe(false);
        expect(isBackchannel('')).toBe(false);
    });
});
