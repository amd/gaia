// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { Presence } from './motion';

/** Holds the notification panel just above the bell and the model name, which grows the footer when it wraps. */
export function NotificationPopover({ show, children }: { show: boolean; children: ReactNode }) {
    const [gap, setGap] = useState<number | null>(null);
    useLayoutEffect(() => {
        if (!show) return;
        const bell = document.querySelector('[data-notification-bell]');
        const footer = bell?.closest('.sb-bottom');
        if (!bell || !footer) return;
        const place = () => {
            const tops = [bell, footer.querySelector('.sb-location')].flatMap((el) => (el ? [el.getBoundingClientRect().top] : []));
            setGap(Math.ceil(window.innerHeight - Math.min(...tops)) + 6);
        };
        place();
        const sized = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(place);
        sized?.observe(footer);
        window.addEventListener('resize', place);
        return () => {
            sized?.disconnect();
            window.removeEventListener('resize', place);
        };
    }, [show]);
    return (
        <Presence show={show} kind="slideUp" className="notification-center-popover" style={gap === null ? undefined : { '--bell-gap': `${gap}px` } as CSSProperties}>
            {children}
        </Presence>
    );
}
