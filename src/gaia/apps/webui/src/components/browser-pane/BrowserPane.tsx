// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The browser pane: a docked, resizable browser beside the chat, desktop app
 * only. Pages live in Electron main as native views; this component draws the
 * toolbar and a placeholder, and tells main where the placeholder is. While
 * an app overlay is open the live page hides and a still frame of it shows.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Download } from 'lucide-react';
import { GaiaBrowserIcon } from './GaiaBrowserIcon';
import { useBrowserPaneStore, useBrowserPaneOpen, browserPaneApi, connectBrowserPane, clampPaneWidth, PANE_DEFAULT_WIDTH, PANE_MAX_WIDTH, PANE_MIN_WIDTH } from '../../stores/browserPaneStore';
import { useChatStore } from '../../stores/chatStore';
import { selectPromptingSessionIds, useNotificationStore } from '../../stores/notificationStore';
import { useAppOverlayOpen } from '../../hooks/useAppOverlayOpen';
import { isEscapeClaimed } from '../../hooks/useEscapeToClose';
import { useDockedResize } from '../../hooks/useDockedResize';
import { formatShortcut } from '../../utils/platform';
import { log } from '../../utils/logger';
import { useT, type Translate } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/registry';
import { usePickedElementsStore } from '../../stores/pickedElementsStore';
import { AgentStrip, BrowserToolbar, PickStrip, TOGGLE_SHORTCUT } from './BrowserToolbar';
import { ChromeLoginImportModal } from './ChromeLoginImportModal';
import { PageDialogBar } from './PageDialogBar';
import type { ChatKey, GaiaBrowserPaneAPI, PaneNotice, PaneState, TabState } from '../../../services/browser-pane/contract';
import './BrowserPane.css';

type ChromeImportModalState =
    | { open: false }
    | { open: true; initialFocusGoogle: boolean };

function isShortcut(e: KeyboardEvent, key: string): boolean {
    return (e.ctrlKey || e.metaKey) && e.shiftKey && !e.altKey && e.key.toLowerCase() === key;
}

/** Mounted with the chat in the desktop app; renders the chat's pane while it is open. */
export function BrowserPane({ api }: { api: GaiaBrowserPaneAPI }) {
    const chat = useChatStore((s) => s.currentSessionId);
    const open = useBrowserPaneOpen();
    const pane = useBrowserPaneStore((s) => s.pane);

    useEffect(() => connectBrowserPane(api), [api]);

    // Main shows this chat's tabs, and only this chat's agent may use the pane.
    useEffect(() => {
        api.setView(chat, open);
    }, [api, chat, open]);
    useEffect(() => () => api.setView(useChatStore.getState().currentSessionId, false), [api]);

    useEffect(() => api.onPicked((event) => usePickedElementsStore.getState().applyPick(event)), [api]);

    // The shortcuts work from the app and, through main, from inside a pane page.
    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if (isShortcut(e, 'b')) {
                e.preventDefault();
                useBrowserPaneStore.getState().toggle();
            } else if (isShortcut(e, 's')) {
                e.preventDefault();
                useBrowserPaneStore.getState().setOpen(true);
                api.togglePicking().catch((err) => log.ui.warn('Could not start selecting an element', err));
            }
        };
        window.addEventListener('keydown', onKey);
        const off = api.onCommand((command) => {
            if (command.kind === 'toggle') useBrowserPaneStore.getState().toggle();
            // An agent's page shows in its own chat only; the user may have switched away since.
            else if (command.kind === 'show' && command.chat === useChatStore.getState().currentSessionId) useBrowserPaneStore.getState().setOpen(true);
        });
        return () => {
            window.removeEventListener('keydown', onKey);
            off();
        };
    }, [api]);

    // Main's state lags a chat switch by one push; until it names this chat, show nothing.
    const active = pane && pane.chat === chat ? pane.tabs.find((t) => t.id === pane.activeTabId) : undefined;
    if (!open || !pane || !active) return null;
    return <OpenPane api={api} pane={pane} active={active} />;
}

/** True while GAIA waits for an approval or an answer in this chat. */
function useNeedsUser(chat: ChatKey): boolean {
    const awaiting = useChatStore((s) => chat !== null && chat in s.awaitingBySession);
    const prompting = useNotificationStore((s) => chat !== null && selectPromptingSessionIds(s).includes(chat));
    return awaiting || prompting;
}

function OpenPane({ api, pane, active }: { api: GaiaBrowserPaneAPI; pane: PaneState; active: TabState }) {
    const width = useBrowserPaneStore((s) => s.width);
    const setWidth = useBrowserPaneStore((s) => s.setWidth);
    const setOpen = useBrowserPaneStore((s) => s.setOpen);
    const turnRunning = useChatStore((s) => pane.chat !== null
        && (s.runningSessionIds.includes(pane.chat) || (s.isStreaming && s.currentSessionId === pane.chat)));
    const [full, setFull] = useState(false);
    const needsUser = useNeedsUser(pane.chat);
    const overlayOpen = useAppOverlayOpen();
    const viewportRef = useRef<HTMLDivElement>(null);
    const addressRef = useRef<HTMLInputElement>(null);
    const [frozen, setFrozen] = useState<string | null>(null);
    const hasChromePreview = typeof api.previewChromeLogins === 'function';
    const [chromeImportSupported, setChromeImportSupported] = useState<boolean>(() => {
        if (!hasChromePreview) return false;
        const titleBar = typeof window !== 'undefined' ? window.gaiaWindow?.titleBar : undefined;
        if (titleBar && titleBar !== 'mac') return false;
        return true;
    });
    const [importModal, setImportModal] = useState<ChromeImportModalState>({ open: false });
    const [signedInCount, setSignedInCount] = useState<number | null>(null);
    const signedInSeqRef = useRef(0);
    const aliveRef = useRef(true);
    const t = useT();
    const resize = useDockedResize({
        width,
        setWidth,
        clamp: clampPaneWidth,
        min: PANE_MIN_WIDTH,
        max: PANE_MAX_WIDTH,
        defaultWidth: PANE_DEFAULT_WIDTH,
    });

    const refreshSignedInCount = useCallback(() => {
        if (typeof api.listSignedInSites !== 'function') return;
        const callId = ++signedInSeqRef.current;
        api.listSignedInSites()
            .then((sites) => {
                if (aliveRef.current && signedInSeqRef.current === callId) {
                    setSignedInCount(sites.length);
                }
            })
            .catch((err) => {
                log.ui.warn('Browser pane: list signed-in sites failed', err);
            });
    }, [api]);

    useEffect(() => {
        aliveRef.current = true;
        refreshSignedInCount();
        const off = typeof api.onSignedInSitesChanged === 'function'
            ? api.onSignedInSitesChanged(() => refreshSignedInCount())
            : undefined;
        return () => {
            aliveRef.current = false;
            off?.();
        };
    }, [api, refreshSignedInCount]);

    useEffect(() => {
        if (!hasChromePreview) {
            setChromeImportSupported(false);
            return;
        }
        let current = true;
        api.previewChromeLogins()
            .then((preview) => {
                if (current) setChromeImportSupported(Boolean(preview?.supported));
            })
            .catch((err) => {
                log.ui.warn('Browser pane: Chrome import availability check failed', err);
            });
        return () => {
            current = false;
        };
    }, [api, hasChromePreview]);

    const openChromeImport = useCallback((initialFocusGoogle = false) => {
        setImportModal({ open: true, initialFocusGoogle });
    }, []);

    const closeChromeImport = useCallback(() => {
        setImportModal({ open: false });
    }, []);
    useLayoutEffect(() => {
        const el = viewportRef.current;
        if (!el) return;
        const report = () => {
            const r = el.getBoundingClientRect();
            api.setBounds({ x: r.x, y: r.y, width: r.width, height: r.height });
        };
        report();
        const observer = new ResizeObserver(report);
        observer.observe(el);
        window.addEventListener('resize', report);
        return () => {
            observer.disconnect();
            window.removeEventListener('resize', report);
        };
    }, [api]);

    useEffect(() => {
        let current = true;
        api.setOccluded(overlayOpen)
            .then((frame) => {
                if (current) setFrozen(overlayOpen ? frame : null);
            })
            .catch((err) => log.ui.error('Could not hide the browser page under an overlay', err));
        return () => {
            current = false;
        };
    }, [api, overlayOpen]);

    // Toasts and the update chip are fixed to the window; this keeps them clear of the native page.
    useEffect(() => {
        const root = document.documentElement;
        root.style.setProperty('--browser-pane-inset', `${resize.width}px`);
        return () => {
            root.style.removeProperty('--browser-pane-inset');
        };
    }, [resize.width]);

    // Not an overlay layer: that would hide the native page, which is what full view shows.
    useEffect(() => {
        if (!full) return;
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== 'Escape' || isEscapeClaimed(e)) return;
            e.preventDefault();
            setFull(false);
        };
        // Capture: before the chat's own Escape, which stops the reply.
        window.addEventListener('keydown', onKey, true);
        const off = api.onCommand((command) => {
            if (command.kind === 'escape') setFull(false);
        });
        // A picked element lands above the message box.
        const offPicked = api.onPicked(() => setFull(false));
        return () => {
            window.removeEventListener('keydown', onKey, true);
            off();
            offPicked();
        };
    }, [api, full]);

    // The prompt is in the chat, which full view covers.
    useEffect(() => {
        if (needsUser) setFull(false);
    }, [needsUser]);

    useEffect(() => {
        if (active.url === null) addressRef.current?.focus();
    }, [active.id, active.url]);

    return (
        <aside className={`browser-pane${full ? ' is-full' : ''}`} style={{ width: resize.width }} aria-label={t('browserPane.label')}>
            <div
                className={`bp-resize${resize.dragging ? ' is-dragging' : ''}`}
                aria-label={t('browserPane.resize')}
                {...resize.separatorProps}
            />
            <BrowserToolbar
                pane={pane}
                api={api}
                onClosePane={() => setOpen(false)}
                addressRef={addressRef}
                onOpenChromeImport={chromeImportSupported ? () => openChromeImport(false) : undefined}
                importSupported={chromeImportSupported}
                full={full}
                onToggleFull={needsUser ? undefined : () => setFull((f) => !f)}
            />
            {pane.picking ? <PickStrip api={api} /> : <AgentStrip tab={active} api={api} turnRunning={turnRunning} />}
            {active.dialog && <PageDialogBar tab={active} api={api} />}
            {active.notice && (
                <NoticeBar
                    notice={active.notice}
                    t={t}
                    onOpenChromeImport={chromeImportSupported ? () => openChromeImport(true) : undefined}
                />
            )}
            <div ref={viewportRef} className="bp-viewport">
                {frozen && <img className="bp-frozen" src={frozen} alt="" aria-hidden="true" />}
                {active.url === null && !frozen && (
                    <NewTabPage
                        pane={pane}
                        onOpen={(url) => {
                            api.navigate(active.id, url).catch((err) => log.ui.error('Browser pane: navigate failed', err));
                        }}
                        onOpenChromeImport={chromeImportSupported && signedInCount === 0 ? () => openChromeImport(false) : undefined}
                    />
                )}
            </div>
            {hasChromePreview && (
                <ChromeLoginImportModal
                    open={importModal.open}
                    onClose={closeChromeImport}
                    api={api}
                    onImported={refreshSignedInCount}
                    initialFocusGoogle={importModal.open ? importModal.initialFocusGoogle : false}
                />
            )}
        </aside>
    );
}

const PERMISSION_NAMES: Record<string, MessageKey> = {
    media: 'browserPane.permission.media',
    geolocation: 'browserPane.permission.geolocation',
    notifications: 'browserPane.permission.notifications',
};

function noticeText(notice: PaneNotice, t: Translate): string {
    switch (notice.kind) {
        case 'blocked':
            return notice.message;
        case 'load-failed':
            return t('browserPane.notice.loadFailed', { url: notice.url, message: notice.message });
        case 'permission-denied': {
            const known = PERMISSION_NAMES[notice.permission];
            return t('browserPane.notice.permissionDenied', {
                what: known ? { ref: known } : notice.permission,
                origin: notice.origin || { ref: 'browserPane.notice.thisPage' },
            });
        }
        case 'auth-blocked':
            return t('browserPane.notice.googleSigninRejected');
    }
}

function NoticeBar({
    notice,
    t,
    onOpenChromeImport,
}: {
    notice: PaneNotice;
    t: Translate;
    onOpenChromeImport?: () => void;
}) {
    return (
        <div className={`bp-notice is-${notice.kind}`} role={notice.kind === 'load-failed' ? 'alert' : 'status'}>
            <span>{noticeText(notice, t)}</span>
            {notice.kind === 'auth-blocked' && onOpenChromeImport && (
                <button type="button" className="bp-chip" onClick={onOpenChromeImport}>
                    {t('browserPane.chromeImport.actionGoogle')}
                </button>
            )}
        </div>
    );
}

function NewTabPage({
    pane,
    onOpen,
    onOpenChromeImport,
}: {
    pane: PaneState;
    onOpen: (url: string) => void;
    onOpenChromeImport?: () => void;
}) {
    const t = useT();
    return (
        <div className="bp-newtab">
            <h2 className="bp-newtab-title">{t('browserPane.newTab')}</h2>
            {pane.recent.length === 0 ? (
                <p className="bp-newtab-empty">{t('browserPane.newTabEmpty')}</p>
            ) : (
                <ul className="bp-recent" aria-label={t('browserPane.recent')}>
                    {pane.recent.map((page) => (
                        <li key={page.url}>
                            <button type="button" className="bp-recent-item" onClick={() => onOpen(page.url)} title={page.url}>
                                <span className="bp-recent-title">{page.title}</span>
                                <span className="bp-recent-url" dir="ltr">{page.url}</span>
                            </button>
                        </li>
                    ))}
                </ul>
            )}
            {onOpenChromeImport && (
                <div className="bp-newtab-actions">
                    <button type="button" className="bp-newtab-import" onClick={onOpenChromeImport}>
                        <Download size={14} aria-hidden="true" />
                        {t('browserPane.chromeImport.action')}
                    </button>
                </div>
            )}
        </div>
    );
}

/** The chat header's button that shows or hides the browser pane; nothing outside the desktop app. */
export function BrowserPaneToggle() {
    const open = useBrowserPaneOpen();
    const toggle = useBrowserPaneStore((s) => s.toggle);
    const t = useT();
    if (!browserPaneApi()) return null;
    const name = t(open ? 'browserPane.hide' : 'browserPane.show');
    const label = t.hint(name, formatShortcut(TOGGLE_SHORTCUT));
    return (
        <button
            type="button"
            className={`btn-icon-sm bp-toggle${open ? ' active' : ''}`}
            onClick={toggle}
            aria-label={name}
            aria-pressed={open}
            title={label}
        >
            <GaiaBrowserIcon size={15} />
        </button>
    );
}
