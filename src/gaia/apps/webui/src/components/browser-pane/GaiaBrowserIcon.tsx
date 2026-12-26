// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Custom GAIA Browser mark: a crisp browser window frame with GAIA's twin-eye motif inside. */
export function GaiaBrowserIcon({ size = 15, className }: { size?: number; className?: string }) {
    return (
        <svg
            width={size}
            height={size}
            viewBox="0 0 16 16"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            className={className}
            aria-hidden="true"
        >
            <rect
                x="1.25"
                y="2"
                width="13.5"
                height="12"
                rx="2.5"
                stroke="currentColor"
                strokeWidth="1.35"
            />
            <line x1="1.75" y1="5.35" x2="14.25" y2="5.35" stroke="currentColor" strokeWidth="1.1" />
            <circle cx="3.6" cy="3.7" r="0.65" fill="currentColor" />
            <circle cx="5.5" cy="3.7" r="0.65" fill="currentColor" />
            {/* GAIA twin-eye emblem inside the viewport */}
            <rect x="4.5" y="7.8" width="2.4" height="3.2" rx="1.1" fill="var(--accent, currentColor)" />
            <rect x="9.1" y="7.8" width="2.4" height="3.2" rx="1.1" fill="var(--accent, currentColor)" />
        </svg>
    );
}
