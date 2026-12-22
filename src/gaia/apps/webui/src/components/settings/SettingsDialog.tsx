// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { ChevronLeft, ChevronRight, Loader2, X } from 'lucide-react';
import { useChatStore } from '../../stores/chatStore';
import { CLAIMS_ESCAPE, useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { MOBILE_MAX_PX } from '../../utils/constants';
import { GeneralSettings } from './GeneralSettings';
import { ModelSettings } from './ModelSettings';
import { ImageSettings } from './ImageSettings';
import { AgentSettings } from './AgentSettings';
import { FeatureSettings } from './FeatureSettings';
import { PermissionsSettings } from './PermissionsSettings';
import { SkillsSettings } from './SkillsSettings';
import { MemorySettings } from './MemorySettings';
import { BrowserSettings } from './BrowserSettings';
import { PrivacySettings } from './PrivacySettings';
import { NotificationSettings } from './NotificationSettings';
import { ReadAloudSettings } from './ReadAloudSettings';
import '../SettingsModal.css';
import './SettingsDialog.css';
import { useT } from '../../i18n/useT';
import { SetupSettings } from './SetupSettings';
import { AboutSettings } from './AboutSettings';
import { ErrorBoundary } from '../ErrorBoundary';
import { useDeviceStore } from '../../stores/deviceStore';
import { searchSettings, SETTINGS_SECTIONS as SECTIONS, type SearchEntry } from './settingsSearch';

// The heaviest panes, and ones most people never open, load on first open.
const ConnectorsPane = lazy(() => import('./ConnectorsPane').then((m) => ({ default: m.ConnectorsPane })));
const MessagingPane = lazy(() => import('./MessagingSettings').then((m) => ({ default: m.MessagingSettings })));
const AutomationsPane = lazy(() => import('./AutomationsSettings').then((m) => ({ default: m.AutomationsSettings })));
const AdvancedPane = lazy(() => import('./AdvancedSettings').then((m) => ({ default: m.AdvancedSettings })));
const DevicesPane = lazy(() => import('./DevicesSettings').then((m) => ({ default: m.DevicesSettings })));
const DeveloperPane = lazy(() => import('./DeveloperSettings').then((m) => ({ default: m.DeveloperSettings })));

/** One settings window with a section list on the left. On a phone the list and a section take turns. */
export function SettingsDialog({ onUseSkill }: { onUseSkill: (name: string) => void }) {
    const t = useT();
    const section = useChatStore((s) => s.settingsSection);
    const open = useChatStore((s) => s.openSettings);
    const close = useChatStore((s) => s.closeSettings);
    const jump = useChatStore((s) => s.settingsJump);
    // Paired devices stay out of sight unless device_pairing is on and this is the PC.
    const devicesAvailable = useDeviceStore((s) => s.available === true);
    const sections = devicesAvailable ? SECTIONS : SECTIONS.filter((id) => id !== 'devices');
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const showList = useChatStore((s) => s.showSettingsList);
    const phone = useMediaQuery(`(max-width: ${MOBILE_MAX_PX}px)`);
    const listOnly = useChatStore((s) => s.settingsList) && phone;
    const [query, setQuery] = useState('');
    const panel = useRef<HTMLDivElement>(null);
    const scroller = useRef<HTMLDivElement>(null);

    const isOpen = section !== null;
    // A read that ran before the backend answered left the tab hidden; opening Settings asks again.
    useEffect(() => { if (isOpen) void useDeviceStore.getState().refreshIfUnknown(); }, [isOpen]);
    // The next open starts with the section list, not the last search.
    useEffect(() => { if (!isOpen) setQuery(''); }, [isOpen]);
    useEscapeToClose(isOpen, close);
    useFocusTrap(panel, isOpen);
    // Focus starts on the active section's nav item and returns on close. A phone starts on the
    // list's title, since focusing the search box would raise the keyboard, or on the way back.
    useDialogFocus(panel, isOpen, () =>
        panel.current?.querySelector<HTMLElement>(phone ? '.settings-nav-title, .settings-back' : '.settings-nav-item.is-active'),
    );

    // On a phone the control just used leaves with its view; hand its focus to the view that replaced it.
    const view = isOpen ? `${phone}:${listOnly}:${section}` : null;
    const lastView = useRef<string | null>(null);
    useEffect(() => {
        const changed = lastView.current !== null && view !== null && lastView.current !== view;
        lastView.current = view;
        if (!changed || !phone || panel.current?.contains(document.activeElement)) return;
        panel.current?.querySelector<HTMLElement>(listOnly ? `[data-section="${section}"]` : '.settings-back')?.focus();
    }, [view, phone, listOnly, section]);

    // One scroller serves every tab, so a new tab would open at the last one's offset.
    useLayoutEffect(() => {
        if (scroller.current) scroller.current.scrollTop = 0;
    }, [section]);

    // Panes load their data first, so wait for the setting to appear before landing on it.
    useEffect(() => {
        const root = scroller.current;
        if (!jump || jump.section !== section || !root) return;
        // The ring leaves the tab that was left, even when the setting never shows up.
        panel.current?.querySelector<HTMLElement>(`[data-section="${section}"]`)?.focus();
        let unflash: ReturnType<typeof setTimeout> | undefined;
        let box: HTMLElement | null = null;
        const align = () => box?.scrollIntoView({ block: 'start' });
        // Rows above the setting keep loading after it appears, so hold it in place until the user takes over.
        const settle = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(align);
        const release = () => settle?.disconnect();
        const TAKES_OVER = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;
        const land = (): boolean => {
            const hit = root.querySelector<HTMLElement>(jump.target);
            // A switch stays disabled until its pane has read its value, and can't take focus before.
            if (!hit || (hit as HTMLInputElement).disabled) return false;
            for (let d = hit.closest('details'); d; d = d.parentElement?.closest('details') ?? null) d.open = true;
            box = hit.closest<HTMLElement>('.model-in-use-field, .settings-field, details, .settings-card') ?? hit;
            box.classList.add('settings-target-hit');
            align();
            const focusTo = hit instanceof HTMLDetailsElement ? hit.querySelector('summary') : hit.closest('summary') ?? hit;
            if (focusTo) {
                if (!focusTo.matches('summary, button, input, select, textarea, a[href], [tabindex]')) focusTo.tabIndex = -1;
                focusTo.focus({ preventScroll: true });
            }
            const pane = hit.closest('.settings-pane');
            if (pane) settle?.observe(pane);
            unflash = setTimeout(() => box?.classList.remove('settings-target-hit'), 1600);
            return true;
        };
        const watch = new MutationObserver(() => { if (land()) watch.disconnect(); });
        if (!land()) watch.observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
        TAKES_OVER.forEach((type) => root.addEventListener(type, release, { passive: true }));
        // Stops waiting for a setting that never shows up; a landed one stays held until the user moves.
        const giveUp = setTimeout(() => watch.disconnect(), 5000);
        return () => {
            watch.disconnect();
            release();
            TAKES_OVER.forEach((type) => root.removeEventListener(type, release));
            clearTimeout(giveUp);
            clearTimeout(unflash);
        };
    }, [jump, section]);

    if (!section) return null;
    const backTo = jump && jump.section === section ? jump.from : undefined;

    const searching = query.trim() !== '';
    const hits = searching ? searchSettings(query, t.locale) : [];
    const pick = (hit: SearchEntry) => {
        setQuery('');
        jumpToSetting({ section: hit.section, target: hit.target ?? '.settings-pane-title' }, hit.provider);
    };

    const moveInNav = (e: KeyboardEvent<HTMLElement>) => {
        // The arrow keys belong to the search field and its results while they are in use.
        if (searching || e.target instanceof HTMLInputElement) return;
        // Moving through a phone's list only moves focus: opening a section would replace the list.
        const at = listOnly ? sections.findIndex((id) => id === (e.target as HTMLElement).dataset.section) : sections.indexOf(section);
        if (at < 0) return;
        const to = e.key === 'ArrowDown' ? (at + 1) % sections.length
            : e.key === 'ArrowUp' ? (at - 1 + sections.length) % sections.length
                : e.key === 'Home' ? 0
                    : e.key === 'End' ? sections.length - 1
                        : null;
        if (to === null) return;
        e.preventDefault();
        if (!listOnly) open(sections[to]);
        panel.current?.querySelector<HTMLElement>(`[data-section="${sections[to]}"]`)?.focus();
    };

    const pane = (() => {
        switch (section) {
            case 'general': return <GeneralSettings />;
            case 'setup': return <SetupSettings />;
            case 'agent': return <AgentSettings />;
            case 'model': return <ModelSettings />;
            case 'features': return <FeatureSettings />;
            case 'images': return <ImageSettings />;
            case 'permissions': return <PermissionsSettings />;
            case 'skills': return <SkillsSettings onUseSkill={(name) => { close(); onUseSkill(name); }} />;
            case 'connectors': return <ConnectorsPane />;
            case 'messaging': return <MessagingPane />;
            case 'devices': return devicesAvailable ? <DevicesPane /> : null;
            case 'automations': return <AutomationsPane />;
            case 'memory': return <MemorySettings />;
            case 'browser': return <BrowserSettings />;
            case 'notifications': return <NotificationSettings />;
            case 'voice': return <ReadAloudSettings />;
            case 'privacy': return <PrivacySettings />;
            case 'advanced': return <AdvancedPane />;
            case 'developer': return <DeveloperPane />;
            case 'about': return <AboutSettings />;
        }
    })();

    const closeButton = (
        <button type="button" className="settings-close" onClick={close} aria-label={t('settings.close')}>
            <X size={18} />
        </button>
    );

    return (
        <div className="settings-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) close(); }}>
            <div ref={panel} className="settings-dialog" role="dialog" aria-modal="true" aria-label={t('settings.title')}>
                {(!phone || listOnly) && <nav className="settings-nav" aria-label={t('settings.sections')} onKeyDown={moveInNav}>
                    <div className="settings-nav-head">
                        <h1 className="settings-nav-title" tabIndex={phone ? -1 : undefined}>{t('settings.title')}</h1>
                        {phone && closeButton}
                        <input
                            className="settings-input settings-nav-search"
                            type="search"
                            value={query}
                            onChange={(e) => setQuery(e.target.value)}
                            onKeyDown={(e) => { if (e.key === 'Escape' && query) { e.preventDefault(); setQuery(''); } }}
                            {...CLAIMS_ESCAPE}
                            placeholder={t('settings.search.placeholder')}
                            aria-label={t('settings.search')}
                        />
                    </div>
                    {searching && hits.map((hit) => (
                        <button
                            key={`${hit.section}:${hit.label}`}
                            type="button"
                            className="settings-nav-item settings-nav-hit"
                            onClick={() => pick(hit)}
                        >
                            {t(hit.label, hit.params)}
                            {hit.label !== `settings.section.${hit.section}` && (
                                <span className="settings-nav-hit-section">{t(`settings.section.${hit.section}`)}</span>
                            )}
                        </button>
                    ))}
                    {searching && hits.length === 0 && (
                        <p className="settings-hint settings-nav-empty" role="status">{t('settings.search.none', { query: query.trim() })}</p>
                    )}
                    {!searching && sections.map((id) => (
                        <button
                            key={id}
                            type="button"
                            data-section={id}
                            className={`settings-nav-item${section === id && !phone ? ' is-active' : ''}`}
                            aria-current={section === id && !phone ? 'page' : undefined}
                            // One Tab stop for the whole list; the arrow keys move within it.
                            tabIndex={section === id ? 0 : -1}
                            // The focus ring follows the selection instead of staying on the tab focused at open.
                            onClick={(e) => { e.currentTarget.focus(); open(id); }}
                        >
                            {t(`settings.section.${id}`)}
                            {phone && <ChevronRight size={16} className="settings-nav-chevron" aria-hidden="true" />}
                        </button>
                    ))}
                </nav>}
                {!listOnly && <div className="settings-body" role={phone ? 'region' : undefined} aria-label={phone ? t(`settings.section.${section}`) : undefined}>
                    {closeButton}
                    {/* Outside the scroller: a sticky tab title must not cover the way back. */}
                    {(backTo || phone) && (
                        <button
                            type="button"
                            className="settings-back"
                            onClick={() => {
                                if (!backTo) { showList(); return; }
                                open(backTo);
                                panel.current?.querySelector<HTMLElement>(`[data-section="${backTo}"]`)?.focus();
                            }}
                        >
                            <ChevronLeft size={14} aria-hidden="true" />
                            {t.compose((say) => say('settings.backTo', { section: say(backTo ? `settings.section.${backTo}` : 'settings.title') }))}
                        </button>
                    )}
                    <div ref={scroller} className="settings-scroll">
                        {/* Keyed so a crashed section clears when another is picked. */}
                        <ErrorBoundary key={section} area={`settings.${section}`}>
                            <Suspense fallback={<p className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.loading')}</p>}>
                                {pane}
                            </Suspense>
                        </ErrorBoundary>
                    </div>
                </div>}
            </div>
        </div>
    );
}
