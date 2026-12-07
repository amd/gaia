// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Download, KeyRound, LogOut, PanelTopOpen, Search, X } from 'lucide-react';
import { Popover } from '../Popover';
import { log } from '../../utils/logger';
import { useT } from '../../i18n/useT';
import { ChromeLoginImportModal } from './ChromeLoginImportModal';
import type { GaiaBrowserPaneAPI, SignedInSite } from '../../../services/browser-pane/contract';

function run(what: string, call: Promise<unknown>): void {
    call.catch((err) => log.ui.error(`Browser pane: ${what} failed`, err));
}

function matchesSiteFilter(site: SignedInSite, query: string, googleLabel: string): boolean {
    if (!query) return true;
    if (site.site.toLowerCase().includes(query)) return true;
    if (site.site === 'google.com') {
        return (
            googleLabel.toLowerCase().includes(query) ||
            'gmail.com'.includes(query) ||
            'google'.includes(query)
        );
    }
    return false;
}

export interface SignedInSitesMenuProps {
    api: GaiaBrowserPaneAPI;
    activeUrl: string | null;
    onOpenChromeImport?: () => void;
    importSupported?: boolean;
}

/** Sites with saved cookies in the browser pane session: inspect, open, or sign out. */
export function SignedInSitesMenu({ api, activeUrl, onOpenChromeImport, importSupported }: SignedInSitesMenuProps) {
    const [open, setOpen] = useState(false);
    const [sites, setSites] = useState<SignedInSite[]>([]);
    const [filter, setFilter] = useState('');
    const [confirmSignOut, setConfirmSignOut] = useState<string | null>(null);
    const [lazySupported, setLazySupported] = useState<boolean | null>(null);
    const [localImportOpen, setLocalImportOpen] = useState(false);
    const anchor = useRef<HTMLButtonElement>(null);
    const seq = useRef(0);
    const alive = useRef(true);
    // Keep stable so Popover does not refocus its first item while typing in search.
    const close = useCallback(() => {
        setOpen(false);
        setFilter('');
        setConfirmSignOut(null);
    }, []);
    const t = useT();
    const hasChromePreview = typeof api.previewChromeLogins === 'function';
    const effectiveSupported = importSupported !== undefined ? importSupported : lazySupported;
    const canShowImport = hasChromePreview && effectiveSupported !== false;

    useEffect(() => {
        alive.current = true;
        return () => {
            alive.current = false;
        };
    }, []);

    useEffect(() => {
        if (!open) {
            setFilter('');
            setConfirmSignOut(null);
        }
    }, [open]);

    const refresh = useCallback(() => {
        const callId = ++seq.current;
        api.listSignedInSites().then(
            (list) => {
                if (alive.current && seq.current === callId) setSites(list);
            },
            (err) => log.ui.error('Browser pane: list signed-in sites failed', err),
        );
    }, [api]);

    useEffect(() => {
        refresh();
    }, [refresh, activeUrl]);

    useEffect(() => {
        if (open) refresh();
    }, [open, refresh]);

    useEffect(() => {
        if (!open || sites.length > 0 || importSupported !== undefined || lazySupported !== null || !hasChromePreview) return;
        api.previewChromeLogins()
            .then((preview) => {
                if (alive.current) setLazySupported(Boolean(preview?.supported));
            })
            .catch((err) => {
                log.ui.warn('Browser pane: browser import availability check failed', err);
            });
    }, [open, sites.length, importSupported, lazySupported, hasChromePreview, api]);

    useEffect(() => {
        if (typeof api.onSignedInSitesChanged !== 'function') return;
        return api.onSignedInSitesChanged(() => refresh());
    }, [api, refresh]);

    const signOut = (site: string) => {
        setConfirmSignOut(null);
        const callId = ++seq.current;
        api.signOutSite(site).then(
            (remaining) => {
                if (alive.current && seq.current === callId) setSites(remaining);
            },
            (err) => log.ui.error('Browser pane: sign out site failed', err),
        );
    };

    const handleOpenImport = () => {
        close();
        if (onOpenChromeImport) onOpenChromeImport();
        else setLocalImportOpen(true);
    };

    const showSearch = sites.length > 6;
    const query = showSearch ? filter.trim().toLowerCase() : '';
    const googleLabel = t('browserPane.chromeImport.googleLabel');
    const filteredSites = query ? sites.filter((s) => matchesSiteFilter(s, query, googleLabel)) : sites;

    return (
        <div className="bp-menu">
            <button
                ref={anchor}
                type="button"
                className={`btn-icon-sm${open || sites.length > 0 ? ' active' : ''}`}
                aria-label={t('browserPane.signedInSites')}
                aria-expanded={open}
                title={sites.length > 0 ? t('browserPane.signedInSitesCount', { n: sites.length }) : t('browserPane.signedInSites')}
                onClick={() => setOpen((o) => !o)}
            >
                <KeyRound size={15} />
            </button>
            <Popover open={open} onClose={close} anchor={anchor} label={t('browserPane.signedInSites')} placement="below" align="end">
                <div className="bp-signed-sites-header">
                    <span className="bp-signed-sites-title">{t('browserPane.signedInSites')}</span>
                    {sites.length > 0 && <span className="bp-signed-sites-count">{sites.length}</span>}
                </div>
                {showSearch && (
                    <div className="bp-signed-sites-search">
                        <Search size={13} className="bp-signed-sites-search-icon" aria-hidden="true" />
                        <input
                            type="search"
                            className="bp-signed-sites-search-input"
                            value={filter}
                            onChange={(e) => {
                                setFilter(e.target.value);
                                setConfirmSignOut(null);
                            }}
                            placeholder={t('browserPane.signedInSitesSearch')}
                            aria-label={t('browserPane.signedInSitesSearch')}
                        />
                    </div>
                )}
                {sites.length === 0 ? (
                    <>
                        <p className="bp-signed-sites-empty">{t('browserPane.signedInSitesEmpty')}</p>
                        {canShowImport && (
                            <button type="button" className="bp-signed-sites-import-btn" onClick={handleOpenImport}>
                                <Download size={14} aria-hidden="true" />
                                <span>{t('browserPane.chromeImport.action')}</span>
                            </button>
                        )}
                    </>
                ) : (
                    <div className="bp-signed-sites-list">
                        {filteredSites.length === 0 ? (
                            <p className="bp-signed-sites-empty">{t('browserPane.signedInSitesNoMatches')}</p>
                        ) : (
                            filteredSites.map((s) => {
                                const isGoogle = s.site === 'google.com';
                                const isConfirming = confirmSignOut === s.site;
                                return (
                                    <div
                                        key={s.site}
                                        className="bp-signed-site"
                                        role="group"
                                        aria-label={t('browserPane.signedInSiteNamed', { site: s.site })}
                                    >
                                        <span className="bp-signed-site-name" dir={isGoogle ? undefined : 'ltr'}>
                                            {isGoogle ? googleLabel : s.site}
                                        </span>
                                        <div className="bp-signed-site-actions">
                                            {isConfirming ? (
                                                <>
                                                    <button
                                                        type="button"
                                                        className="bp-chip bp-chip-danger"
                                                        aria-label={t('browserPane.confirmSignOutNamed', { site: s.site })}
                                                        onClick={() => signOut(s.site)}
                                                    >
                                                        {t('browserPane.confirmSignOut')}
                                                    </button>
                                                    <button
                                                        type="button"
                                                        className="btn-icon-sm"
                                                        aria-label={t('browserPane.cancelSignOut')}
                                                        title={t('browserPane.cancelSignOut')}
                                                        onClick={() => setConfirmSignOut(null)}
                                                    >
                                                        <X size={13} aria-hidden="true" />
                                                    </button>
                                                </>
                                            ) : (
                                                <>
                                                    <button
                                                        type="button"
                                                        className="btn-icon-sm"
                                                        aria-label={t('browserPane.openInPane')}
                                                        title={t('browserPane.openInPane')}
                                                        onClick={() => {
                                                            close();
                                                            run('open signed-in site', api.openTab(s.url));
                                                        }}
                                                    >
                                                        <PanelTopOpen size={14} aria-hidden="true" />
                                                    </button>
                                                    <button
                                                        type="button"
                                                        className="btn-icon-sm"
                                                        aria-label={t('browserPane.signOut')}
                                                        title={t('browserPane.signOut')}
                                                        onClick={() => setConfirmSignOut(s.site)}
                                                    >
                                                        <LogOut size={14} aria-hidden="true" />
                                                    </button>
                                                </>
                                            )}
                                        </div>
                                    </div>
                                );
                            })
                        )}
                    </div>
                )}
            </Popover>
            {hasChromePreview && !onOpenChromeImport && (
                <ChromeLoginImportModal
                    open={localImportOpen}
                    onClose={() => setLocalImportOpen(false)}
                    api={api}
                    onImported={() => refresh()}
                />
            )}
        </div>
    );
}
