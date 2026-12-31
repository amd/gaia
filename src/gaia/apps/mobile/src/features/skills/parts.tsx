// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import { View } from 'react-native';

import type { AddedSkill } from '@webui/types/api.gen';

import { useT } from '@/i18n/useT';
import { Button, HScroll, Sheet, Stack, StatusDot, Surface, Text } from '@/ui';

import { statusLook } from './skillText';

export function SkillStatusMark({ status }: { status: AddedSkill['status'] }) {
    const t = useT();
    const { label, tone } = statusLook(status);
    return <StatusDot tone={tone} label={t(label)} showLabel solid />;
}

/** Commands exactly as they run: left to right, a long line scrolling sideways. */
export function Commands({ lines, testID }: { lines: string[]; testID?: string }) {
    return (
        <Surface tone="recessed" radius="sm" padding="sm" border>
            <HScroll dir="ltr" hint testID={testID}>
                <View style={{ minWidth: '100%', direction: 'ltr' }}>
                    {lines.map((line, i) => (
                        <Text key={i} role="caption" mono dir="ltr" selectable>
                            {line}
                        </Text>
                    ))}
                </View>
            </HScroll>
        </Surface>
    );
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
    return (
        <Stack gap="sm">
            <Text role="ui" weight="semibold" accessibilityRole="header">
                {title}
            </Text>
            {children}
        </Stack>
    );
}

export interface ConfirmSheetProps {
    title: string;
    children?: ReactNode;
    confirmLabel: string;
    cancelLabel: string;
    danger?: boolean;
    busy?: boolean;
    onConfirm(): void;
    onCancel(): void;
}

/** Asks once more before something costly; closing it any way is a no. */
export function ConfirmSheet({ title, children, confirmLabel, cancelLabel, danger, busy, onConfirm, onCancel }: ConfirmSheetProps) {
    return (
        <Sheet
            open
            onClose={onCancel}
            title={title}
            dismissible={!busy}
            footer={
                <Stack gap="sm">
                    <Button label={confirmLabel} variant={danger ? 'danger' : 'primary'} full wrap busy={busy} onPress={onConfirm} testID="confirm-yes" />
                    <Button label={cancelLabel} variant="secondary" full wrap disabled={busy} onPress={onCancel} testID="confirm-no" />
                </Stack>
            }
        >
            <Stack gap="md">{children}</Stack>
        </Sheet>
    );
}
