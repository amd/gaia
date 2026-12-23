// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef } from 'react';
import { View, type LayoutChangeEvent } from 'react-native';
import Animated, { Easing, cancelAnimation, useAnimatedStyle, useSharedValue, withTiming } from 'react-native-reanimated';
import type { LucideIcon } from 'lucide-react-native';
import { Row } from '../layout/layout';
import { Swap } from '../motion/Swap';
import { useMotion } from '../motion/useMotion';
import { Text } from '../text/Text';
import { useTheme } from '../theme/ThemeProvider';
import type { Tone } from '../theme/tone';
import { Icon } from './Icon';
import { Pressable } from './Pressable';
import { Spinner } from './Spinner';

export interface ActionButtonProps {
    /** The one word: Send, Queue, Answer or Stop. */
    label: string;
    /** What a screen reader says; defaults to `label`. */
    accessibilityLabel?: string;
    icon: LucideIcon;
    variant?: 'primary' | 'danger';
    busy?: boolean;
    disabled?: boolean;
    /** A narrow screen: a smaller word and tighter padding, so the word never clips. */
    dense?: boolean;
    onPress?: () => void;
    testID?: string;
}

/** The composer's action: an icon and one word in a 44 pt tall rounded rect, as wide as its word needs. The word cross-fades when it changes. */
export function ActionButton({ label, accessibilityLabel, icon, variant = 'primary', busy, disabled, dense, onPress, testID }: ActionButtonProps) {
    const { colors, radius } = useTheme();
    const tone: Tone = variant === 'danger' ? 'danger' : 'onAccent';
    const { reduced, duration, easing } = useMotion();
    const pad = dense ? 10 : 14;
    // The width follows the word: measured from the new content, then eased; none before the first measure.
    const width = useSharedValue(-1);
    const measured = useRef(false);
    const grow = (e: LayoutChangeEvent) => {
        const target = Math.ceil(e.nativeEvent.layout.width) + 2 * pad;
        if (!measured.current || reduced) {
            measured.current = true;
            cancelAnimation(width);
            width.value = target;
            return;
        }
        width.value = withTiming(target, { duration: duration.fast, easing: Easing.bezier(easing[0], easing[1], easing[2], easing[3]) });
    };
    const widthStyle = useAnimatedStyle(() => (width.value < 0 ? { paddingHorizontal: pad } : { width: width.value }));
    return (
        <View style={{ alignSelf: 'flex-start', flexShrink: 0 }}>
            <Pressable
                onPress={busy ? undefined : onPress}
                disabled={disabled}
                accessibilityLabel={accessibilityLabel ?? label}
                aria-busy={!!busy}
                minSize={44}
                shape={{ radius: radius.md, hug: true }}
                testID={testID}
            >
                <Animated.View
                    style={[
                        {
                            minHeight: 44,
                            borderRadius: radius.md,
                            overflow: 'hidden',
                            backgroundColor: variant === 'danger' ? colors.dangerDim : colors.accentFill,
                            alignItems: 'center',
                            justifyContent: 'center',
                        },
                        widthStyle,
                    ]}
                >
                    <Swap keyed={label}>
                        <View onLayout={grow} style={{ flexShrink: 0 }} testID={testID ? `${testID}-content` : undefined}>
                            <Row gap="xs" justify="center">
                                {busy ? <Spinner size="sm" tone={tone} /> : <Icon icon={icon} size="sm" tone={tone} />}
                                <Text role={dense ? 'caption' : 'ui'} weight="medium" tone={tone} numberOfLines={1} compact glossInline>
                                    {label}
                                </Text>
                            </Row>
                        </View>
                    </Swap>
                </Animated.View>
            </Pressable>
        </View>
    );
}
