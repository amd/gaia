// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import type { MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import type { DamagedFile, DamagedFileRepair } from '../types/agent';
import { updateErrorText } from '../hooks/updateError';
import { log } from '../utils/logger';

const TEXT: Readonly<Record<DamagedFile['kind'], Record<'title' | 'what' | 'plan' | 'button', MessageKey>>> = {
    chats: { title: 'damaged.chats.title', what: 'damaged.chats.what', plan: 'damaged.chats.plan', button: 'damaged.chats.button' },
    settings: { title: 'damaged.settings.title', what: 'damaged.settings.what', plan: 'damaged.settings.plan', button: 'damaged.settings.button' },
};

/** A damaged chat list or settings file keeps GAIA from opening: name it, and repair it only on the user's click. */
export function DamagedFileScreen({ file, onOpen }: { file: DamagedFile; onOpen: () => void }) {
    const t = useT();
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [repair, setRepair] = useState<DamagedFileRepair | null>(null);
    const text = TEXT[file.kind];

    const start = async () => {
        setBusy(true);
        setError(null);
        try {
            const done = await window.gaiaAPI!.backend.repairDamaged();
            // Another GAIA window repaired it first: there is nothing to tell.
            if (done.keptAt) setRepair(done);
            else onOpen();
        } catch (err) {
            log.system.error('Repairing the damaged file failed', err);
            setError(updateErrorText(err, t));
        } finally {
            setBusy(false);
        }
    };

    if (repair) {
        return (
            <main className="startup startup--failed" role="status">
                <div className="startup-failed">
                    <h1 className="startup-failed-title" dir="auto">{t('damaged.done.title')}</h1>
                    <p className="startup-failed-hint" dir="auto">
                        {repair.kind === 'settings'
                            ? t('damaged.done.settings')
                            : repair.chats > 0
                                ? t('damaged.done.chats', { n: repair.chats, m: repair.messages })
                                : t('damaged.done.noChats')}
                    </p>
                    <p className="startup-failed-hint" dir="auto">{t('damaged.done.kept')}</p>
                    <pre className="startup-failed-log" dir="ltr">{repair.keptAt}</pre>
                    <div className="startup-failed-actions">
                        <button type="button" className="btn-primary" onClick={onOpen} autoFocus>{t('damaged.done.open')}</button>
                    </div>
                </div>
            </main>
        );
    }

    return (
        <main className="startup startup--failed" role="alert">
            <div className="startup-failed">
                <h1 className="startup-failed-title" dir="auto">{t(text.title)}</h1>
                <p className="startup-failed-hint" dir="auto">{t(text.what)}</p>
                <p className="startup-failed-hint" dir="auto">{t(text.plan)}</p>
                <div className="startup-failed-actions">
                    <button type="button" className="btn-primary" disabled={busy} onClick={() => void start()}>
                        {t(busy ? 'damaged.working' : text.button)}
                    </button>
                </div>
                {error && (
                    <div className="startup-failed-error" role="alert">
                        <p dir="auto">{t('damaged.failed')}</p>
                        <p><bdi dir="ltr">{error}</bdi></p>
                    </div>
                )}
                <details className="startup-failed-details">
                    <summary>{t('startup.failed.details')}</summary>
                    <pre className="startup-failed-log" dir="ltr">{`${file.path}\n${file.reason}`}</pre>
                </details>
            </div>
        </main>
    );
}
