// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { View } from 'react-native';

import { Presence, Text } from '@/ui';

/** The line under a field that says what to type; it fades in and out like the fields' own errors. */
export function FieldLine({ message }: { message: string | undefined }) {
    return (
        <Presence show={!!message} kind="height">
            <View accessibilityLiveRegion="polite">
                <Text role="caption" tone="danger">
                    {message}
                </Text>
            </View>
        </Presence>
    );
}
