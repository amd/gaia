// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { router } from 'expo-router';

import { SettingsHeader } from '@/features/settings/SettingsHeader';
import { useT } from '@/i18n/useT';
import { Screen, Stack, Text } from '@/ui';
import { isolate } from '@webui/i18n/registry';

import { noticeMeta } from './LicensesScreen';
import { findNotice } from './notices';
import { reflowLicense } from './reflowLicense';

/** One package's license, in full and selectable. */
export function LicenseDetailScreen({ id, onBack }: { id: string; onBack?: () => void }) {
    const t = useT();
    const entry = findNotice(id);
    const goBack = onBack ?? (() => (router.canGoBack() ? router.back() : router.replace('/settings/licenses')));
    return (
        <Screen scroll header={<SettingsHeader title={entry ? isolate(entry.name, 'ltr') : t('mobileApp.licenses.title')} backLabel={t('setup.back')} onBack={goBack} />}>
            <Stack gap="md" paddingX="gutter" paddingY="md">
                {entry ? (
                    <>
                        <Text role="label" tone="secondary" testID="license-meta">{noticeMeta(entry)}</Text>
                        <Text selectable testID="license-text">{isolate(reflowLicense(entry.licenseText), 'ltr')}</Text>
                        {entry.copyright ? <Text tone="secondary" selectable testID="license-copyright">{isolate(entry.copyright, 'ltr')}</Text> : null}
                    </>
                ) : (
                    <Text tone="secondary" testID="license-missing">{t('mobileApp.licenses.missing')}</Text>
                )}
            </Stack>
        </Screen>
    );
}
