// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Download, KeyRound, LogOut, PanelTopOpen } from 'lucide-react';
import { Popover } from '../Popover';
import { log } from '../../utils/logger';
import { useT } from '../../i18n/useT';
import { ChromeLoginImportModal } from './ChromeLoginImportModal';
import type { GaiaBrowserPaneAPI, SignedInSite } from '../../../services/browser-pane/contract';

function run(what: string, call: Promise<unknown>): void {
    call.catch((err) => log.ui.error(`Browser pane: ${what} failed`, err));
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
    const [lazySupported, setLazySupported] = useState<boolean | null>(null);
    const [localImportOpen, setLocalImportOpen] = useState(false);
    const anchor = useRef<HTMLButtonElement>(null);
    const seq = useRef(0);
    const alive = useRef(true);
    const close = () => setOpen(false);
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
        if (!open || importSupported !== undefined || lazySupported !== null || !hasChromePreview) return;
        api.previewChromeLogins()
            .then((preview) => {
                if (alive.current) setLazySupported(Boolean(preview?.supported));
            })
            .catch((err) => {
                log.ui.warn('Browser pane: Chrome import availability check failed', err);
            });
    }, [open, importSupported, lazySupported, hasChromePreview, api]);

    useEffect(() => {
        if (typeof api.onSignedInSitesChanged !== 'function') return;
        return api.onSignedInSitesChanged(() => refresh());
    }, [api, refresh]);

    const signOut = (site: string) => {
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
                <div className="popover-heading">{t('browserPane.signedInSites')}</div>
                {sites.length === 0 && (
                    <p className="bp-signed-sites-empty">{t('browserPane.signedInSitesEmpty')}</p>
                )}
                {sites.map((s) => (
                    <div key={s.site} className="bp-signed-site" role="group" aria-label={t('browserPane.signedInSiteNamed', { site: s.site })}>
                        <div className="bp-signed-site-head">
                            <span className="bp-signed-site-name" dir="ltr">{s.site}</span>
                            <span className="bp-signed-site-count">{t('browserPane.signedInSiteCookies', { n: s.cookieCount })}</span>
                        </div>
                        <div className="bp-signed-site-actions">
                            <button
                                type="button"
                                className="bp-chip"
                                onClick={() => {
                                    close();
                                    run('open signed-in site', api.openTab(s.url));
                                }}
                            >
                                <PanelTopOpen size={12} aria-hidden="true" /> {t('browserPane.openInPane')}
                            </button>
                            <button
                                type="button"
                                className="bp-chip"
                                onClick={() => signOut(s.site)}
                            >
                                <LogOut size={12} aria-hidden="true" /> {t('browserPane.signOut')}
                            </button>
                        </div>
                    </div>
                ))}
                {canShowImport && (
                    <>
                        {sites.length > 0 && <div className="popover-divider" />}
                        <button type="button" className="popover-item" onClick={handleOpenImport}>
                            <Download size={14} aria-hidden="true" />
                            <span className="popover-item-body">
                                <span className="popover-item-title">{t('browserPane.chromeImport.action')}</span>
                            </span>
                        </button>
                    </>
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
