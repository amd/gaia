// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import { View } from 'react-native';

import { useAccessibilityText } from '../theme/a11y';
import { Row, Stack } from './layout';

export interface LabelValueRowProps {
    label: ReactNode;
    value: ReactNode;
    testID?: string;
    valueTestID?: string;
}

/** A label with its value at the end of its line, wrapping to its own line when it doesn't fit; at accessibility text sizes every pair stacks, the value leading-aligned under its label. */
export function LabelValueRow({ label, value, testID, valueTestID }: LabelValueRowProps) {
    const stacked = useAccessibilityText();
    if (stacked) {
        return (
            <Stack gap="xs" testID={testID}>
                <View style={{ flexShrink: 0 }}>{label}</View>
                <View testID={valueTestID}>{value}</View>
            </Stack>
        );
    }
    return (
        <Row gap="sm" align="start" wrap testID={testID}>
            <View style={{ flexShrink: 0 }}>{label}</View>
            <View style={{ flexShrink: 0, maxWidth: '100%', marginStart: 'auto' }} testID={valueTestID}>{value}</View>
        </Row>
    );
}
