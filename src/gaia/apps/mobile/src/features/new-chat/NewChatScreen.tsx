// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { bracketParts } from '@webui/i18n/registry';
import { useCallback, useEffect, useRef, useState } from 'react';

import { useCreateSession, useSystemStatus } from '@/data';
import { Composer, useComposerQueue } from '@/features/composer';
import { QueuedMessages } from '@/features/composer/QueuedMessages';
import { ScreenHeader } from '@/features/nav/ScreenHeader';
import { useT } from '@/i18n/useT';
import { useLastChatStore } from '@/state/lastChat';
import { useNewChatPromptStore } from '@/state/newChatPrompt';
import { useRouteNoticeStore } from '@/state/routeNotice';
import { IconButton, Notice, ProgressLine, Row, Screen, Stack, Surface, Text } from '@/ui';
import { DotGrid } from '@/ui/controls/DotGrid';
import { X } from '@/ui/icons';

import { greetingKey } from './greeting';
import { setupError } from './setupFailed';
import { showWarmUp, startingReason } from './starting';
import { TryChips } from './TryChips';
import { withExample } from './tryExamples';
import { useFirstSend } from './useNewChat';
import { shortModelName, warmUpLine, warmUpProgress } from './warmUp';

export interface NewChatScreenProps {
    // Opens the chat once its first message is under way.
    onOpen: (sessionId: string) => void;
    initialText?: string;
    /** Puts the prompt another screen left for a new chat into the box. */
    takesPrompt?: boolean;
}

export function NewChatScreen({ onOpen, initialText = '', takesPrompt = true }: NewChatScreenProps) {
    const t = useT();
    const status = useSystemStatus().data;
    const createSession = useCreateSession();
    const queue = useComposerQueue(null);
    const { state, setText, submit } = useFirstSend(
        {
            createSession: () => createSession.mutateAsync({}),
            deliver: queue.deliver,
            flush: queue.flush,
            queueHeld: queue.queueHeld,
            takeHeld: () => queue.takeHeld().map((item) => item.text),
        },
        initialText,
    );
    const routeNotice = useRouteNoticeStore((s) => s.notice);
    const dismissRouteNotice = useRouteNoticeStore((s) => s.dismiss);

    // A message sent while GAIA is still starting waits here, then goes out on its own.
    const starting = startingReason(status, t) !== null;
    const [held, setHeld] = useState<{ text: string } | null>(null);
    const sentHeld = useRef<{ text: string } | null>(null);
    const heldOpening = starting ? (held?.text ?? null) : null;
    const send = useCallback(
        (message: string) => {
            if (starting) setHeld({ text: message });
            else void submit(message, queue.hold);
        },
        [starting, submit, queue.hold],
    );
    useEffect(() => {
        if (starting || held === null || sentHeld.current === held) return;
        sentHeld.current = held;
        // Forgotten once sent, so a later restart of GAIA doesn't show it waiting again.
        void submit(held.text, queue.hold).then(() => setHeld((now) => (now === held ? null : now)));
    }, [starting, held, submit, queue.hold]);

    // Text in the box means the person started here, so the launch restore must not move them.
    const hasText = state.text !== '';
    useEffect(() => {
        if (hasText) useLastChatStore.getState().markNewChatChosen();
    }, [hasText]);

    useEffect(() => {
        if (state.open) onOpen(state.open);
    }, [state.open, onOpen]);

    const lastExample = useRef('');
    const fillExample = useCallback(
        (example: string) => {
            setText((draft) => withExample(draft, lastExample.current, example));
            lastExample.current = example;
        },
        [setText],
    );

    const prompt = useNewChatPromptStore((s) => s.prompt);
    useEffect(() => {
        if (!takesPrompt || prompt === null) return;
        // The same prompt still in the box isn't pasted twice.
        setText((draft) => withExample(draft, prompt, prompt));
        useNewChatPromptStore.getState().leave(null);
    }, [takesPrompt, prompt, setText]);

    const failedSetup = setupError(status);
    const warming = warmUpProgress(status?.warm_up);
    const [greeting, gloss] = bracketParts(t(greetingKey(new Date())));

    return (
        <Screen
            keyboard="avoid"
            scroll
            footerBleed
            backdrop={<DotGrid />}
            header={<ScreenHeader />}
            footer={
                <>
                    {heldOpening !== null && (
                        <Stack paddingX="lg" testID="held-opening" accessibilityRole="list">
                            <Surface tone="secondary" radius="md" padding="sm" border>
                                <Stack gap="xs">
                                    <Row gap="sm" align="center">
                                        <Stack flex={1}>
                                            <Text role="ui" numberOfLines={2} dir="auto">
                                                {heldOpening}
                                            </Text>
                                        </Stack>
                                        <IconButton
                                            icon={X}
                                            size="sm"
                                            label={t('queue.removeAria', { text: heldOpening })}
                                            onPress={() => setHeld(null)}
                                            testID="held-opening-remove"
                                        />
                                    </Row>
                                    <Text role="caption" tone="secondary" accessibilityLabel={t('composer.heldLabel')}>
                                        {t('composer.heldUntilStarted')}
                                    </Text>
                                </Stack>
                            </Surface>
                        </Stack>
                    )}
                    <QueuedMessages items={queue.held} replying={false} onRemove={queue.remove} onRetry={queue.retry} />
                    <Composer
                        value={state.text}
                        onChange={setText}
                        onSend={send}
                        placeholder={startingReason(status, t) ?? undefined}
                        // One message can wait for GAIA to start; the box opens again once it is sent or removed.
                        disabledReason={heldOpening !== null ? (startingReason(status, t) ?? undefined) : undefined}
                    />
                </>
            }
        >
            <Stack gap="lg" paddingX="lg" paddingY="xl" flex={1} justify="center">
                {!state.sending && (
                    <Stack gap="xs">
                        <Text role="display" accessibilityRole="header">
                            {greeting}
                        </Text>
                        {gloss !== undefined && (
                            <Text role="caption" tone="secondary">
                                {`\u200F${gloss}`}
                            </Text>
                        )}
                    </Stack>
                )}
                {failedSetup !== null && (
                    <Notice
                        tone="danger"
                        title={t('newChat.setupFailed.title')}
                        message={`${failedSetup}\n\n${t('newChat.setupFailed.hint')}`}
                    />
                )}
                {warming !== null && showWarmUp(status) && (
                    <ProgressLine label={warmUpLine(warming, t, shortModelName)} />
                )}
                {routeNotice !== null && (
                    <Notice
                        tone="info"
                        message={t(routeNotice)}
                        action={{ label: t('banner.dismiss'), onPress: dismissRouteNotice }}
                    />
                )}
                {state.sending && state.opening !== null && (
                    <Stack self="end" maxWidth="85%" testID="opening-message">
                        <Surface tone="userMsg" radius="lg" padding="md">
                            <Text role="body" dir="auto">
                                {state.opening}
                            </Text>
                        </Surface>
                    </Stack>
                )}
                {state.error !== null && <Notice tone="danger" message={state.error} />}
                {!state.sending && startingReason(status, t) === null && <TryChips onPick={fillExample} />}
            </Stack>
        </Screen>
    );
}
