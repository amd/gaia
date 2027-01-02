// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect } from 'react';
import { View } from 'react-native';
import Animated, { useAnimatedStyle, useReducedMotion, useSharedValue, withTiming } from 'react-native-reanimated';
import { useDirection } from '@/i18n/useT';
import { physicalAlign } from '../text/direction';
import { Pressable } from '../controls/Pressable';
import { Row } from '../layout/layout';
import { FirstLine } from '../text/FirstLine';
import { useTheme } from '../theme/ThemeProvider';
import { Text } from '../text/Text';
import { motion } from '../tokens/generated';

export interface SwitchProps {
    value: boolean;
    onValueChange: (value: boolean) => void;
    label: string;
    description?: string;
    disabled?: boolean;
    /** Put the description under the title-and-switch row, full width. */
    descriptionBelow?: boolean;
    /** Read by screen readers after the label; for a switch that can't be changed here, why. */
    accessibilityHint?: string;
    /** With `disabled`: dims only the switch, so its title and description stay readable. */
    dimSwitchOnly?: boolean;
    testID?: string;
}

const TRACK_W = 48;
const TRACK_H = 28;
const KNOB = 20;
const INSET = (TRACK_H - KNOB) / 2;
const TRAVEL = TRACK_W - KNOB - INSET * 2;

// The whole row is the touch target; the knob slides toward the end edge when on.
export function Switch({ value, onValueChange, label, description, disabled, descriptionBelow, accessibilityHint, dimSwitchOnly, testID }: SwitchProps) {
    const { colors, radius, space } = useTheme();
    const rtl = useDirection() === 'rtl';
    const restSide = physicalAlign(rtl);
    const reduced = useReducedMotion();
    const progress = useSharedValue(value ? 1 : 0);

    useEffect(() => {
        const to = value ? 1 : 0;
        progress.value = reduced ? to : withTiming(to, { duration: motion.duration.Fast });
    }, [value, reduced, progress]);

    const knobStyle = useAnimatedStyle(() => {
        const x = progress.value * TRAVEL;
        return { transform: [{ translateX: rtl ? -x : x }] };
    });

    return (
        <Pressable
            onPress={() => onValueChange(!value)}
            disabled={disabled}
            dimmed={dimSwitchOnly ? false : disabled}
            accessibilityHint={accessibilityHint}
            accessibilityRole="switch"
            accessibilityLabel={description ? `${label}. ${description}` : label}
            aria-checked={value}
            testID={testID}
        >
            <Row gap="md" align="start">
                <View style={{ flex: 1, minWidth: 0, paddingVertical: space.sm }}>
                    <Text role="ui" weight="medium">
                        {label}
                    </Text>
                    {description && !descriptionBelow ? (
                        <Text role="caption" tone="muted">
                            {description}
                        </Text>
                    ) : null}
                </View>
                <FirstLine role="ui" inset={space.sm} markHeight={TRACK_H}>
                    <View
                        style={{
                            width: TRACK_W,
                            height: TRACK_H,
                            borderRadius: radius.full,
                            backgroundColor: value ? colors.accentSolid : colors.borderControl,
                            opacity: dimSwitchOnly && disabled ? 0.45 : 1,
                        }}
                    >
                        <Animated.View
                            style={[
                                { position: 'absolute', top: INSET, [restSide]: INSET, width: KNOB, height: KNOB, borderRadius: radius.full, backgroundColor: colors.switchKnob,
                                    shadowColor: '#000',
                                    shadowOpacity: 0.2,
                                    shadowRadius: 1,
                                    shadowOffset: { width: 0, height: 1 },
                                    elevation: 1,
                                },
                                knobStyle,
                            ]}
                        />
                    </View>
                </FirstLine>
            </Row>
            {description && descriptionBelow ? (
                <Text role="caption" tone="muted">
                    {description}
                </Text>
            ) : null}
        </Pressable>
    );
}
