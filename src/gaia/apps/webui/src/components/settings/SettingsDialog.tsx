// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { Bell, Brain, ChevronLeft, ChevronRight, Cpu, Loader2, Plug, Power, ShieldCheck, SlidersHorizontal, Sparkles, Wrench, X, type LucideIcon } from 'lucide-react';
import { useChatStore, type SettingsJump, type SettingsSection } from '../../stores/chatStore';
import { CLAIMS_ESCAPE, useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { MOBILE_MAX_PX } from '../../utils/constants';
import { formatShortcut } from '../../utils/platform';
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
import { SettingsLocaleTarget } from '../LocaleLoadError';
import '../SettingsModal.css';
import './SettingsDialog.css';
import { useT, type Translate } from '../../i18n/useT';
import { SetupSettings } from './SetupSettings';
import { AboutSettings } from './AboutSettings';
import { ErrorBoundary } from '../ErrorBoundary';
import { browserPaneApi } from '../../stores/browserPaneStore';
import { useDeviceStore } from '../../stores/deviceStore';
import { searchSettings, type SearchEntry } from './settingsSearch';
import { groupOf, hasOwnPage, pageLabel, sectionLabel, SETTINGS_GROUPS, type SettingsGroupId } from './settingsGroups';
import { SettingsLinkRows } from './SettingsLinkRows';
import { lazyPage } from '../../utils/lazyPage';

// The heaviest panes, and ones most people never open, stay out of the startup bundle.
const ConnectorsPane = lazyPage(() => import('./ConnectorsPane').then((m) => m.ConnectorsPane));
const MessagingPane = lazyPage(() => import('./MessagingSettings').then((m) => m.MessagingSettings));
const AutomationsPane = lazyPage(() => import('./AutomationsSettings').then((m) => m.AutomationsSettings));
const AdvancedPane = lazyPage(() => import('./AdvancedSettings').then((m) => m.AdvancedSettings));
const DevicesPane = lazyPage(() => import('./DevicesSettings').then((m) => m.DevicesSettings));
const DeveloperPane = lazyPage(() => import('./DeveloperSettings').then((m) => m.DeveloperSettings));

const ICONS: Record<SettingsGroupId, { Icon: LucideIcon; hue?: string }> = {
    general: { Icon: SlidersHorizontal, hue: 'coral' },
    models: { Icon: Cpu, hue: 'teal' },
    abilities: { Icon: Sparkles, hue: 'rose' },
    connectors: { Icon: Plug, hue: 'moss' },
    memory: { Icon: Brain, hue: 'violet' },
    notifications: { Icon: Bell, hue: 'sky' },
    safety: { Icon: ShieldCheck, hue: 'moss' },
    advanced: { Icon: Wrench },
};

const PANE_TITLE = '.settings-pane-title';
/** The menu entry a section is under: entries carry the id of the section they open. */
const navFor = (section: SettingsSection) => `.settings-nav [data-section="${groupOf(section).shown[0]}"]`;

/** The label of the row that opens a setting, or its section; the row carries it as `data-link`. */
function linkTo(section: SettingsSection, target = PANE_TITLE): string | undefined {
    const links = SETTINGS_GROUPS.flatMap((g) => g.links).flatMap((g) => g.links).filter((l) => l.section === section);
    return (links.find((l) => (l.target ?? PANE_TITLE) === target) ?? links[0])?.label;
}

/** Where a search result lives: its group, and its section where that has a name of its own. */
function whereText(t: Translate, hit: SearchEntry): string {
    const group = groupOf(hit.section).label;
    const section = sectionLabel(hit.section);
    const parts = [group, section].filter((key, at, all) => key !== hit.label && all.indexOf(key) === at);
    return t.compose((say) => parts.map((key) => say(key)).join(' · '));
}

/** One settings window with eight groups on the left. On a phone the list and a page take turns. */
export function SettingsDialog({ onUseSkill }: { onUseSkill: (name: string) => void }) {
    const t = useT();
    const requested = useChatStore((s) => s.settingsSection);
    // A stale desktop link in a web session opens Abilities, the Browser page's parent.
    const section = requested === 'browser' && !browserPaneApi() ? groupOf(requested).shown[0] : requested;
    const open = useChatStore((s) => s.openSettings);
    const close = useChatStore((s) => s.closeSettings);
    const jump = useChatStore((s) => s.settingsJump);
    // Paired devices stay out of sight unless device_pairing is on and this is the PC.
    const devicesAvailable = useDeviceStore((s) => s.available === true);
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
    // Focus starts on the active group's nav item and returns on close. A phone starts on the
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
        panel.current?.querySelector<HTMLElement>(listOnly ? navFor(section!) : '.settings-back')?.focus();
    }, [view, phone, listOnly, section]);

    // One scroller serves every page, so a new page would open at the last one's offset.
    useLayoutEffect(() => {
        if (scroller.current) scroller.current.scrollTop = 0;
    }, [section]);

    // The way back lands on the row that led away, not at the top of the page.
    const leftBy = useRef<{ page: SettingsSection; link: string } | null>(null);
    useEffect(() => {
        if (leftBy.current && leftBy.current.page !== section) leftBy.current = null;
        const row = leftBy.current && panel.current?.querySelector<HTMLElement>(`[data-link="${leftBy.current.link}"]`);
        if (!row) return;
        leftBy.current = null;
        row.focus();
    });

    // A section further down its group's page is scrolled to, as a setting is.
    const landing = useMemo<SettingsJump | null>(() => {
        if (!section) return null;
        if (jump?.section === section) return jump;
        const { shown } = groupOf(section);
        return shown.indexOf(section) > 0 ? { section, target: PANE_TITLE } : null;
    }, [jump, section]);

    // Panes load their data first, so wait for the setting to appear before landing on it.
    useEffect(() => {
        const root = scroller.current;
        if (!landing || !section || !root) return;
        const jump = landing;
        // The first section on a page is headed by the page's own title.
        const titled = jump.target === PANE_TITLE && groupOf(section).shown[0] === section;
        const find = () => (titled ? root.querySelector<HTMLElement>('.settings-page-title')
            : root.querySelector<HTMLElement>(`[data-pane="${section}"]`)?.querySelector<HTMLElement>(jump.target) ?? null);
        // The ring leaves the tab that was left, even when the setting never shows up.
        panel.current?.querySelector<HTMLElement>(navFor(section))?.focus();
        let unflash: ReturnType<typeof setTimeout> | undefined;
        let box: HTMLElement | null = null;
        const align = () => box?.scrollIntoView({ block: 'start' });
        // Rows above the setting keep loading after it appears, so hold it in place until the user takes over.
        const settle = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(align);
        const release = () => settle?.disconnect();
        const TAKES_OVER = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;
        const land = (): boolean => {
            const hit = find();
            // A switch stays disabled until its pane has read its value, and can't take focus before.
            if (!hit || (hit as HTMLInputElement).disabled) return false;
            for (let d = hit.closest('details'); d; d = d.parentElement?.closest('details') ?? null) d.open = true;
            box = hit.closest<HTMLElement>('.model-in-use-field, .settings-field, details, .settings-card') ?? hit;
            // A page or section title needs no mark: the page itself is what was asked for.
            if (jump.target !== PANE_TITLE) box.classList.add('settings-target-hit');
            align();
            const focusTo = hit instanceof HTMLDetailsElement ? hit.querySelector('summary') : hit.closest('summary') ?? hit;
            if (focusTo) {
                if (!focusTo.matches('summary, button, input, select, textarea, a[href], [tabindex]')) focusTo.tabIndex = -1;
                focusTo.focus({ preventScroll: true });
            }
            const page = root.firstElementChild;
            if (page) settle?.observe(page);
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
    }, [landing, section]);

    if (!section) return null;
    const group = groupOf(section);
    const ownPage = hasOwnPage(section);
    const cameFrom = jump && jump.section === section ? jump.from : undefined;
    const backTo = cameFrom ?? (ownPage ? group.shown[0] : undefined);

    // macOS has Quit in its own menu bar.
    const canQuit = !!window.gaiaWindow?.quit && window.gaiaWindow.titleBar !== 'mac';

    const searching = query.trim() !== '';
    const hits = searching ? searchSettings(query, t.locale) : [];
    const pick = (hit: SearchEntry) => {
        setQuery('');
        jumpToSetting({ section: hit.section, target: hit.target ?? '.settings-pane-title' }, hit.provider);
    };

    const moveInNav = (e: KeyboardEvent<HTMLElement>) => {
        // The arrow keys belong to the search field and its results while they are in use.
        if (searching || e.target instanceof HTMLInputElement) return;
        // Quit is not a page to move between.
        if ((e.target as HTMLElement).closest('.settings-nav-quit')) return;
        const homes = SETTINGS_GROUPS.map((g) => g.shown[0]);
        // Moving through a phone's list only moves focus: opening a page would replace the list.
        const at = listOnly ? homes.findIndex((id) => id === (e.target as HTMLElement).dataset.section) : homes.indexOf(group.shown[0]);
        if (at < 0) return;
        const to = e.key === 'ArrowDown' ? (at + 1) % homes.length
            : e.key === 'ArrowUp' ? (at - 1 + homes.length) % homes.length
                : e.key === 'Home' ? 0
                    : e.key === 'End' ? homes.length - 1
                        : null;
        if (to === null) return;
        e.preventDefault();
        if (!listOnly) open(homes[to]);
        panel.current?.querySelector<HTMLElement>(navFor(homes[to]))?.focus();
    };

    const paneFor = (id: SettingsSection) => {
        switch (id) {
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
    };
    const panes = (ownPage ? [section] : group.shown).map((id) => (
        // Keyed so a crashed section clears when another is picked, and one crash leaves the rest of the page.
        <div key={id} data-pane={id}>
            <ErrorBoundary area={`settings.${id}`}>
                <Suspense fallback={<p className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.loading')}</p>}>
                    {paneFor(id)}
                </Suspense>
            </ErrorBoundary>
        </div>
    ));
    const links = !ownPage && group.links.length > 0 && <SettingsLinkRows group={group} />;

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
                            {whereText(t, hit) && <span className="settings-nav-hit-section">{whereText(t, hit)}</span>}
                        </button>
                    ))}
                    {searching && hits.length === 0 && (
                        <p className="settings-hint settings-nav-empty" role="status">{t('settings.search.none', { query: query.trim() })}</p>
                    )}
                    {!searching && SETTINGS_GROUPS.map((g) => {
                        const { Icon, hue } = ICONS[g.id];
                        const current = g === group;
                        return (
                            <button
                                key={g.id}
                                type="button"
                                data-section={g.shown[0]}
                                className={`settings-nav-item settings-nav-group${current && !phone ? ' is-active' : ''}`}
                                aria-current={current && !phone ? 'page' : undefined}
                                // One Tab stop for the whole list; the arrow keys move within it.
                                tabIndex={current ? 0 : -1}
                                // The focus ring follows the selection instead of staying on the entry focused at open.
                                onClick={(e) => { e.currentTarget.focus(); open(g.shown[0]); }}
                            >
                                <Icon size={18} className="duo settings-nav-icon" data-hue={hue} aria-hidden="true" />
                                <span className="settings-nav-label">{t(g.label)}</span>
                                {phone && <ChevronRight size={16} className="settings-nav-chevron" aria-hidden="true" />}
                            </button>
                        );
                    })}
                    {canQuit && (
                        <button type="button" className="settings-nav-item settings-nav-group settings-nav-quit" onClick={() => void window.gaiaWindow?.quit?.()}>
                            <Power size={18} className="settings-nav-icon" aria-hidden="true" />
                            <span className="settings-nav-label">{t('shortcuts.quit')}</span>
                            <kbd dir="ltr" aria-hidden="true">{formatShortcut('Mod+Q')}</kbd>
                        </button>
                    )}
                </nav>}
                {!listOnly && <div className="settings-body" role={phone ? 'region' : undefined} aria-label={phone ? t(pageLabel(section)) : undefined}>
                    {closeButton}
                    {/* Outside the scroller: a sticky tab title must not cover the way back. */}
                    {(backTo || phone) && (
                        <button
                            type="button"
                            className="settings-back"
                            onClick={() => {
                                if (!backTo) { showList(); return; }
                                const link = linkTo(section, jump?.target);
                                leftBy.current = link ? { page: backTo, link } : null;
                                open(backTo);
                                panel.current?.querySelector<HTMLElement>(navFor(backTo))?.focus();
                            }}
                        >
                            <ChevronLeft size={14} aria-hidden="true" />
                            {t.compose((say) => say('settings.backTo', { section: say(backTo ? pageLabel(backTo) : 'settings.title') }))}
                        </button>
                    )}
                    <div ref={scroller} className="settings-scroll">
                        <div className={`settings-page${ownPage ? ' is-own' : ''}`} data-group={group.id}>
                            {!ownPage && <h2 className="settings-page-title">{t(group.label)}</h2>}
                            {group.linksFirst && links}
                            {panes}
                            {!group.linksFirst && links}
                        </div>
                    </div>
                </div>}
                <SettingsLocaleTarget />
            </div>
        </div>
    );
}
