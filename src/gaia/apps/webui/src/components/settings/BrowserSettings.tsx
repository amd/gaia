// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Download, Eraser, Loader2 } from 'lucide-react';
import { DEFAULT_LOCALE } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import { browserPaneApi } from '../../stores/browserPaneStore';
import { log } from '../../utils/logger';
import { ChromeLoginImportModal } from '../browser-pane/ChromeLoginImportModal';
import type { BrowserImportStatus, GaiaBrowserPaneAPI, SignedInSite } from '../../../services/browser-pane/contract';

type LoadState =
    | { kind: 'loading' }
    | { kind: 'ready'; sites: SignedInSite[]; status: BrowserImportStatus | null; error?: string };

type ClearState =
    | { kind: 'idle' }
    | { kind: 'clearing' }
    | { kind: 'cleared' }
    | { kind: 'error'; message: string };

function formatShortDate(timestampMs: number, code: string): string {
    const date = new Date(timestampMs);
    if (Number.isNaN(date.getTime())) return '';
    const locale = code === DEFAULT_LOCALE ? undefined : `${code}-u-nu-latn`;
    return new Intl.DateTimeFormat(locale, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
    }).format(date);
}

/** Browser logins, history import, and browsing data controls for the desktop browser pane. */
export function BrowserSettings() {
    const t = useT();
    const api = browserPaneApi();

    if (!api) {
        return (
            <div className="settings-pane">
                <h2 className="settings-pane-title">{t('settings.section.browser')}</h2>
                <p className="settings-pane-lede">{t('settings.browser.lede')}</p>
                <section className="settings-card" aria-label={t('settings.section.browser')}>
                    <p className="settings-hint">{t('settings.browser.desktopOnly')}</p>
                </section>
            </div>
        );
    }

    return <BrowserSettingsBody api={api} />;
}

function BrowserSettingsBody({ api }: { api: GaiaBrowserPaneAPI }) {
    const t = useT();
    const tRef = useRef(t);
    tRef.current = t;
    const seqRef = useRef(0);
    const aliveRef = useRef(true);
    const [loadState, setLoadState] = useState<LoadState>({ kind: 'loading' });
    const [importSupported, setImportSupported] = useState(false);
    const [importOpen, setImportOpen] = useState(false);
    const [clearState, setClearState] = useState<ClearState>({ kind: 'idle' });

    const refresh = useCallback(async () => {
        const callId = ++seqRef.current;
        const [sitesResult, statusResult] = await Promise.allSettled([
            api.listSignedInSites(),
            typeof api.getImportStatus === 'function' ? api.getImportStatus() : Promise.resolve(null),
        ]);
        if (!aliveRef.current || seqRef.current !== callId) return;

        let error: string | undefined;
        if (sitesResult.status === 'rejected') {
            log.ui.warn('Browser settings: list signed-in sites failed', sitesResult.reason);
            error = sitesResult.reason instanceof Error
                ? sitesResult.reason.message
                : tRef.current('settings.browser.loadFailed');
        }
        if (statusResult.status === 'rejected') {
            log.ui.warn('Browser settings: get import status failed', statusResult.reason);
        }

        setLoadState((prev) => ({
            kind: 'ready',
            sites: sitesResult.status === 'fulfilled'
                ? sitesResult.value
                : prev.kind === 'ready' ? prev.sites : [],
            status: statusResult.status === 'fulfilled'
                ? statusResult.value
                : prev.kind === 'ready' ? prev.status : null,
            error,
        }));
    }, [api]);

    useEffect(() => {
        aliveRef.current = true;
        void refresh();

        const titleBar = typeof window !== 'undefined' ? window.gaiaWindow?.titleBar : undefined;
        const maySupport = typeof api.previewChromeLogins === 'function' && (!titleBar || titleBar === 'mac');
        if (!maySupport) {
            setImportSupported(false);
        } else {
            api.previewChromeLogins()
                .then((preview) => {
                    if (aliveRef.current) setImportSupported(Boolean(preview?.supported));
                })
                .catch((err) => {
                    log.ui.warn('Browser settings: preview check failed', err);
                    if (aliveRef.current) setImportSupported(false);
                });
        }

        const off = typeof api.onSignedInSitesChanged === 'function'
            ? api.onSignedInSitesChanged(() => { void refresh(); })
            : undefined;

        return () => {
            aliveRef.current = false;
            off?.();
        };
    }, [api, refresh]);

    const handleClearData = useCallback(async () => {
        if (clearState.kind === 'clearing') return;
        setClearState({ kind: 'clearing' });
        try {
            await api.clearBrowsingData();
            if (!aliveRef.current) return;
            setClearState({ kind: 'cleared' });
            await refresh();
        } catch (err) {
            log.ui.error('Browser settings: clear browsing data failed', err);
            if (!aliveRef.current) return;
            setClearState({
                kind: 'error',
                message: err instanceof Error ? err.message : tRef.current('settings.browser.clearFailed'),
            });
        }
    }, [api, clearState.kind, refresh]);

    const ready = loadState.kind === 'ready' ? loadState : null;
    const signedInCount = ready ? ready.sites.length : 0;
    const status = ready ? ready.status : null;
    const historyCount = status?.historyImportedCount ?? 0;
    const lastImportedAt = status?.lastImportedAt ?? null;
    const hasPriorImport = lastImportedAt !== null || signedInCount > 0 || historyCount > 0;
    const hasChromePreview = typeof api.previewChromeLogins === 'function';

    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.browser')}</h2>
            <p className="settings-pane-lede">{t('settings.browser.lede')}</p>

            <section className="settings-card" aria-labelledby="browser-import-title">
                <h3 className="settings-label" id="browser-import-title">{t('settings.browser.importTitle')}</h3>
                {!ready ? (
                    <p className="settings-hint">
                        <Loader2 size={13} className="spin" aria-hidden="true" /> {t('settings.loading')}
                    </p>
                ) : (
                    <>
                        {lastImportedAt !== null && (
                            <p className="settings-note">
                                {t.compose((say, code) =>
                                    status?.profileName
                                        ? say('settings.browser.lastImportedFrom', {
                                            profile: status.profileName,
                                            when: formatShortDate(lastImportedAt, code),
                                        })
                                        : say('settings.browser.lastImported', {
                                            when: formatShortDate(lastImportedAt, code),
                                        }),
                                )}
                            </p>
                        )}
                        {(signedInCount > 0 || historyCount > 0) && (
                            <p className="settings-hint">
                                {t.compose((say) => [
                                    signedInCount > 0 ? say('settings.browser.signedInCount.other', { n: signedInCount }) : null,
                                    historyCount > 0 ? say('settings.browser.historyCount.other', { n: historyCount }) : null,
                                ].filter(Boolean).join(' · '))}
                            </p>
                        )}
                        {lastImportedAt === null && signedInCount === 0 && historyCount === 0 && !ready.error && (
                            <p className="settings-hint">{t('settings.browser.notImportedYet')}</p>
                        )}
                        {ready.error && <p className="settings-error" role="alert">{ready.error}</p>}
                    </>
                )}
                {importSupported && (
                    <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => {
                            setClearState({ kind: 'idle' });
                            setImportOpen(true);
                        }}
                    >
                        <Download size={14} aria-hidden="true" />
                        {t(hasPriorImport ? 'settings.browser.refreshAction' : 'settings.browser.importAction')}
                    </button>
                )}
            </section>

            <section className="settings-card" aria-labelledby="browser-clear-title">
                <h3 className="settings-label" id="browser-clear-title">{t('settings.browser.clearTitle')}</h3>
                <p className="settings-hint">{t('settings.browser.clearHint')}</p>
                <button
                    type="button"
                    className="btn-secondary"
                    disabled={clearState.kind === 'clearing'}
                    onClick={() => void handleClearData()}
                >
                    <Eraser size={14} aria-hidden="true" />
                    {t('browserPane.clearData')}
                </button>
                {clearState.kind === 'cleared' && (
                    <p className="settings-ok" role="status">{t('settings.browser.cleared')}</p>
                )}
                {clearState.kind === 'error' && (
                    <p className="settings-error" role="alert">{clearState.message}</p>
                )}
            </section>

            {hasChromePreview && (
                <ChromeLoginImportModal
                    open={importOpen}
                    onClose={() => {
                        setImportOpen(false);
                        void refresh();
                    }}
                    api={api}
                    onImported={() => {
                        setClearState({ kind: 'idle' });
                        void refresh();
                    }}
                />
            )}
        </div>
    );
}
