// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import { View } from 'react-native';
import { Icon } from '../controls/Icon';
import { Pressable } from '../controls/Pressable';
import { Check } from '../icons';
import { Spinner } from '../controls/Spinner';
import { Row } from '../layout/layout';
import { FirstLine } from '../text/FirstLine';
import { useTheme } from '../theme/ThemeProvider';
import { Text } from '../text/Text';

export interface ChoiceOption {
    value: string;
    label: string;
    description?: string;
    /** Shown but not choosable: muted, announced as disabled, and a tap does nothing. */
    disabled?: boolean;
    /** Why it is disabled; takes the place of `description` as the muted second line. */
    reason?: string;
    /** A line under the description, which stays: a warning (why the row is disabled, with the real numbers) or a success (its state). */
    note?: { text: string; tone: 'warning' | 'success' };
    /** Its choice is being applied: a spinner after the label, and the row is announced busy. */
    busy?: boolean;
    /** A control of its own beside the row, outside the row's tap target so a screen reader reaches it separately. */
    accessory?: ReactNode;
    /** Read after the label by a screen reader, never shown. */
    accessibilityHint?: string;
}

type Single = { multiple?: false; value?: string; onChange: (value: string) => void };
type Multiple = { multiple: true; value: string[]; onChange: (value: string[]) => void };
export type ChoiceListProps = { options: ChoiceOption[]; accessibilityLabel?: string; testID?: string } & (Single | Multiple);

// Radio rows pick one; checkbox rows pick several. The mark's shape differs, not just its color.
export function ChoiceList(props: ChoiceListProps) {
    const { colors, radius, space } = useTheme();
    const { options, multiple } = props;
    const picked = (v: string) => (props.multiple ? props.value.includes(v) : props.value === v);
    const toggle = (v: string) => {
        if (options.find((o) => o.value === v)?.disabled) return;
        if (props.multiple) props.onChange(props.value.includes(v) ? props.value.filter((x) => x !== v) : [...props.value, v]);
        else props.onChange(v);
    };
    return (
        <View testID={props.testID} accessibilityLabel={props.accessibilityLabel} accessibilityRole={multiple ? undefined : 'radiogroup'} style={{ gap: space.xs }}>
            {options.map((o) => {
                const on = picked(o.value);
                const off = !!o.disabled;
                const second = off && o.reason ? o.reason : o.description;
                const spoken = [second, o.note?.text].filter(Boolean).join(' ');
                const row = (
                    <Pressable
                        key={o.value}
                        testID={props.testID ? `${props.testID}-option-${o.value}` : undefined}
                        onPress={() => toggle(o.value)}
                        accessibilityRole={multiple ? 'checkbox' : 'radio'}
                        accessibilityLabel={spoken ? `${o.label}. ${spoken}` : o.label}
                        accessibilityHint={o.accessibilityHint}
                        disabled={off}
                        dimmed={false}
                        aria-checked={on}
                        aria-busy={o.busy}
                    >
                        <Row gap="md" align="start">
                            <FirstLine role="ui" inset={space.sm}>
                                <View
                                    style={{
                                        width: 22,
                                        height: 22,
                                        borderWidth: 2,
                                        borderRadius: multiple ? radius.sm : radius.full,
                                        borderColor: on ? colors.accentSolid : colors.border,
                                        opacity: off ? 0.4 : 1,
                                        backgroundColor: on && multiple ? colors.accentSolid : 'transparent',
                                        alignItems: 'center',
                                        justifyContent: 'center',
                                    }}
                                >
                                    {on && multiple ? <Icon icon={Check} size="sm" tone="inverse" /> : null}
                                    {on && !multiple ? <View style={{ width: 10, height: 10, borderRadius: 5, backgroundColor: colors.accentSolid }} /> : null}
                                </View>
                            </FirstLine>
                            <View style={{ flex: 1, minWidth: 0, paddingVertical: space.sm }}>
                                {o.busy ? (
                                    <Row gap="sm">
                                        <View testID={props.testID ? `${props.testID}-option-${o.value}-label` : undefined} style={{ flexShrink: 1, minWidth: 0 }}>
                                            <Text role="ui" tone={off ? 'muted' : undefined} weight={on ? 'semibold' : 'regular'}>
                                                {o.label}
                                            </Text>
                                        </View>
                                        <Spinner size="sm" />
                                    </Row>
                                ) : (
                                    <Text role="ui" tone={off ? 'muted' : undefined} weight={on ? 'semibold' : 'regular'}>
                                        {o.label}
                                    </Text>
                                )}
                                {second ? (
                                    <Text role="caption" tone="muted">
                                        {second}
                                    </Text>
                                ) : null}
                                {o.note ? (
                                    <Text role="caption" tone={o.note.tone} testID={props.testID ? `${props.testID}-option-${o.value}-note` : undefined}>
                                        {o.note.text}
                                    </Text>
                                ) : null}
                            </View>
                        </Row>
                    </Pressable>
                );
                if (!o.accessory) return row;
                return (
                    <Row key={o.value} gap="sm" stack>
                        <View style={{ flexGrow: 1, flexShrink: 1, minWidth: 0 }}>{row}</View>
                        {o.accessory}
                    </Row>
                );
            })}
        </View>
    );
}
