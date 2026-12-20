// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';
import { playChime } from '../chatAlerts';

type Note = { freq: number; start: number; stop: number; to: unknown };

/** A Web Audio stand-in that records the notes played and whether the context was closed. */
function fakeAudio() {
    const notes: Note[] = [];
    const destination = {};
    const close = vi.fn();
    class Ctx {
        currentTime = 10;
        destination = destination;
        close = close;
        createOscillator() {
            const note: Note = { freq: 0, start: -1, stop: -1, to: null };
            notes.push(note);
            return {
                frequency: { set value(v: number) { note.freq = v; } },
                connect: (gain: { connect: (d: unknown) => void }) => gain,
                start: (at: number) => { note.start = at; },
                stop: (at: number) => { note.stop = at; },
            };
        }
        createGain() {
            return {
                gain: { setValueAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() },
                connect: (to: unknown) => { notes[notes.length - 1].to = to; },
            };
        }
    }
    return { Ctx, notes, close, destination };
}

describe('playChime', () => {
    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
    });

    it('plays two rising notes one after the other, then releases the audio device', () => {
        vi.useFakeTimers();
        const audio = fakeAudio();
        vi.stubGlobal('AudioContext', audio.Ctx);
        playChime();
        expect(audio.notes.map((n) => n.freq)).toEqual([660, 880]);
        expect(audio.notes[1].start).toBeGreaterThan(audio.notes[0].start);
        expect(audio.notes.every((n) => n.stop > n.start && n.to === audio.destination)).toBe(true);
        expect(audio.close).not.toHaveBeenCalled();
        vi.advanceTimersByTime(600);
        expect(audio.close).toHaveBeenCalledTimes(1);
    });

    it('uses the prefixed audio context where that is all the browser has', () => {
        vi.useFakeTimers();
        const audio = fakeAudio();
        vi.stubGlobal('AudioContext', undefined);
        vi.stubGlobal('webkitAudioContext', audio.Ctx);
        playChime();
        expect(audio.notes).toHaveLength(2);
    });

    it('says so when the browser cannot play sound, so the caller can report it', () => {
        vi.stubGlobal('AudioContext', undefined);
        vi.stubGlobal('webkitAudioContext', undefined);
        expect(() => playChime()).toThrow('This browser has no Web Audio');
    });
});
