// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ComponentType } from 'react';

import type { RenderCardData } from '@webui/types';

import { APP_HELP_RENDER } from '@webui/utils/appHelp';
import { CONNECT_ACCOUNT_RENDER } from '@webui/utils/connectAccountCard.core';

import { Stack } from '@/ui';

import { CardErrorBoundary } from './CardErrorBoundary';
import { CalculatorCard } from './CalculatorCard';
import { DiffCard } from './DiffCard';
import { GuideCard } from './GuideCard';
import { KeyValueCard } from './KeyValueCard';
import { ListCard } from './ListCard';
import { AudioOnPcCard, ImageOnPcCard } from './OpenOnPcCard';
import { TableCard } from './TableCard';
import { UnsupportedCard } from './UnsupportedCard';

/** The `tool_result.render` keys the phone draws; any other key shows the unsupported card. */
const CARD_REGISTRY: Record<string, ComponentType<{ data: unknown }>> = {
    audio: AudioOnPcCard,
    calculator: CalculatorCard,
    diff: DiffCard,
    guide: GuideCard,
    image: ImageOnPcCard,
    key_value: KeyValueCard,
    list: ListCard,
    table: TableCard,
};

export function RenderCard({ render, data }: RenderCardData) {
    const Card = CARD_REGISTRY[render];
    if (!Card) return <UnsupportedCard variant="unknown" render={render} data={data} />;
    return (
        <CardErrorBoundary>
            <Card data={data} />
        </CardErrorBoundary>
    );
}

/** The cards of an answer, drawn above its text. */
export function AnswerCards({ cards }: { cards: readonly RenderCardData[] | undefined }) {
    // App-help and Connect cards are controls for the desktop app; the answer's text says the rest.
    const shown = cards?.filter((card) => card.render !== APP_HELP_RENDER && card.render !== CONNECT_ACCOUNT_RENDER) ?? [];
    if (shown.length === 0) return null;
    return (
        <Stack gap="sm" paddingY="xs" testID="answer-cards">
            {shown.map((card, i) => (
                <RenderCard key={i} render={card.render} data={card.data} />
            ))}
        </Stack>
    );
}
