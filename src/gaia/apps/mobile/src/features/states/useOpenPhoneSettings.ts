// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { Linking } from 'react-native';

import { useT } from '@/i18n/useT';

/** Opens this app's page in the phone's Settings; when that fails, `failure` says where to go by hand. */
export function useOpenPhoneSettings(): { open: () => void; failure: string | undefined } {
    const t = useT();
    const [failed, setFailed] = useState(false);
    const open = () => {
        setFailed(false);
        Linking.openSettings().catch((err: unknown) => {
            console.error("Couldn't open this app's page in the phone's Settings", err);
            setFailed(true);
        });
    };
    return { open, failure: failed ? t('mobileApp.phoneSettings.openFailed') : undefined };
}
