// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState, type ReactNode } from 'react';
import { View } from 'react-native';
import { Icon } from '../controls/Icon';
import { Pressable } from '../controls/Pressable';
import { Check } from '../icons';
import { Row } from '../layout/layout';
import { Presence } from '../motion/Presence';
import { FirstLine } from '../text/FirstLine';
import { useTheme } from '../theme/ThemeProvider';
import { Text } from '../text/Text';
import type { Tone } from '../theme/tone';

export interface ListRowProps {
    title: string;
    subtitle?: string;
    /** `danger` for a failed state such as "1 not sent". */
    subtitleTone?: Tone;
    /** A status word (a colored line) between the title and the subtitle. */
    statusLine?: ReactNode;
    /** A third caption line under the subtitle. */
    detail?: string;
    detailTone?: Tone;
    leading?: ReactNode;
    trailing?: ReactNode;
    onPress?: () => void;
    onLongPress?: () => void;
    selected?: boolean;
    /** Draws the accent focus ring; only for focus that came from a hardware keyboard, never a touch. */
    keyboardFocus?: boolean;
    /** A choice row: `false` keeps the check's column empty so labels line up, `true` draws the check. Leave unset for any other row. */
    checked?: boolean;
    titleLines?: number;
    /** For long user content (a chat title): the lines it keeps at large sizes, where other titles show in full. */
    titleLargeLines?: number;
    /** Where a clipped title loses its characters: `middle` keeps a file's extension visible. */
    titleEllipsize?: 'tail' | 'middle';
    /** Where the title stops growing with the person's text size: for navigation labels. */
    titleMaxScale?: number;
    /** Let a long subtitle wrap to this many lines instead of truncating. */
    subtitleLines?: number;
    /** Semibold title, e.g. an unread chat. */
    emphasized?: boolean;
    accessibilityLabel?: string;
    testID?: string;
}

const MIN_HEIGHT = 48;

/** Reports the pressable's pressed look up to the row, so the highlight covers the trailing control too. */
function PressMirror({ highlight, onChange }: { highlight: boolean; onChange: (held: boolean) => void }) {
    useEffect(() => {
        onChange(highlight);
        return () => onChange(false);
    }, [highlight, onChange]);
    return null;
}

export function ListRow({
    title,
    subtitle,
    subtitleTone = 'muted',
    statusLine,
    detail,
    detailTone = 'muted',
    leading,
    trailing,
    onPress,
    onLongPress,
    selected,
    keyboardFocus,
    checked,
    titleLines = 1,
    titleLargeLines,
    titleEllipsize,
    titleMaxScale,
    subtitleLines = 1,
    emphasized,
    accessibilityLabel,
    testID,
}: ListRowProps) {
    const { colors, space } = useTheme();
    const [held, setHeld] = useState(false);
    // The whole row height stays tappable: the pressable grows to the trailing control's height.
    const [trailingHeight, setTrailingHeight] = useState(0);
    const [contentHeight, setContentHeight] = useState(0);
    const pressable = !!onPress || !!onLongPress;
    const split = pressable && !!trailing;
    const content = (
        <Row gap="md" align="start">
            {checked !== undefined ? (
                <FirstLine role="ui" maxScale={titleMaxScale}>
                    <View testID="list-row-check" style={{ width: 16 }}>
                        {checked ? (
                            <View testID="list-row-check-mark">
                                <Icon icon={Check} size="sm" tone="accent" />
                            </View>
                        ) : null}
                    </View>
                </FirstLine>
            ) : leading ? (
                <FirstLine role="ui" maxScale={titleMaxScale}>{leading}</FirstLine>
            ) : null}
            {/* A row that isn't pressable keeps its label on the text block, so a trailing control stays a stop of its own. */}
            <View
                style={{ flex: 1, minWidth: 0 }}
                {...(!pressable && accessibilityLabel ? { accessible: true, accessibilityLabel } : null)}
            >
                <Text role="ui" weight={selected || emphasized ? 'semibold' : 'medium'} numberOfLines={titleLines} largeLines={titleLargeLines} ellipsize={titleEllipsize} maxScale={titleMaxScale}>
                    {title}
                </Text>
                {statusLine ? <Presence kind="height" show>{statusLine}</Presence> : null}
                {subtitle ? (
                    <Text role="caption" tone={subtitleTone} numberOfLines={subtitleLines}>
                        {subtitle}
                    </Text>
                ) : null}
                {detail ? (
                    <Text role="caption" tone={detailTone}>
                        {detail}
                    </Text>
                ) : null}
            </View>
            {trailing && !split ? <View style={{ flexShrink: 0 }}><FirstLine role="ui" maxScale={titleMaxScale}>{trailing}</FirstLine></View> : null}
        </Row>
    );
    // A split row's content is centered in the surface, so the trailing control drops by the same slack to meet its first line.
    const rowHeight = Math.max(MIN_HEIGHT, trailingHeight + 2 * space.sm);
    const slack = contentHeight > 0 ? Math.max(0, (rowHeight - 2 * space.sm - contentHeight) / 2) : 0;
    const surface = {
        minHeight: MIN_HEIGHT,
        paddingHorizontal: space.lg,
        paddingVertical: space.sm,
        backgroundColor: selected ? colors.bgActive : 'transparent',
        justifyContent: 'center',
    } as const;
    const body = <View style={surface}>{content}</View>;
    // Inset, since rows run edge to edge: a ring outside them would fall off the screen.
    const ring = keyboardFocus ? (
        <View
            pointerEvents="none"
            testID="list-row-focus-ring"
            style={{ position: 'absolute', top: 2, bottom: 2, start: 2, end: 2, borderWidth: 2, borderColor: colors.accent }}
        />
    ) : null;
    if (split) {
        // On iOS an accessible element hides its children, so the trailing control sits beside the pressable, not in it.
        return (
            <View
                style={{
                    flexDirection: 'row',
                    alignItems: 'stretch',
                    paddingEnd: space.lg,
                    gap: space.md,
                    backgroundColor: selected ? colors.bgActive : 'transparent',
                }}
            >
                <View style={{ flex: 1, minWidth: 0, justifyContent: 'center' }}>
                    <Pressable
                        onPress={onPress}
                        onLongPress={onLongPress}
                        accessibilityLabel={accessibilityLabel}
                        aria-selected={!!selected}
                        minSize={48}
                        testID={testID}
                    >
                        {({ highlight }) => (
                            <>
                                <PressMirror highlight={highlight} onChange={setHeld} />
                                <View style={{ ...surface, minHeight: rowHeight, backgroundColor: 'transparent', paddingEnd: 0 }}>
                                    <View onLayout={(e) => setContentHeight(e.nativeEvent.layout.height)}>{content}</View>
                                </View>
                            </>
                        )}
                    </Pressable>
                </View>
                <View
                    style={{ flexShrink: 0, paddingTop: space.sm + slack, paddingBottom: space.sm, alignSelf: 'flex-start', opacity: held ? 0.72 : 1 }}
                >
                    <View onLayout={(e) => setTrailingHeight(e.nativeEvent.layout.height)}>
                        <FirstLine role="ui" maxScale={titleMaxScale}>{trailing}</FirstLine>
                    </View>
                </View>
                {ring}
            </View>
        );
    }
    if (!onPress && !onLongPress) return <View testID={testID}>{body}{ring}</View>;
    return (
        <Pressable
            onPress={onPress}
            onLongPress={onLongPress}
            accessibilityLabel={accessibilityLabel}
            aria-selected={!!selected}
            minSize={48}
            testID={testID}
        >
            {body}
            {ring}
        </Pressable>
    );
}
