// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * What a guest may not change stays on screen, unavailable, with the reason
 * (#10108): "Your administrator turned this off", or "Only the administrator
 * can change this" for the PC's own settings. Never hidden without a reason.
 */

import type { ReactNode } from 'react';
import { ShieldOff } from 'lucide-react';
import { useAllowed, useIsAdmin } from '../../stores/accountStore';
import { useT } from '../../i18n/useT';
import type { RestrictionKey } from '../../types/accounts';

function Held({ held, reason, children }: { held: boolean; reason: string; children: ReactNode }) {
    if (!held) return <>{children}</>;
    return (
        <>
            <p className="acct-held-note" role="note"><ShieldOff size={13} aria-hidden="true" /> {reason}</p>
            <fieldset className="acct-held" disabled>{children}</fieldset>
        </>
    );
}

/** *children*, unavailable when the administrator turned *restriction* off for this account. */
export function RestrictedArea({ restriction, children }: { restriction: RestrictionKey; children: ReactNode }) {
    const t = useT();
    return <Held held={!useAllowed(restriction)} reason={t('accounts.restricted')}>{children}</Held>;
}

/** *children*, unavailable to a guest: the PC's own settings are the administrator's. */
export function AdminArea({ children }: { children: ReactNode }) {
    const t = useT();
    return <Held held={!useIsAdmin()} reason={t('accounts.adminOnly')}>{children}</Held>;
}
