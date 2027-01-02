// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A folded map with four stops, printed in the same inks as the starters. */
export function TourMap() {
    return (
        <svg className="tour-map" aria-hidden="true" viewBox="0 0 158 94" fill="var(--print-pine)">
            <path opacity=".17" d="m8 76 48-3 43 11 48-6-42 14-51-11-32 4Z" />
            <g transform="rotate(-5 80 47)">
                <path fill="var(--print-ivory)" d="m14 23 46-13 42 12 38-12v61l-38 12-42-12-46 13Z" />
                <path fill="var(--print-sage)" d="m14 23 46-13 42 12 38-12v24l-33 13-25-11-35 10-33-8Z" />
                <path fill="var(--print-sun)" d="m19 69 32-14 9 6 30-7 12 12 35-13v14l-35 12-42-13-41 12Z" />
                <path d="m60 10 42 12v61L60 71Z" opacity=".12" />
                <path d="m26 61 22-34 24 16 20 20 13-15 16-15" fill="none" stroke="var(--print-pine)"
                    strokeWidth="2" strokeDasharray="2 5" strokeLinecap="round" />
                <circle cx="26" cy="61" r="4" /><circle cx="48" cy="27" r="4" /><circle cx="92" cy="63" r="4" />
                <g className="tour-map-pin">
                    <path fill="var(--print-clay)" d="M121 37c-4-6-13-13-13-21a13 13 0 0 1 26 0c0 8-9 15-13 21Z" />
                    <circle fill="var(--print-ivory)" cx="121" cy="16" r="5" />
                </g>
                <path d="M22 41h12l-6-13Zm12 3h9l-4-10Zm39-13h12l-6-12Z" />
            </g>
        </svg>
    );
}
