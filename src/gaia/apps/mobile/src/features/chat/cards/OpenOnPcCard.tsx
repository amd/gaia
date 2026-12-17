// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { isAudioPayload, isImagePayload } from '@webui/utils/renderCards.core';

import { useT } from '@/i18n/useT';
import { Stack, Surface, Text } from '@/ui';

function OpenOnPc({ message, caption }: { message: string; caption?: string }) {
    return (
        <Surface tone="card" radius="md" border padding="md" testID="card-open-on-pc">
            <Stack gap="xs">
                {caption ? (
                    <Text role="label" weight="medium" dir="auto">
                        {caption}
                    </Text>
                ) : null}
                <Text role="label" tone="secondary">
                    {message}
                </Text>
            </Stack>
        </Surface>
    );
}

export function ImageOnPcCard({ data }: { data: unknown }) {
    const t = useT();
    return <OpenOnPc message={t('mobileApp.render.imageOnPc')} caption={isImagePayload(data) ? data.caption : undefined} />;
}

export function AudioOnPcCard({ data }: { data: unknown }) {
    const t = useT();
    return <OpenOnPc message={t('mobileApp.render.audioOnPc')} caption={isAudioPayload(data) ? data.caption : undefined} />;
}
