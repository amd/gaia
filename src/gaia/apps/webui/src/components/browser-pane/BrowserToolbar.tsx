// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type RefObject } from 'react';
import { ArrowLeft, ArrowRight, Download, Ellipsis, Eraser, ExternalLink, KeyRound, Lock, LockOpen, Maximize2, Minimize2, MonitorSmartphone, PanelRight, Plus, RotateCcwSquare, RotateCw, Server, SquareCode, SquareDashedMousePointer, X } from 'lucide-react';
import { Popover } from '../Popover';
import { CLAIMS_ESCAPE, useEscapeToClose } from '../../hooks/useEscapeToClose';
import { log } from '../../utils/logger';
import { formatShortcut } from '../../utils/platform';
import { normalizeAddress, shownAddress } from './address';
import { useT } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/registry';
import { DevServersMenu, isRunning } from './DevServersMenu';
import { SignedInSitesMenu } from './SignedInSitesMenu';
import type { PanelProps } from './panelProps';
import type { GaiaBrowserPaneAPI, HistoryEntry, PaneState, TabState, ViewportChoice } from '../../../services/browser-pane/contract';

export const TOGGLE_SHORTCUT = 'Mod+Shift+B';
export const PICK_SHORTCUT = 'Mod+Shift+S';

/** Run a pane call; its failure is a bug or a closed tab, so it is logged rather than shown. */
function run(what: string, call: Promise<unknown>): void {
    call.catch((err) => log.ui.error(`Browser pane: ${what} failed`, err));
}

interface BrowserToolbarProps {
    pane: PaneState;
    api: GaiaBrowserPaneAPI;
    onClosePane: () => void;
    addressRef: RefObject<HTMLInputElement | null>;
    onOpenChromeImport?: () => void;
    importSupported?: boolean;
    /** The pane fills the window. */
    full: boolean;
    /** Unset while GAIA waits for an answer in the chat full view would cover. */
    onToggleFull?: () => void;
}

export function BrowserToolbar({ pane, api, onClosePane, addressRef, onOpenChromeImport, importSupported, full, onToggleFull }: BrowserToolbarProps) {
    const active = pane.tabs.find((tab) => tab.id === pane.activeTabId) as TabState;
    const hasPage = active.url !== null;
    const t = useT();
    return (
        <div className="bp-toolbar">
            <div className="bp-tabs" role="tablist" aria-label={t('browserPane.tabs')}>
                {pane.tabs.map((tab) => {
                    const selected = tab.id === pane.activeTabId;
                    return (
                        <div key={tab.id} className={`bp-tab${selected ? ' is-active' : ''}`}>
                            <button
                                type="button"
                                role="tab"
                                aria-selected={selected}
                                className="bp-tab-title"
                                title={tab.url ?? tab.title}
                                onClick={() => run('select tab', api.selectTab(tab.id))}
                            >
                                {tab.loading && <span className="bp-tab-spinner" aria-hidden="true" />}
                                {tab.control === 'private' && <Lock size={11} aria-label={t('browserPane.private')} />}
                                <span>{tab.title || tab.url || t('browserPane.newTab')}</span>
                            </button>
                            <button
                                type="button"
                                className="bp-tab-close"
                                aria-label={t('browserPane.closeTabNamed', { name: tab.title })}
                                title={t('browserPane.closeTab')}
                                onClick={() => run('close tab', api.closeTab(tab.id))}
                            >
                                <X size={12} />
                            </button>
                        </div>
                    );
                })}
                <button
                    type="button"
                    className="btn-icon-sm bp-new-tab"
                    aria-label={t('browserPane.newTab')}
                    title={t('browserPane.newTab')}
                    onClick={() => run('open tab', api.openTab(null))}
                >
                    <Plus size={14} />
                </button>
            </div>
            <div className="bp-nav">
                <button
                    type="button"
                    className="btn-icon-sm"
                    aria-label={t('browserPane.back')}
                    title={t('browserPane.back')}
                    disabled={!active.canGoBack}
                    onClick={() => run('back', api.history(active.id, 'back'))}
                >
                    <ArrowLeft size={15} />
                </button>
                <button
                    type="button"
                    className="btn-icon-sm"
                    aria-label={t('browserPane.forward')}
                    title={t('browserPane.forward')}
                    disabled={!active.canGoForward}
                    onClick={() => run('forward', api.history(active.id, 'forward'))}
                >
                    <ArrowRight size={15} />
                </button>
                {active.loading ? (
                    <button
                        type="button"
                        className="btn-icon-sm"
                        aria-label={t('browserPane.stopLoading')}
                        title={t('browserPane.stopLoading')}
                        onClick={() => run('stop', api.history(active.id, 'stop'))}
                    >
                        <X size={15} />
                    </button>
                ) : (
                    <button
                        type="button"
                        className="btn-icon-sm"
                        aria-label={t('browserPane.reload')}
                        title={t('browserPane.reload')}
                        disabled={!hasPage}
                        onClick={() => run('reload', api.history(active.id, 'reload'))}
                    >
                        <RotateCw size={15} />
                    </button>
                )}
                <AddressBar
                    key={active.id}
                    tab={active}
                    api={api}
                    inputRef={addressRef}
                    onSubmit={(url) => run('navigate', api.navigate(active.id, url))}
                />
                <button
                    type="button"
                    className={`btn-icon-sm${pane.picking ? ' active' : ''}`}
                    aria-label={t('browserPane.select')}
                    aria-pressed={pane.picking}
                    title={t.hint(t(pane.picking ? 'browserPane.selectStop' : 'browserPane.selectStart'), formatShortcut(PICK_SHORTCUT))}
                    disabled={!hasPage}
                    onClick={() => run('select element', api.togglePicking())}
                >
                    <SquareDashedMousePointer size={15} />
                </button>
                <PaneMenu api={api} pane={pane} tab={active} onOpenChromeImport={onOpenChromeImport} importSupported={importSupported} />
                <button
                    type="button"
                    className="btn-icon-sm"
                    aria-label={t('browserPane.fullView')}
                    aria-pressed={full}
                    title={full ? t.hint(t('browserPane.fullViewExit'), 'Esc') : t('browserPane.fullView')}
                    disabled={!onToggleFull}
                    onClick={onToggleFull}
                >
                    {full ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
                </button>
                <button
                    type="button"
                    className="btn-icon-sm"
                    aria-label={t('browserPane.close')}
                    title={t.hint(t('browserPane.close'), formatShortcut(TOGGLE_SHORTCUT))}
                    onClick={onClosePane}
                >
                    <PanelRight size={15} />
                </button>
            </div>
        </div>
    );
}

function AddressBar({ tab, api, inputRef, onSubmit }: {
    tab: TabState;
    api: GaiaBrowserPaneAPI;
    inputRef: RefObject<HTMLInputElement | null>;
    onSubmit: (url: string) => void;
}) {
    const [draft, setDraft] = useState<string | null>(null);
    const [invalid, setInvalid] = useState(false);
    const [focused, setFocused] = useState(false);
    const [suggestions, setSuggestions] = useState<HistoryEntry[]>([]);
    const [activeIndex, setActiveIndex] = useState(-1);
    const searchSeqRef = useRef(0);
    const t = useT();

    const closeSuggestions = useCallback(() => {
        searchSeqRef.current += 1;
        setSuggestions([]);
        setActiveIndex(-1);
    }, []);

    const dropdownOpen = focused && suggestions.length > 0;
    useEscapeToClose(dropdownOpen, closeSuggestions);

    // After the whole address has replaced the short one, so all of it is selected.
    useLayoutEffect(() => {
        if (focused) inputRef.current?.select();
    }, [focused, inputRef]);

    // A navigation the page made replaces whatever was half-typed.
    useEffect(() => {
        setDraft(null);
        setInvalid(false);
        closeSuggestions();
    }, [tab.url, closeSuggestions]);

    useEffect(() => {
        const query = draft?.trim() ?? '';
        if (!focused || draft === null || query.length === 0 || typeof api.searchHistory !== 'function') {
            closeSuggestions();
            return;
        }
        const callId = ++searchSeqRef.current;
        const timer = setTimeout(() => {
            api.searchHistory?.(query, 6)
                .then((entries) => {
                    if (searchSeqRef.current !== callId) return;
                    setSuggestions(entries ?? []);
                    setActiveIndex(-1);
                })
                .catch((err) => {
                    if (searchSeqRef.current !== callId) return;
                    log.ui.warn('Browser pane: history search failed', err);
                    setSuggestions([]);
                    setActiveIndex(-1);
                });
        }, 80);
        return () => clearTimeout(timer);
    }, [focused, draft, api, closeSuggestions]);

    const selectSuggestion = (url: string) => {
        setDraft(null);
        setInvalid(false);
        closeSuggestions();
        onSubmit(url);
        inputRef.current?.blur();
    };

    const submit = (e: FormEvent) => {
        e.preventDefault();
        const url = normalizeAddress(draft ?? tab.url ?? '');
        if (url === null) {
            setInvalid(true);
            return;
        }
        setDraft(null);
        setInvalid(false);
        closeSuggestions();
        onSubmit(url);
        inputRef.current?.blur();
    };

    return (
        <form className="bp-address" onSubmit={submit} role="search">
            <input
                ref={inputRef}
                type="text"
                className={`bp-address-input${invalid ? ' is-invalid' : ''}`}
                aria-label={t('browserPane.address')}
                aria-invalid={invalid}
                title={invalid ? t('browserPane.addressInvalid') : tab.url ?? undefined}
                placeholder={t('browserPane.addressPlaceholder')}
                dir="ltr"
                spellCheck={false}
                autoComplete="off"
                value={draft ?? (focused ? tab.url ?? '' : shownAddress(tab.url ?? ''))}
                onChange={(e) => {
                    setDraft(e.target.value);
                    setInvalid(false);
                }}
                onFocus={() => setFocused(true)}
                onBlur={() => setFocused(false)}
                onKeyDown={(e) => {
                    if (e.key === 'ArrowDown' && dropdownOpen) {
                        e.preventDefault();
                        setActiveIndex((prev) => (prev + 1) % suggestions.length);
                        return;
                    }
                    if (e.key === 'ArrowUp' && dropdownOpen) {
                        e.preventDefault();
                        setActiveIndex((prev) => (prev <= 0 ? suggestions.length - 1 : prev - 1));
                        return;
                    }
                    if (e.key === 'Enter' && dropdownOpen && activeIndex >= 0 && suggestions[activeIndex]) {
                        e.preventDefault();
                        selectSuggestion(suggestions[activeIndex].url);
                        return;
                    }
                    if (e.key !== 'Escape') return;
                    e.preventDefault();
                    if (dropdownOpen) {
                        closeSuggestions();
                        return;
                    }
                    setDraft(null);
                    setInvalid(false);
                    e.currentTarget.blur();
                }}
                {...CLAIMS_ESCAPE}
            />
            {dropdownOpen && (
                <ul className="bp-suggestions" role="listbox" aria-label={t('browserPane.historySuggestions')}>
                    {suggestions.map((entry, index) => (
                        <li key={entry.url} role="option" aria-selected={index === activeIndex}>
                            <button
                                type="button"
                                tabIndex={-1}
                                className={`bp-suggestion-item${index === activeIndex ? ' is-active' : ''}`}
                                title={entry.url}
                                onMouseDown={(e) => e.preventDefault()}
                                onMouseEnter={() => setActiveIndex(index)}
                                onClick={() => selectSuggestion(entry.url)}
                            >
                                <span className="bp-suggestion-title">{entry.title || entry.url}</span>
                                <span className="bp-suggestion-url" dir="ltr">{entry.url}</span>
                            </button>
                        </li>
                    ))}
                </ul>
            )}
        </form>
    );
}

type MenuPanel = 'actions' | 'responsive' | 'sites' | 'servers';

/** Everything used now and then: some items act at once, the rest open their own panel in the menu's place. */
function PaneMenu({ api, pane, tab, onOpenChromeImport, importSupported }: {
    api: GaiaBrowserPaneAPI;
    pane: PaneState;
    tab: TabState;
    onOpenChromeImport?: () => void;
    importSupported?: boolean;
}) {
    const [panel, setPanel] = useState<MenuPanel | null>(null);
    const open = panel !== null;
    const anchor = useRef<HTMLButtonElement>(null);
    // Stable, so a panel does not refocus its first field on every keystroke.
    const close = useCallback(() => setPanel(null), []);
    const t = useT();
    const size = tab.viewport?.size;
    const running = pane.devServers.filter(isRunning).length;
    return (
        <div className="bp-menu">
            <button
                ref={anchor}
                type="button"
                className={`btn-icon-sm${open || tab.viewport || tab.devToolsOpen || running ? ' active' : ''}`}
                aria-label={t('browserPane.moreActions')}
                aria-expanded={open}
                title={t('browserPane.more')}
                onClick={() => setPanel((p) => (p === null ? 'actions' : null))}
            >
                <Ellipsis size={15} />
            </button>
            <ResponsiveMenu api={api} tab={tab} open={panel === 'responsive'} onClose={close} anchor={anchor} />
            <SignedInSitesMenu api={api} activeUrl={tab.url} onOpenChromeImport={onOpenChromeImport} importSupported={importSupported} open={panel === 'sites'} onClose={close} anchor={anchor} />
            <DevServersMenu api={api} servers={pane.devServers} open={panel === 'servers'} onClose={close} anchor={anchor} />
            <Popover open={panel === 'actions'} onClose={close} anchor={anchor} label={t('browserPane.actions')} placement="below" align="end">
                <button type="button" className="popover-item" disabled={tab.url === null} onClick={() => setPanel('responsive')}>
                    <MonitorSmartphone size={14} aria-hidden="true" />
                    <span className="popover-item-body">
                        <span className="popover-item-title">{t('browserPane.responsive')}</span>
                        {size && <span className="popover-item-note"><bdi dir="ltr">{`${size.width}×${size.height}`}</bdi></span>}
                    </span>
                </button>
                <button
                    type="button"
                    className="popover-item"
                    aria-pressed={tab.devToolsOpen}
                    disabled={tab.url === null}
                    onClick={() => {
                        close();
                        run('developer tools', api.toggleDevTools(tab.id));
                    }}
                >
                    <SquareCode size={14} aria-hidden="true" />
                    <span className="popover-item-body">
                        <span className="popover-item-title">{t(tab.devToolsOpen ? 'browserPane.devToolsHide' : 'browserPane.devToolsShow')}</span>
                    </span>
                </button>
                <button type="button" className="popover-item" onClick={() => setPanel('servers')}>
                    <Server size={14} aria-hidden="true" />
                    <span className="popover-item-body">
                        <span className="popover-item-title">{running ? t('browserPane.devServersRunning', { n: running }) : t('browserPane.devServers')}</span>
                    </span>
                </button>
                <button type="button" className="popover-item" onClick={() => setPanel('sites')}>
                    <KeyRound size={14} aria-hidden="true" />
                    <span className="popover-item-body">
                        <span className="popover-item-title">{t('browserPane.signedInSites')}</span>
                    </span>
                </button>
                <button
                    type="button"
                    className="popover-item"
                    onClick={() => {
                        close();
                        run('tab privacy', api.setControl(tab.id, tab.control === 'private' ? 'shared' : 'private'));
                    }}
                >
                    {tab.control === 'private' ? <LockOpen size={14} aria-hidden="true" /> : <Lock size={14} aria-hidden="true" />}
                    <span className="popover-item-body">
                        <span className="popover-item-title">{t(tab.control === 'private' ? 'browserPane.shareTab' : 'browserPane.privateTab')}</span>
                        <span className="popover-item-note">
                            {t(tab.control === 'private' ? 'browserPane.shareTabNote' : 'browserPane.privateTabNote')}
                        </span>
                    </span>
                </button>
                <button
                    type="button"
                    className="popover-item"
                    disabled={tab.url === null}
                    onClick={() => {
                        close();
                        run('open in system browser', api.openExternal(tab.id));
                    }}
                >
                    <ExternalLink size={14} aria-hidden="true" />
                    <span className="popover-item-body">
                        <span className="popover-item-title">{t('browserPane.openExternal')}</span>
                    </span>
                </button>
                {onOpenChromeImport && (
                    <button
                        type="button"
                        className="popover-item"
                        onClick={() => {
                            close();
                            onOpenChromeImport();
                        }}
                    >
                        <Download size={14} aria-hidden="true" />
                        <span className="popover-item-body">
                            <span className="popover-item-title">{t('browserPane.chromeImport.action')}</span>
                        </span>
                    </button>
                )}
                <button
                    type="button"
                    className="popover-item"
                    onClick={() => {
                        close();
                        run('clear browsing data', api.clearBrowsingData());
                    }}
                >
                    <Eraser size={14} aria-hidden="true" />
                    <span className="popover-item-body">
                        <span className="popover-item-title">{t('browserPane.clearData')}</span>
                        <span className="popover-item-note">{t('browserPane.clearDataNote')}</span>
                    </span>
                </button>
            </Popover>
        </div>
    );
}

/** Screens the Responsive menu offers. Fill pane lets the page fill the pane, and lets the agent choose again. */
export const DEVICE_PRESETS: { name: string; width: number; height: number; mobile: boolean; label?: MessageKey }[] = [
    { name: 'iPhone SE', width: 375, height: 667, mobile: true },
    { name: 'iPhone 15', width: 393, height: 852, mobile: true },
    { name: 'Pixel 8', width: 412, height: 915, mobile: true },
    { name: 'iPad mini', width: 768, height: 1024, mobile: true },
    { name: 'iPad Air', width: 820, height: 1180, mobile: true },
    { name: 'Laptop', width: 1280, height: 800, mobile: false, label: 'browserPane.laptop' },
];

const SCHEMES: { label: MessageKey; value: ViewportChoice['colorScheme'] }[] = [
    { label: 'browserPane.scheme.system', value: null },
    { label: 'browserPane.scheme.light', value: 'light' },
    { label: 'browserPane.scheme.dark', value: 'dark' },
];

const MIN_SIDE = 200;
const MAX_SIDE = 4000;

/** Device presets, an exact size, rotate, and light or dark. What the user picks here wins over GAIA. */
function ResponsiveMenu({ api, tab, ...popover }: { api: GaiaBrowserPaneAPI; tab: TabState } & PanelProps) {
    const current = tab.viewport;
    const size = current?.size ?? null;
    const scheme = current?.colorScheme ?? null;
    const [width, setWidth] = useState('');
    const [height, setHeight] = useState('');
    const t = useT();

    useEffect(() => {
        setWidth(size ? String(size.width) : '');
        setHeight(size ? String(size.height) : '');
    }, [size?.width, size?.height]);

    const choose = (choice: ViewportChoice) => {
        const filled = choice.size === null && choice.colorScheme === null;
        run('responsive', api.setViewport(tab.id, filled ? null : choice));
    };
    const parsed = (v: string) => {
        const n = Number(v);
        return Number.isInteger(n) && n >= MIN_SIDE && n <= MAX_SIDE ? n : null;
    };
    const w = parsed(width);
    const h = parsed(height);

    return (
        <Popover {...popover} label={t('browserPane.responsive')} placement="below" align="end">
            <div className="bp-responsive">
                {current?.source === 'agent' && <p className="bp-responsive-note">{t('browserPane.agentChose')}</p>}
                <div className="bp-responsive-presets" role="group" aria-label={t('browserPane.screenSize')}>
                    <button
                        type="button"
                        className={`bp-chip${size === null ? ' is-on' : ''}`}
                        aria-pressed={size === null}
                        onClick={() => choose({ size: null, colorScheme: scheme })}
                    >
                        {t('browserPane.fillPane')}
                    </button>
                    {DEVICE_PRESETS.map((d) => {
                        const on = size !== null && size.width === d.width && size.height === d.height;
                        return (
                            <button
                                key={d.name}
                                type="button"
                                className={`bp-chip${on ? ' is-on' : ''}`}
                                aria-pressed={on}
                                title={`${d.width}×${d.height}`}
                                onClick={() => choose({ size: { width: d.width, height: d.height, mobile: d.mobile }, colorScheme: scheme })}
                            >
                                {d.label ? t(d.label) : d.name}
                            </button>
                        );
                    })}
                </div>
                <form
                    className="bp-responsive-size"
                    onSubmit={(e) => {
                        e.preventDefault();
                        if (w === null || h === null) return;
                        choose({ size: { width: w, height: h, mobile: w < 768 }, colorScheme: scheme });
                    }}
                >
                    <input aria-label={t('browserPane.width')} inputMode="numeric" value={width} placeholder={t('browserPane.width')} onChange={(e) => setWidth(e.target.value)} />
                    <span aria-hidden="true">×</span>
                    <input aria-label={t('browserPane.height')} inputMode="numeric" value={height} placeholder={t('browserPane.height')} onChange={(e) => setHeight(e.target.value)} />
                    <button type="submit" className="bp-chip" disabled={w === null || h === null}>
                        {t('browserPane.setSize')}
                    </button>
                    <button
                        type="button"
                        className="btn-icon-sm"
                        aria-label={t('browserPane.rotate')}
                        title={t('browserPane.rotate')}
                        disabled={size === null}
                        onClick={() => size && choose({ size: { ...size, width: size.height, height: size.width }, colorScheme: scheme })}
                    >
                        <RotateCcwSquare size={15} />
                    </button>
                </form>
                <div className="bp-responsive-presets" role="group" aria-label={t('browserPane.colorScheme')}>
                    {SCHEMES.map((sch) => (
                        <button
                            key={sch.label}
                            type="button"
                            className={`bp-chip${scheme === sch.value ? ' is-on' : ''}`}
                            aria-pressed={scheme === sch.value}
                            onClick={() => choose({ size, colorScheme: sch.value })}
                        >
                            {t(sch.label)}
                        </button>
                    ))}
                </div>
            </div>
        </Popover>
    );
}

/** While picking: how to pick, and the way out. */
export function PickStrip({ api }: { api: GaiaBrowserPaneAPI }) {
    const t = useT();
    return (
        <div className="bp-agent-strip is-picking" role="status">
            <span>{t('browserPane.pickHelp')}</span>
            <button type="button" className="bp-chip" onClick={() => run('stop selecting', api.togglePicking())}>
                {t('browserPane.done')}
            </button>
        </div>
    );
}

/**
 * What the agent is doing in this tab, with Pause and Resume. Clicking the page itself also pauses it.
 * `agentActing` outlasts each step to cover the model's thinking, so once the turn is over only `agentBusy` counts.
 */
export function AgentStrip({ tab, api, turnRunning }: { tab: TabState; api: GaiaBrowserPaneAPI; turnRunning: boolean }) {
    const t = useT();
    if (tab.control === 'private') {
        return (
            <div className="bp-agent-strip is-private" role="status">
                <span>{t('browserPane.privateStrip')}</span>
            </div>
        );
    }
    if (tab.control === 'user') {
        const login = tab.pauseReason === 'login';
        const reason = typeof tab.loginReason === 'string' ? tab.loginReason.trim() : '';
        const label = login
            ? reason
                ? t('browserPane.pausedForLoginReason', { reason })
                : t('browserPane.pausedForLogin')
            : t('browserPane.paused');
        return (
            <div className={`bp-agent-strip is-paused${login ? ' is-login' : ''}`} role="status">
                <span>{label}</span>
                <button type="button" className="bp-chip" onClick={() => run('resume', api.setControl(tab.id, 'shared'))}>
                    {t('browserPane.resume')}
                </button>
            </div>
        );
    }
    if (!tab.agentBusy && !(tab.agentActing && turnRunning)) return null;
    return (
        <div className="bp-agent-strip" role="status">
            <span>{t(tab.agentActing ? 'browserPane.agentUsing' : 'browserPane.agentReading')}</span>
            <button type="button" className="bp-chip" onClick={() => run('pause', api.setControl(tab.id, 'user'))}>
                {t('browserPane.pause')}
            </button>
        </div>
    );
}
