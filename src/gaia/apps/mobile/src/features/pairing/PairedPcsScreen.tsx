// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef, useState } from 'react';
import { AccessibilityInfo } from 'react-native';

import { ScreenHeader } from '@/features/nav/ScreenHeader';
import { isolate } from '@webui/i18n/registry';

import { describeHttpFailure, useT } from '@/i18n/useT';
import { useForgetNoticeStore } from '@/state/forgetNotice';
import { ActionSheet, Badge, Button, EmptyState, ErrorState, Icon, ListRow, ListSkeleton, Notice, Presence, Row, Screen, Sheet, Stack, Swap, Text } from '@/ui';
import { Cpu, Plus, Trash2 } from '@/ui/icons';

import { pcCaption } from './pcCaption';
import { routeKindOf, useActiveConnection } from './routes';
import { isCurrentPc, useForgetPc, usePairedPcs, useUsePc } from './pairedPcs';
import type { PairedPc } from './service';

/** The PCs this phone is paired with: switch to one, forget one after a confirmation, or pair another. */
export function PairedPcsScreen({ onAdd }: { onAdd: () => void }) {
    const t = useT();
    const pcs = usePairedPcs();
    const connection = useActiveConnection();
    const kind = routeKindOf(connection);
    const routeKey = kind === 'home' ? 'mobileApp.pairing.route.home' : kind === 'tailnet' ? 'mobileApp.pairing.route.tailnet' : null;
    const use = useUsePc();
    const forget = useForgetPc();
    const [target, setTarget] = useState<{ pc: PairedPc; mode: 'menu' | 'confirm' } | null>(null);
    const close = () => setTarget(null);
    const pc = target?.pc;
    const failure = use.error ?? forget.error;
    const lingering = useForgetNoticeStore((s) => s.notice);
    const spoken = useRef(0);
    const switchTo = (item: PairedPc) => {
        const call = ++spoken.current;
        let said = false;
        use.mutate(item, {
            onSuccess: () => {
                // One announcement per switch, even if the mutation observer reports success twice.
                if (said || spoken.current !== call) return;
                said = true;
                AccessibilityInfo.announceForAccessibility(t('mobileApp.pairing.pcs.nowUsing', { name: item.name }));
            },
        });
    };

    return (
        <Screen scroll header={<ScreenHeader title={t('mobileApp.pairing.pcs.title')} />}>
            <Stack gap="md" paddingY="md">
                {failure ? (
                    <Stack paddingX="lg">
                        <Notice tone="danger" message={describeHttpFailure(failure, t).text} detail={describeHttpFailure(failure, t).detail} />
                    </Stack>
                ) : null}
                <Presence show={lingering !== null} kind="height">
                    <Stack paddingX="lg">
                        <Notice
                            tone="warning"
                            message={t(lingering?.kind === 'unreached' ? 'mobileApp.pairing.pcs.forgetUnreached' : 'mobileApp.pairing.pcs.forgetLingers', { name: isolate(lingering?.name ?? '', 'ltr'), section: t('settings.section.devices') })}
                            onDismiss={() => useForgetNoticeStore.getState().dismiss()}
                            dismissLabel={t('mobileApp.pairing.pcs.forgetLingersDismiss', { name: isolate(lingering?.name ?? '', 'ltr') })}
                            testID="pc-forget-lingers"
                        />
                    </Stack>
                </Presence>
                {pcs.isPending ? <ListSkeleton rows={3} /> : null}
                {pcs.error ? <ErrorState title={describeHttpFailure(pcs.error, t).text} detail={describeHttpFailure(pcs.error, t).detail} onRetry={() => void pcs.refetch()} /> : null}
                {pcs.data?.length === 0 ? <EmptyState title={t('mobileApp.pairing.pcs.empty')} /> : null}
                {pcs.data?.map((item) => {
                    const current = isCurrentPc(item, connection);
                    return (
                        <ListRow
                            key={item.id}
                            title={item.name}
                            subtitle={current ? (routeKey ? t(routeKey) : undefined) : pcCaption(item, pcs.data, t)}
                            subtitleLines={4}
                            selected={current}
                            leading={<Icon icon={Cpu} size="md" tone="secondary" />}
                            onPress={() => setTarget({ pc: item, mode: 'menu' })}
                            trailing={
                                <Swap keyed={current}>
                                    {current ? (
                                        <Stack self="center">
                                            <Badge tone="success" label={t('mobileApp.pairing.pcs.inUse')} />
                                        </Stack>
                                    ) : (
                                        <Button
                                            label={t.bare('mobileApp.pairing.pcs.use')}
                                            accessibilityLabel={t('mobileApp.pairing.pcs.use')}
                                            size="sm"
                                            variant="secondary"
                                            shrink={false}
                                            disabled={use.isPending}
                                            onPress={() => switchTo(item)}
                                            testID={`pc-row-${item.id}-use`}
                                        />
                                    )}
                                </Swap>
                            }
                            testID={`pc-row-${item.id}`}
                        />
                    );
                })}
                <Stack paddingX="lg" gap="md">
                    <Text role="label" tone="muted">{t('mobileApp.pairing.pcs.connectorSetup')}</Text>
                    <Button label={t('mobileApp.pairing.pcs.add')} icon={Plus} variant="secondary" onPress={onAdd} />
                </Stack>
            </Stack>
            <ActionSheet
                open={target?.mode === 'menu'}
                onClose={close}
                title={pc?.name}
                message={pc && pcs.data ? pcCaption(pc, pcs.data, t) : undefined}
                actions={[
                    ...(pc && !isCurrentPc(pc, connection) ? [{ label: t('mobileApp.pairing.pcs.use'), onPress: () => switchTo(pc) }] : []),
                    { label: t('mobileApp.pairing.pcs.forget'), testID: 'pc-sheet-forget', icon: Trash2, destructive: true, onPress: () => pc && setTarget({ pc, mode: 'confirm' }) },
                ]}
            />
            <Sheet open={target?.mode === 'confirm'} onClose={close} title={t('mobileApp.pairing.pcs.forgetTitle', { name: pc?.name ?? '' })}>
                <Stack gap="md">
                    <Text tone="secondary">{t('mobileApp.pairing.pcs.forgetBody')}</Text>
                    <Row gap="sm" stack>
                        <Button label={t('mobileApp.pairing.waiting.cancel')} variant="secondary" onPress={close} />
                        <Button
                            label={t('mobileApp.pairing.pcs.forgetConfirm', { name: pc?.name ?? '' })}
                            variant="danger"
                            testID="pc-forget-confirm"
                            onPress={() => {
                                close();
                                if (pc) forget.mutate(pc);
                            }}
                        />
                    </Row>
                </Stack>
            </Sheet>
        </Screen>
    );
}
