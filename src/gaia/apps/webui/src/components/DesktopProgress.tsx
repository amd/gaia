// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { ChevronRight, MousePointer2, PauseCircle } from 'lucide-react';
import './AgentActivity.css';

// Skip intermediate updates instead of queueing stale narrations. Interruptions
// and prompts must replace the current message immediately.
export function DesktopProgress({ label, urgent, open, toggle }: {
    label: string; urgent: boolean; open: boolean; toggle: () => void;
}) {
    const [shown, setShown] = useState(label);
    const since = useRef(Date.now());
    const pendingPrompt = useRef<string | null>(urgent ? label : null);
    useEffect(() => {
        if (label === shown) return;
        const update = () => {
            since.current = Date.now();
            setShown(label);
        };
        if (urgent || shown === pendingPrompt.current) { pendingPrompt.current = urgent ? label : null; update(); return; }
        const timer = window.setTimeout(update, Math.max(0, 2400 - (Date.now() - since.current)));
        return () => window.clearTimeout(timer);
    }, [label, urgent, shown]);
    const Icon = urgent ? PauseCircle : MousePointer2;
    return (
        <button className={`flow-steps-summary desktop-progress${urgent ? ' attention' : ' is-live'}`}
            aria-expanded={open} onClick={toggle}>
            <Icon size={15} aria-hidden="true" />
            <span role="status" aria-atomic="true"><span key={shown}>{shown}</span></span>
            <ChevronRight size={12} className={`flow-tool-chevron ${open ? 'expanded' : ''}`} />
        </button>
    );
}
