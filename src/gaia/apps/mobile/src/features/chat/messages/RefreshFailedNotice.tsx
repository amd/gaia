// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useSystemStatus } from '@/data';
import { describeError, useT } from '@/i18n/useT';
import { Notice, Stack } from '@/ui';

/** Above a chat still shown from its last read. Silent while the status check fails too: the connection banner says it then. */
export function RefreshFailedNotice({ error, onRetry }: { error: unknown; onRetry: () => void }) {
    const t = useT();
    const status = useSystemStatus();
    if (!status.data || status.isError) return null;
    return (
        <Stack paddingX="gutter">
            <Notice
                tone="warning"
                title={t('mobileApp.chat.refreshFailed')}
                message={describeError(error, t)}
                action={{ label: t('msg.tryAgain'), onPress: onRetry }}
                testID="refresh-failed"
            />
        </Stack>
    );
}
