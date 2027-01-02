// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { asksForQuiet, isBackchannel, spokenApproval, yesOrNo } from '../conversationRules.core';

describe('yesOrNo', () => {
    it('reads a yes, a no and neither', () => {
        expect(yesOrNo('yeah go ahead')).toBe(true);
        expect(yesOrNo('no, cancel that')).toBe(false);
        expect(yesOrNo('the weather')).toBeNull();
    });
});

describe('a yes is the whole answer', () => {
    it.each([
        'Yes.', 'Yeah, sure.', 'Okay, go ahead', 'Yes please', 'Do it.', 'Um, yes', 'please, go ahead', 'GAIA, yes', 'um, okay, thanks', 'approve it', 'O.K.', 'Sure thing!', 'of course', 'all right, thanks',
    ])('"%s" allows', (text) => {
        expect(spokenApproval(text, true)).toBe(true);
    });
    it.each([
        'Not okay', "I can't allow that", 'I can\u2019t allow that', 'Cannot approve', 'Not sure', 'Not now', 'not yet', 'Wait', 'okay, hold on', 'Never', 'Yes but not that one', 'sure, what does it do?',
        'is that okay', 'of course not', 'show me that first please', 'please', 'thanks', 'GAIA', 'okay 2', '',
    ])('"%s" is asked again', (text) => {
        expect(spokenApproval(text, true)).toBeNull();
    });
    it.each(['Yes, no', 'No, yes', 'No, okay', 'I said no', 'Okay, stop', 'okay, never mind', 'Please don\u2019t', 'Don\u2019t do it', 'Don\u2018t allow it', 'Don\u02BCt allow it'])('"%s" denies', (text) => {
        expect(spokenApproval(text, true)).toBe(false);
    });
});

describe('a negation is never a yes', () => {
    const YES_WORDS = [
        'yes', 'yeah', 'yep', 'yup', 'sure', 'sure thing', 'of course', 'alright', 'all right', 'ok', 'O.K.', 'okay', 'go ahead', 'do it', 'go for it', 'allow', 'allow it', 'approve', 'approve it',
    ];
    const NEGATIONS = ['not', "don't", 'don\u2019t', "can't", 'can\u2019t', 'cannot', "won't", 'won\u2019t', 'never'];

    it.each(YES_WORDS)('"%s" allows alone, never beside a negation', (yes) => {
        expect(spokenApproval(yes, true)).toBe(true);
        for (const negation of NEGATIONS) {
            for (const text of [`${negation} ${yes}`, `${yes} ${negation}`, `${yes}, ${negation}.`, `I ${negation} ${yes}, please`]) {
                expect(spokenApproval(text, true), text).not.toBe(true);
            }
        }
    });
});

describe('straight and curly apostrophes', () => {
    it.each(["Don't", "Don't do it", "Please don't", "No, don't.", "Yes, don't", "I can't allow that", "I won't approve it", "Yes, that's fine", "Don't answer", "That's all for now", "We're done", "What's the weather?"])('"%s" reads the same either way', (text) => {
        for (const curly of ['\u2018', '\u2019', '\u02BC']) {
            const other = text.replace(/'/g, curly);
            expect(spokenApproval(other, true), other).toBe(spokenApproval(text, true));
            expect(asksForQuiet(other), other).toBe(asksForQuiet(text));
        }
    });
});

describe('asksForQuiet', () => {
    it.each(['Don\u2019t answer', 'That\u2019s all for now', 'We\u2019re done'])('hears "%s" with a curly apostrophe', (text) => {
        expect(asksForQuiet(text)).toBe(true);
    });
});

// What is_refusal in gaia/voice/noise.py passes on without measured sound.
describe('spokenApproval', () => {
    it.each(['No.', 'no', 'Nope', 'No no', 'No, no.', 'Stop.', 'No, stop!', 'Cancel.', "Don't.", 'Don\u2019t.', 'Don\u2018t.', 'Don\u02BCt.', 'No, don\u2019t.', 'Dont', 'Do not.', "No, don't.", 'Deny', 'Never mind.', 'Nevermind'])(
        'reads "%s" as a no at any moment',
        (text) => {
            expect(spokenApproval(text, false)).toBe(false);
            expect(spokenApproval(text, true)).toBe(false);
        },
    );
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
