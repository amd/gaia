// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { automationDue, automationKind, automationName } from '@webui/utils/automationNote.core';

import type { Message } from '@/api/client.types';
import { useT } from '@/i18n/useT';
import { Card, Stack, Text } from '@/ui';

import { Markdown } from '../markdown/Markdown';

/** What an automation posted in the chat: what it is, when it was due, and what it says. */
export function AutomationBubble({ message, origin }: { message: Message; origin: NonNullable<Message['automation']> }) {
    const t = useT();
    const name = automationName(origin, message.content);
    const head = [automationKind(origin.kind, t), name, message.failed ? t('automation.problem') : ''].filter(Boolean);
    return (
        <Stack paddingX="lg" paddingY="xs">
            <Card>
                <Stack gap="xs">
                    <Text role="label" tone="muted">
                        {[...head, automationDue(origin, t)].join(' · ')}
                    </Text>
                    <Markdown text={message.content} streaming={false} />
                </Stack>
            </Card>
        </Stack>
    );
}
