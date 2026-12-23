// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { router } from 'expo-router';
import { useMemo, useState } from 'react';

import { SettingsHeader } from '@/features/settings/SettingsHeader';
import { useT } from '@/i18n/useT';
import { Icon, List, ListRow, Screen, SearchField, Stack, Text, useTheme } from '@/ui';
import { ChevronRight } from '@/ui/icons';
import { isolate } from '@webui/i18n/registry';

import { buildNotices, type NoticeEntry } from './notices';

export function noticeMeta(entry: Pick<NoticeEntry, 'version' | 'license'>): string {
    return `${isolate(entry.version, 'ltr')} · ${isolate(entry.license, 'ltr')}`;
}

/** Settings > About > Open source licenses: every package the build ships, by name; a row opens its license. */
export function LicensesScreen({ initialQuery = '', onBack }: { initialQuery?: string; onBack?: () => void }) {
    const t = useT();
    const { space } = useTheme();
    const [query, setQuery] = useState(initialQuery);
    const all = useMemo(() => buildNotices(), []);
    const needle = query.trim().toLowerCase();
    const shown = needle ? all.filter((n) => n.name.toLowerCase().includes(needle)) : all;
    const goBack = onBack ?? (() => (router.canGoBack() ? router.back() : router.replace({ pathname: '/settings/[section]', params: { section: 'about' } })));

    return (
        <Screen header={<SettingsHeader title={t('mobileApp.licenses.title')} backLabel={t('setup.back')} onBack={goBack} />}>
            <List
                data={shown}
                keyExtractor={(n) => n.id}
                accessibilityLabel={t('mobileApp.licenses.title')}
                initialNumToRender={20}
                windowSize={7}
                contentContainerStyle={{ paddingBottom: space.xl }}
                ListHeaderComponent={
                    <Stack gap="md" paddingX="gutter" paddingY="sm">
                        <Text tone="secondary">{t('mobileApp.licenses.lede')}</Text>
                        <SearchField
                            value={query}
                            onChangeText={setQuery}
                            placeholder={t.bare('mobileApp.licenses.search')}
                            accessibilityLabel={t('mobileApp.licenses.searchLabel')}
                            testID="licenses-search"
                        />
                        {needle && shown.length === 0 ? (
                            <Text role="caption" tone="muted" testID="licenses-none">
                                {t('mobileApp.licenses.none', { query: isolate(query.trim(), 'ltr') })}
                            </Text>
                        ) : null}
                    </Stack>
                }
                renderItem={({ item }) => (
                    <ListRow
                        testID={`license-row-${item.id}`}
                        title={isolate(item.name, 'ltr')}
                        titleLines={2}
                        titleEllipsize="middle"
                        subtitle={noticeMeta(item)}
                        trailing={<Icon icon={ChevronRight} size="sm" tone="muted" />}
                        onPress={() => router.push({ pathname: '/settings/licenses/[pkg]', params: { pkg: item.id } })}
                    />
                )}
            />
        </Screen>
    );
}
