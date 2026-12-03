// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { AlertCircle, AlertTriangle, CheckCircle2, ExternalLink, KeyRound, Loader2, Search, X } from 'lucide-react';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useT, type Translate } from '../../i18n/useT';
import { log } from '../../utils/logger';
import type {
    BrowserImportStatus,
    ChromeImportPreview,
    ChromeImportResult,
    GaiaBrowserPaneAPI,
    ImportableChromeSite,
} from '../../../services/browser-pane/contract';

export interface ChromeLoginImportModalProps {
    open: boolean;
    onClose: () => void;
    api: GaiaBrowserPaneAPI;
    onImported?: (result: ChromeImportResult) => void;
    initialFocusGoogle?: boolean;
}

type ModalPhase =
    | { kind: 'loading' }
    | { kind: 'ready'; preview: ChromeImportPreview }
    | { kind: 'importing'; preview: ChromeImportPreview }
    | { kind: 'error'; preview: ChromeImportPreview | null; message: string }
    | { kind: 'success'; result: ChromeImportResult };

function stripIpcPrefix(message: string): string {
    return message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim();
}

function formatImportError(err: unknown, t: Translate): string {
    const code = typeof err === 'object' && err !== null && 'code' in err ? err.code : undefined;
    const raw =
        err instanceof Error
            ? err.message
            : typeof err === 'object' && err !== null && 'message' in err && typeof err.message === 'string'
                ? err.message
                : String(err ?? '');
    const clean = stripIpcPrefix(raw);

    if (code === 'keychain_denied' || /keychain access was cancelled|user interaction is not allowed|keychain_denied/i.test(clean)) {
        return t('browserPane.chromeImport.error.keychainDenied');
    }
    if (code === 'keychain_not_found' || /chrome safe storage.*not found|keychain_not_found/i.test(clean)) {
        return t('browserPane.chromeImport.error.keychainNotFound');
    }
    if (code === 'keychain_timeout' || /keychain access timed out|keychain_timeout/i.test(clean)) {
        return t('browserPane.chromeImport.error.keychainTimeout');
    }
    return clean || t('browserPane.chromeImport.error.generic');
}

function orderImportableSites(
    sites: readonly ImportableChromeSite[],
    existingSites: ReadonlySet<string>,
): ImportableChromeSite[] {
    const missingGoogle: ImportableChromeSite[] = [];
    const missingRest: ImportableChromeSite[] = [];
    const existingGoogle: ImportableChromeSite[] = [];
    const existingRest: ImportableChromeSite[] = [];
    for (const site of sites) {
        const isExisting = existingSites.has(site.site);
        if (isExisting) {
            if (site.isGoogle) existingGoogle.push(site);
            else existingRest.push(site);
        } else if (site.isGoogle) {
            missingGoogle.push(site);
        } else {
            missingRest.push(site);
        }
    }
    return [...missingGoogle, ...missingRest, ...existingGoogle, ...existingRest];
}

function matchesSearch(site: ImportableChromeSite, query: string, t: Translate): boolean {
    if (!query) return true;
    const q = query.toLowerCase();
    if (site.site.toLowerCase().includes(q) || site.label.toLowerCase().includes(q)) return true;
    if (site.isGoogle) {
        return (
            t('browserPane.chromeImport.googleLabel').toLowerCase().includes(q) ||
            t('browserPane.chromeImport.googleBadge').toLowerCase().includes(q) ||
            'gmail'.includes(q) ||
            'google'.includes(q)
        );
    }
    return false;
}

/** Modal that previews browser profiles/sites on macOS and imports selected logins after one Keychain approval. */
export function ChromeLoginImportModal({
    open,
    onClose,
    api,
    onImported,
    initialFocusGoogle = false,
}: ChromeLoginImportModalProps) {
    const t = useT();
    const tRef = useRef(t);
    tRef.current = t;
    const titleId = useId();
    const profileSelectId = useId();
    const dialogRef = useRef<HTMLDivElement>(null);
    const seqRef = useRef(0);
    const [phase, setPhase] = useState<ModalPhase>({ kind: 'loading' });
    const [selectedSites, setSelectedSites] = useState<Set<string>>(() => new Set());
    const [alreadyInGaia, setAlreadyInGaia] = useState<Set<string>>(() => new Set());
    const [includeHistory, setIncludeHistory] = useState(false);
    const [search, setSearch] = useState('');
    const [importStatus, setImportStatus] = useState<BrowserImportStatus | null>(null);

    const isImporting = phase.kind === 'importing';
    const handleClose = useCallback(() => {
        if (isImporting) return;
        onClose();
    }, [isImporting, onClose]);

    useEscapeToClose(open, handleClose, !isImporting);
    useFocusTrap(dialogRef, open);
    useDialogFocus(dialogRef, open);

    const loadPreview = useCallback(
        async (profileDir?: string, fallbackPreview: ChromeImportPreview | null = null) => {
            const callId = ++seqRef.current;
            if (!fallbackPreview) setPhase({ kind: 'loading' });
            try {
                const signedInPromise =
                    typeof api.listSignedInSites === 'function'
                        ? api.listSignedInSites().catch(() => [])
                        : Promise.resolve([]);
                const [rawPreview, signedInList] = await Promise.all([
                    api.previewChromeLogins(profileDir),
                    signedInPromise,
                ]);
                if (seqRef.current !== callId) return;
                const existingSites = new Set(signedInList.map((s) => s.site));
                setAlreadyInGaia(existingSites);
                const orderedSites = orderImportableSites(rawPreview.sites ?? [], existingSites);
                const preview: ChromeImportPreview = {
                    ...rawPreview,
                    sites: orderedSites,
                };
                const defaultSelected =
                    initialFocusGoogle && orderedSites.some((s) => s.isGoogle)
                        ? orderedSites.filter((s) => s.isGoogle).map((s) => s.site)
                        : existingSites.size > 0
                            ? orderedSites.filter((s) => !existingSites.has(s.site)).map((s) => s.site)
                            : orderedSites.map((s) => s.site);
                setSelectedSites(new Set(defaultSelected));
                setPhase({ kind: 'ready', preview });
            } catch (err) {
                if (seqRef.current !== callId) return;
                setPhase({
                    kind: 'error',
                    preview: fallbackPreview,
                    message: formatImportError(err, tRef.current),
                });
            }
        },
        [api, initialFocusGoogle],
    );

    useEffect(() => {
        if (!open) {
            seqRef.current += 1;
            setAlreadyInGaia(new Set());
            setIncludeHistory(false);
            return;
        }
        setSearch('');
        setSelectedSites(new Set());
        setAlreadyInGaia(new Set());
        setIncludeHistory(false);
        void loadPreview(undefined, null);
    }, [open, loadPreview]);

    useEffect(() => {
        if (!open || typeof api.getImportStatus !== 'function') {
            setImportStatus(null);
            return;
        }
        let active = true;
        setImportStatus(null);
        api.getImportStatus()
            .then((status) => {
                if (active) setImportStatus(status);
            })
            .catch((err) => {
                log.ui.warn('Browser pane: get import status failed', err);
            });
        return () => {
            active = false;
        };
    }, [open, api]);

    const activePreview =
        phase.kind === 'ready' || phase.kind === 'importing'
            ? phase.preview
            : phase.kind === 'error'
                ? phase.preview
                : null;

    const filteredSites = useMemo(() => {
        if (!activePreview) return [];
        const q = search.trim();
        return activePreview.sites.filter((site) => matchesSearch(site, q, t));
    }, [activePreview, search, t]);

    const allFilteredSelected =
        filteredSites.length > 0 && filteredSites.every((s) => selectedSites.has(s.site));

    const toggleSite = (site: string) => {
        setSelectedSites((prev) => {
            const next = new Set(prev);
            if (next.has(site)) next.delete(site);
            else next.add(site);
            return next;
        });
    };

    const toggleAllFiltered = () => {
        setSelectedSites((prev) => {
            const next = new Set(prev);
            if (allFilteredSelected) {
                for (const s of filteredSites) next.delete(s.site);
            } else {
                for (const s of filteredSites) next.add(s.site);
            }
            return next;
        });
    };

    const startImport = async () => {
        if (!activePreview || !activePreview.supported || activePreview.profiles.length === 0) return;
        const ordered = activePreview.sites.filter((s) => selectedSites.has(s.site)).map((s) => s.site);
        const withHistory = (activePreview.historyCount ?? 0) > 0 && includeHistory;
        if (ordered.length === 0 && !withHistory) return;

        const callId = ++seqRef.current;
        setPhase({ kind: 'importing', preview: activePreview });
        try {
            const result = withHistory
                ? await api.importChromeLogins(ordered, activePreview.selectedProfile ?? undefined, { includeHistory: true })
                : await api.importChromeLogins(ordered, activePreview.selectedProfile ?? undefined);
            if (seqRef.current !== callId) return;
            const raw: unknown = result;
            if (!raw || typeof raw !== 'object' || !('ok' in raw) || raw.ok !== true) {
                const errMsg =
                    typeof raw === 'object' && raw !== null && 'error' in raw && typeof raw.error === 'string'
                        ? stripIpcPrefix(raw.error)
                        : t('browserPane.chromeImport.error.generic');
                setPhase({ kind: 'error', preview: activePreview, message: errMsg });
                return;
            }
            setPhase({ kind: 'success', result });
            onImported?.(result);
        } catch (err) {
            if (seqRef.current !== callId) return;
            setPhase({
                kind: 'error',
                preview: activePreview,
                message: formatImportError(err, t),
            });
        }
    };

    if (!open) return null;

    const availableHistoryCount = activePreview?.historyCount ?? 0;
    const canImportHistory = Boolean(
        activePreview && activePreview.supported && activePreview.profiles.length > 0 && availableHistoryCount > 0,
    );
    const effectiveIncludeHistory = canImportHistory && includeHistory;

    const emptyReason = activePreview
        ? !activePreview.supported
            ? t('browserPane.chromeImport.unsupported')
            : activePreview.profiles.length === 0
                ? t('browserPane.chromeImport.noProfiles')
                : activePreview.sites.length === 0
                    ? t('browserPane.chromeImport.noSites')
                    : null
        : null;

    const showProfilePicker = Boolean(activePreview && activePreview.supported && activePreview.profiles.length > 1);
    const hasImportableSites = Boolean(activePreview && activePreview.supported && activePreview.sites.length > 0);
    const canImportAnything = hasImportableSites || canImportHistory;
    const hasSelection = selectedSites.size > 0 || effectiveIncludeHistory;
    const historyOnlyMode = selectedSites.size === 0 && effectiveIncludeHistory;
    const googleSelected = Boolean(activePreview?.sites.some((s) => s.isGoogle && selectedSites.has(s.site)));

    return (
        <div
            ref={dialogRef}
            className="modal-overlay"
            onClick={handleClose}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
        >
            <div className="modal-panel bp-chrome-import-dialog" onClick={(e) => e.stopPropagation()}>
                <div className="modal-header">
                    <h3 id={titleId} className="bp-chrome-import-header-title">
                        <KeyRound size={18} aria-hidden="true" />
                        <span>{t('browserPane.chromeImport.title')}</span>
                    </h3>
                    <button
                        type="button"
                        className="btn-icon"
                        onClick={handleClose}
                        disabled={isImporting}
                        aria-label={t('browserPane.chromeImport.close')}
                    >
                        <X size={18} aria-hidden="true" />
                    </button>
                </div>

                <div className="modal-body bp-chrome-import-body">
                    {phase.kind === 'loading' && (
                        <div className="bp-chrome-import-status" role="status">
                            <Loader2 size={20} className="bp-chrome-import-spinner" aria-hidden="true" />
                            <span>{t('browserPane.chromeImport.loading')}</span>
                        </div>
                    )}

                    {phase.kind === 'success' && (
                        <div className="bp-chrome-import-success">
                            <div className="bp-chrome-import-success-icon" aria-hidden="true">
                                <CheckCircle2 size={28} />
                            </div>
                            <h4 className="bp-chrome-import-success-title">{t('browserPane.chromeImport.successTitle')}</h4>
                            <p className="bp-chrome-import-success-summary">
                                {(phase.result.importedHistoryCount ?? 0) > 0 && phase.result.importedSites.length > 0
                                    ? t.plural('browserPane.chromeImport.successSummaryWithHistory', phase.result.importedSites.length)
                                    : (phase.result.importedHistoryCount ?? 0) > 0 && phase.result.importedSites.length === 0
                                        ? t.plural('browserPane.chromeImport.successHistoryOnly', phase.result.importedHistoryCount ?? 0)
                                        : t.plural('browserPane.chromeImport.successSummary', phase.result.importedSites.length)}
                            </p>
                            <div className="bp-chrome-import-footer">
                                <button
                                    type="button"
                                    className={phase.result.hasGoogle ? 'btn-secondary' : 'btn-primary'}
                                    onClick={handleClose}
                                >
                                    {t('browserPane.chromeImport.done')}
                                </button>
                                {phase.result.hasGoogle && (
                                    <button
                                        type="button"
                                        className="btn-primary"
                                        onClick={() => {
                                            handleClose();
                                            api.openTab('https://mail.google.com').catch((err) =>
                                                log.ui.error('Browser pane: open Gmail failed', err),
                                            );
                                        }}
                                    >
                                        <ExternalLink size={14} aria-hidden="true" />
                                        {t('browserPane.chromeImport.openGmail')}
                                    </button>
                                )}
                            </div>
                        </div>
                    )}

                    {phase.kind !== 'loading' && phase.kind !== 'success' && (
                        <>
                            {hasImportableSites && (
                                <p className="bp-chrome-import-subtitle">
                                    {t('browserPane.chromeImport.subtitle')}
                                </p>
                            )}

                            {importStatus?.lastImportedAt != null && (
                                <p className="bp-chrome-import-synced">
                                    {importStatus.profileName
                                        ? t('browserPane.chromeImport.lastSyncedFrom', { profile: importStatus.profileName })
                                        : t('browserPane.chromeImport.lastSynced')}
                                </p>
                            )}

                            {showProfilePicker && activePreview && (
                                <div className="bp-chrome-import-profile">
                                    <label className="bp-chrome-import-profile-label" htmlFor={profileSelectId}>
                                        {t('browserPane.chromeImport.profileLabel')}
                                    </label>
                                    <select
                                        id={profileSelectId}
                                        className="bp-chrome-import-select"
                                        value={activePreview.selectedProfile ?? ''}
                                        disabled={isImporting}
                                        onChange={(e) => {
                                            void loadPreview(e.target.value, activePreview);
                                        }}
                                    >
                                        {activePreview.profiles.map((profile) => (
                                            <option key={profile.dir} value={profile.dir}>
                                                {profile.emails && profile.emails.length > 0
                                                    ? `${profile.name} (${profile.emails.join(', ')})`
                                                    : profile.name}
                                            </option>
                                        ))}
                                    </select>
                                </div>
                            )}

                            {phase.kind === 'error' && (
                                <div className="bp-chrome-import-error" role="alert">
                                    <AlertCircle size={15} className="bp-chrome-import-error-icon" aria-hidden="true" />
                                    <span>{phase.message}</span>
                                </div>
                            )}

                            {emptyReason && (
                                <div className="bp-chrome-import-empty">
                                    <p>{emptyReason}</p>
                                </div>
                            )}

                            {hasImportableSites && activePreview && (
                                <>
                                    <div className="bp-chrome-import-controls">
                                        <div className="bp-chrome-import-search">
                                            <Search size={14} className="bp-chrome-import-search-icon" aria-hidden="true" />
                                            <input
                                                type="search"
                                                className="bp-chrome-import-search-input"
                                                aria-label={t('browserPane.chromeImport.searchLabel')}
                                                placeholder={t('browserPane.chromeImport.searchPlaceholder')}
                                                value={search}
                                                disabled={isImporting}
                                                onChange={(e) => setSearch(e.target.value)}
                                            />
                                        </div>
                                        <button
                                            type="button"
                                            className="btn-secondary bp-chrome-import-toggle"
                                            disabled={isImporting || filteredSites.length === 0}
                                            onClick={toggleAllFiltered}
                                        >
                                            {t(allFilteredSelected ? 'browserPane.chromeImport.clear' : 'browserPane.chromeImport.selectAll')}
                                        </button>
                                    </div>

                                    <div
                                        className="bp-chrome-import-list"
                                        role="group"
                                        aria-label={t('browserPane.chromeImport.sitesLabel')}
                                    >
                                        {filteredSites.length === 0 ? (
                                            <p className="bp-chrome-import-no-matches">
                                                {t('browserPane.chromeImport.noMatches')}
                                            </p>
                                        ) : (
                                            filteredSites.map((site) => {
                                                const checked = selectedSites.has(site.site);
                                                const isExisting = alreadyInGaia.has(site.site);
                                                const highlighted = initialFocusGoogle && site.isGoogle;
                                                return (
                                                    <label
                                                        key={site.site}
                                                        className={`bp-chrome-import-row${highlighted ? ' is-highlighted' : ''}${isExisting && !checked ? ' is-already-imported' : ''}`}
                                                    >
                                                        <input
                                                            type="checkbox"
                                                            className="bp-chrome-import-checkbox"
                                                            checked={checked}
                                                            disabled={isImporting}
                                                            onChange={() => toggleSite(site.site)}
                                                        />
                                                        <span className="bp-chrome-import-site-main">
                                                            <span
                                                                className="bp-chrome-import-site-name"
                                                                dir={site.isGoogle ? undefined : 'ltr'}
                                                            >
                                                                {site.isGoogle
                                                                    ? t('browserPane.chromeImport.googleLabel')
                                                                    : site.site}
                                                            </span>
                                                            {site.isGoogle && (
                                                                <span className="bp-chrome-import-badge">
                                                                    {t('browserPane.chromeImport.googleBadge')}
                                                                </span>
                                                            )}
                                                            {isExisting && (
                                                                <span className="bp-chrome-import-saved-badge">
                                                                    {t('browserPane.chromeImport.alreadyInGaia')}
                                                                </span>
                                                            )}
                                                        </span>
                                                        <span className="bp-chrome-import-count">
                                                            {t.plural('browserPane.chromeImport.cookiesSaved', site.cookieCount)}
                                                        </span>
                                                    </label>
                                                );
                                            })
                                        )}
                                    </div>
                                </>
                            )}

                            {canImportHistory && (
                                <label className="bp-chrome-import-option">
                                    <input
                                        type="checkbox"
                                        className="bp-chrome-import-checkbox"
                                        checked={includeHistory}
                                        disabled={isImporting}
                                        onChange={(e) => setIncludeHistory(e.target.checked)}
                                    />
                                    <span className="bp-chrome-import-option-label">
                                        {t('browserPane.chromeImport.historyOption')}
                                    </span>
                                    <span className="bp-chrome-import-option-hint">
                                        {importStatus?.lastImportedAt != null && importStatus.historyImportedCount > 0
                                            ? t.plural('browserPane.chromeImport.historyAlreadyImported', importStatus.historyImportedCount)
                                            : t('browserPane.chromeImport.historyHint')}
                                    </span>
                                </label>
                            )}

                            {googleSelected && !isImporting && (
                                <div className="bp-chrome-import-warning" role="note">
                                    <AlertTriangle size={14} className="bp-chrome-import-warning-icon" aria-hidden="true" />
                                    <span>{t('browserPane.chromeImport.googleSessionWarning')}</span>
                                </div>
                            )}

                            {hasImportableSites && activePreview && selectedSites.size > 0 && (
                                isImporting ? (
                                    <div className="bp-chrome-import-waiting" role="status">
                                        <Loader2 size={14} className="bp-chrome-import-spinner" aria-hidden="true" />
                                        <span>{t('browserPane.chromeImport.importing')}</span>
                                    </div>
                                ) : (
                                    <p className="bp-chrome-import-hint">
                                        {(() => {
                                            const activeProfile = activePreview?.profiles.find(
                                                (p) => p.dir === activePreview.selectedProfile,
                                            );
                                            const baseHint = t('browserPane.chromeImport.keychainHint');
                                            return activeProfile?.keychainService &&
                                                activeProfile.keychainService !== 'Chrome Safe Storage'
                                                ? baseHint.replace('Chrome Safe Storage', activeProfile.keychainService)
                                                : baseHint;
                                        })()}
                                    </p>
                                )
                            )}

                            <div className="bp-chrome-import-footer">
                                {!canImportAnything && emptyReason && phase.kind !== 'error' ? (
                                    <button type="button" className="btn-primary" onClick={handleClose}>
                                        {t('browserPane.chromeImport.close')}
                                    </button>
                                ) : (
                                    <>
                                        <button
                                            type="button"
                                            className="btn-secondary"
                                            disabled={isImporting}
                                            onClick={handleClose}
                                        >
                                            {t('browserPane.chromeImport.cancel')}
                                        </button>
                                        {phase.kind === 'error' ? (
                                            <button
                                                type="button"
                                                className="btn-primary"
                                                disabled={canImportAnything && !hasSelection}
                                                onClick={() => {
                                                    if (canImportAnything) void startImport();
                                                    else void loadPreview(activePreview?.selectedProfile ?? undefined, activePreview);
                                                }}
                                            >
                                                {t('browserPane.chromeImport.tryAgain')}
                                            </button>
                                        ) : canImportAnything ? (
                                            <button
                                                type="button"
                                                className="btn-primary"
                                                disabled={isImporting || !hasSelection}
                                                onClick={() => void startImport()}
                                            >
                                                {historyOnlyMode || !hasImportableSites
                                                    ? t('browserPane.chromeImport.importHistoryOnly')
                                                    : effectiveIncludeHistory
                                                        ? t.plural('browserPane.chromeImport.importWithHistory', selectedSites.size)
                                                        : t.plural('browserPane.chromeImport.importAction', selectedSites.size)}
                                            </button>
                                        ) : null}
                                    </>
                                )}
                            </div>
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}
