// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { useT } from '../i18n/useT';
import * as memoryApi from '../services/memoryApi';
import { log } from '../utils/logger';

export interface MemoryRepair {
    kept_at: string;
    memories: number;
}

/** Memory can't be read because its file is damaged: says so, and repairs it on a click. */
export function MemoryDamaged({ path, onRepaired }: { path: string; onRepaired: (repair: MemoryRepair) => void }) {
    const t = useT();
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const repair = async () => {
        setBusy(true);
        setError(null);
        try {
            onRepaired(await memoryApi.repairMemory());
        } catch (err) {
            log.system.error('Repairing the memory file failed', err);
            setError(err instanceof Error ? err.message : String(err));
            setBusy(false);
        }
    };

    return (
        <div className="mem-damaged" role="alert">
            <h3 dir="auto">{t('mem.damaged.title')}</h3>
            <p dir="auto">{t('mem.damaged.what')}</p>
            <p dir="auto">{t('mem.damaged.plan')}</p>
            <code className="mem-damaged-path" dir="ltr">{path}</code>
            <button type="button" className="btn-primary" disabled={busy} onClick={() => void repair()}>
                {t(busy ? 'damaged.working' : 'mem.damaged.button')}
            </button>
            {error && <p className="mem-damaged-error" dir="auto">{t('damaged.failed')} <bdi>{error}</bdi></p>}
        </div>
    );
}

/** What the repair kept, and where the damaged file is. */
export function MemoryRepaired({ repair }: { repair: MemoryRepair }) {
    const t = useT();
    return (
        <div className="mem-damaged" role="status">
            <p dir="auto">{repair.memories > 0 ? t('mem.damaged.done', { n: repair.memories }) : t('mem.damaged.doneNone')}</p>
            <p dir="auto">{t('damaged.done.kept')}</p>
            <code className="mem-damaged-path" dir="ltr">{repair.kept_at}</code>
        </div>
    );
}
