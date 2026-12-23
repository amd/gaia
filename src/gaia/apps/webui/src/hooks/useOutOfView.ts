// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState, type RefObject } from 'react';

/** True while `ref` is scrolled out of view; watched only while `watch` is on. */
export function useOutOfView(ref: RefObject<Element | null>, watch: boolean): boolean {
    const [out, setOut] = useState(false);
    useEffect(() => {
        if (!watch || !ref.current || typeof IntersectionObserver === 'undefined') return;
        const observer = new IntersectionObserver((entries) => setOut(!entries[entries.length - 1].isIntersecting));
        observer.observe(ref.current);
        return () => {
            observer.disconnect();
            setOut(false);
        };
    }, [ref, watch]);
    return out;
}
