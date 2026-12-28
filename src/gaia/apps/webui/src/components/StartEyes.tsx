// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { GaiaEyes, type EyesReaction } from './GaiaEyes';

/** How long after the last key the eyes keep reading. */
const READS_FOR_MS = 1500;

/**
 * GAIA's eyes on the start screen, three times their usual size: they greet once,
 * rest, and read along while `text` changes.
 */
export function StartEyes({ text }: { text: string }) {
    const [greeting] = useState<EyesReaction>(() => ({ mood: 'happy', key: `start|${Date.now()}` }));
    const [reading, setReading] = useState(false);
    const seen = useRef(text);
    useEffect(() => {
        if (text === seen.current) return;
        seen.current = text;
        setReading(text !== '');
        const timer = window.setTimeout(() => setReading(false), READS_FOR_MS);
        return () => window.clearTimeout(timer);
    }, [text]);
    return (
        <span className="start-eyes" aria-hidden="true">
            <GaiaEyes phase="read" reaction={reading ? null : greeting} holdReaction />
        </span>
    );
}
