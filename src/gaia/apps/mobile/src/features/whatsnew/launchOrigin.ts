// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Platform } from 'react-native';

/** True when a link opened the app this launch; What's new then waits for the next launch. */
export async function launchedFromOutside(): Promise<boolean> {
    if (Platform.OS === 'web') return false;
    const Linking = await import('expo-linking');
    return (await Linking.getInitialURL()) !== null;
}
