// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { usePathname } from 'expo-router';
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { AppState, View } from 'react-native';
import { useKeyboardState } from 'react-native-keyboard-controller';

import { isolate } from '@webui/i18n/registry';

import type { WhatsNewHighlights, WhatsNewStatus } from '@/api/client.types';
import { GaiaApiError } from '@/api/errors';
import { useGaiaClient } from '@/data';
import { useT } from '@/i18n/useT';
import { openLinkFromPress } from '@/platform/openLink';
import { useAppActivity } from '@/state/appActivity';
import { useChatStreamStore } from '@/state/chatStreams';
import { Button, Row, Sheet, Stack, Text } from '@/ui';
import { sheetStore } from '@/ui/overlays/sheetStore';

import { launchedFromOutside } from './launchOrigin';
import { anyBusyTurn, isQuietNow, QUIET_MS } from './quietMoment';

/** What a due status shows: each release since the last version run, newest first. */
export type WhatsNewNote = Pick<WhatsNewStatus, 'version' | 'earlier' | 'releases_url'> & { releases: WhatsNewHighlights[] };

/**
 * The few things new and fixed in the release the PC just updated to (and any releases the update skipped), once, at a quiet moment (`isQuietNow` for
 * 5 s running, as the PC waits). The PC keeps the shown flag: it is recorded only when the sheet opens, and a 409
 * means the other app showed it first. Backgrounding before a quiet moment drops it until the next launch. Once
 * recorded, a list that has not opened yet (quiet ended mid-request) waits in memory for the next quiet moment,
 * across backgrounding; only a cold restart loses it.
 * Mount once, inside the providers.
 */
export function WhatsNewHost() {
    const client = useGaiaClient();
    const [pending, setPending] = useState<WhatsNewNote | null>(null);
    const [list, setList] = useState<WhatsNewNote | null>(null);
    const [marked, setMarked] = useState<WhatsNewNote | null>(null);
    const asked = useRef<unknown>(null);
    const posting = useRef(false);
    const quietNow = useRef(false);

    const pathname = usePathname();
    const keyboardUp = useKeyboardState((k) => k.isVisible);
    const activity = useAppActivity();
    const turnsBusy = useChatStreamStore((s) => anyBusyTurn(s.turns));
    const sheetUp = useSyncExternalStore(sheetStore.subscribe, () => {
        const { active, queue } = sheetStore.getState();
        return !!active || queue.length > 0;
    });
    const quiet = isQuietNow({ pathname, keyboardUp, sheetUp, turnsBusy, ...activity });

    useEffect(() => {
        quietNow.current = quiet;
    }, [quiet]);

    useEffect(() => {
        if (!client || asked.current === client) return;
        asked.current = client;
        let stopped = false;
        (async () => {
            if (await launchedFromOutside()) return;
            const status = await client.getWhatsNew();
            if (stopped || !status.due || !status.releases?.length) return;
            setPending({ ...status, releases: status.releases });
        })().catch((err) => console.warn("Could not check for a What's new list; not showing it this session", err));
        return () => {
            stopped = true;
        };
    }, [client]);

    useEffect(() => {
        if (!pending) return;
        const sub = AppState.addEventListener('change', (state) => {
            if (state === 'background') setPending(null);
        });
        return () => sub.remove();
    }, [pending]);

    useEffect(() => {
        if (!client || !(pending || marked) || !quiet) return;
        const timer = setTimeout(() => {
            if (marked) {
                setList(marked);
                setMarked(null);
                return;
            }
            if (!pending || posting.current) return;
            posting.current = true;
            client
                .markWhatsNewShown()
                .then(() => {
                    // The PC has recorded it: keep the list even if the quiet moment ended while the POST was in flight.
                    if (quietNow.current) setList(pending);
                    else setMarked(pending);
                    setPending(null);
                })
                .catch((err: unknown) => {
                    if (!(err instanceof GaiaApiError && err.status === 409)) {
                        console.warn("Could not record the What's new list as shown; not showing it this session", err);
                    }
                    setPending(null);
                })
                .finally(() => {
                    posting.current = false;
                });
        }, QUIET_MS);
        return () => clearTimeout(timer);
    }, [client, pending, marked, quiet]);

    return list ? <WhatsNewSheet list={list} onClose={() => setList(null)} /> : null;
}

/** The sheet itself, without the host's timing. */
export function WhatsNewSheet({ list, onClose }: { list: WhatsNewNote; onClose: () => void }) {
    const t = useT();
    const notEnglish = t.locale !== 'en';
    const grouped = list.releases.length > 1;
    const more = list.earlier > 0 || list.releases.some((r) => r.more > 0);
    return (
        <Sheet
            open
            onClose={onClose}
            title={t('whatsNew.title')}
            footer={
                <Stack gap="sm">
                    <Button full label={more ? t('whatsNew.moreNotes') : t('whatsNew.notes')} onPress={() => openLinkFromPress(list.releases[0].url, { inApp: true })} />
                    <Button full variant="primary" label={t('whatsNew.close')} onPress={onClose} />
                </Stack>
            }
        >
            <Stack gap="md">
                <Text role="label" tone="muted">{isolate(`GAIA ${list.version}`, 'ltr')}</Text>
                {list.releases.map((release) => (
                    <Stack key={release.version} gap="sm">
                        {grouped ? <Text role="ui" weight="semibold">{isolate(`GAIA ${release.version}`, 'ltr')}</Text> : null}
                        <Items heading={t('whatsNew.new')} items={release.new} />
                        <Items heading={t('whatsNew.fixed')} items={release.fixed} />
                    </Stack>
                ))}
                {list.earlier > 0 ? (
                    <Button variant="ghost" label={t.plural('whatsNew.earlier', list.earlier, { n: isolate(String(list.earlier), 'ltr') })} onPress={() => openLinkFromPress(list.releases_url, { inApp: true })} testID="whats-new-earlier" />
                ) : null}
                {notEnglish ? <Text role="caption" tone="muted">{t('whatsNew.inEnglish')}</Text> : null}
            </Stack>
        </Sheet>
    );
}

function Items({ heading, items }: { heading: string; items: string[] }) {
    if (items.length === 0) return null;
    return (
        <Stack gap="xs">
            <Text role="label" weight="medium" tone="secondary">{heading}</Text>
            {items.map((item) => (
                <Row key={item} gap="sm" align="start">
                    <Text>•</Text>
                    <View style={{ flex: 1 }}>
                        <Text>{isolate(item, 'ltr')}</Text>
                    </View>
                </Row>
            ))}
        </Stack>
    );
}
