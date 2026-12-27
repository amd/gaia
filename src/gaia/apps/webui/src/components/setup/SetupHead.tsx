// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import type { EyesMood, EyesPhase } from '../../utils/gaiaEyes';
import { GaiaEyes } from '../GaiaEyes';

/** GAIA's eyes at the top of a screen: a phase plays on, a mood plays once and stays. */
export type HeadEyes = { phase: EyesPhase } | { mood: EyesMood };

export function BigEyes({ eyes }: { eyes: HeadEyes }) {
    const mood = 'mood' in eyes ? eyes.mood : null;
    return (
        <span className={`setup-eyes step-glyph${mood ? '' : ' is-live'}`} aria-hidden="true">
            <GaiaEyes
                key={mood ?? 'phase'}
                phase={'phase' in eyes ? eyes.phase : 'wait'}
                reaction={mood ? { mood, key: `setup-${mood}` } : null}
                holdReaction={!!mood}
            />
        </span>
    );
}

/** The top of every setup screen: GAIA's eyes, one plain sentence, and a short line under it. */
export function SetupHead({ stage, title, eyes, children }: { stage: string; title: string; eyes: HeadEyes; children?: ReactNode }) {
    return (
        <header className="setup-head">
            <BigEyes eyes={eyes} />
            {/* Focused when the step changes, so a screen reader announces it. */}
            <h1 id="setup-title" className="setup-title" data-stage={stage} tabIndex={-1}>{title}</h1>
            {children}
        </header>
    );
}
