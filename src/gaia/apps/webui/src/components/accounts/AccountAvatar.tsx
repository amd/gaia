// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { initialOf } from '../../stores/accountStore';

/** An account's avatar: its initial on the colour it picked. Decorative; the name is said beside it. */
export function AccountAvatar({ name, color, size = 24 }: { name: string; color: string; size?: number }) {
    return (
        <span
            className="acct-avatar"
            style={{ background: color, width: size, height: size, fontSize: Math.round(size * 0.5) }}
            aria-hidden="true"
        >
            {initialOf(name)}
        </span>
    );
}
