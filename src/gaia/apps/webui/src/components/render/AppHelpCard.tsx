// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, type ComponentType } from 'react';
import { create } from 'zustand';
import { Brain, Clock, FileText, Settings, type LucideIcon } from 'lucide-react';
import * as memoryApi from '../../services/memoryApi';
import { browserPaneApi } from '../../stores/browserPaneStore';
import { useChatStore } from '../../stores/chatStore';
import { useResourceMonitorStore } from '../../stores/resourceMonitorStore';
import type { ThemePreference } from '../../utils/theme';
import { LOCALES, localeOptionLabel, type MessageKey } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import { RadioGroup } from '../RadioGroup';
import { UnsupportedCard } from './UnsupportedCard';
import {
    APP_HELP_RENDER,
    isAppControlId,
    placeFor,
    isAppHelpPayload,
    type AppControlId,
    type AppPage,
} from '../../utils/appHelp';
import '../SettingsModal.css';
import { pageLabel } from '../settings/settingsGroups';
import '../settings/SettingsDialog.css';

/**
 * AppHelpCard — the `app_help` surface: controls and ways into the app that
 * match what the user asked about. The payload names ids only; every label,
 * value and action comes from the tables here and the app's own state.
 */

export { APP_HELP_RENDER, isAppHelpPayload };

const PAGES: Record<AppPage, { label: MessageKey; icon: LucideIcon }> = {
    memory: { label: 'appHelp.open.memory', icon: Brain },
    documents: { label: 'appHelp.open.documents', icon: FileText },
    schedules: { label: 'appHelp.open.schedules', icon: Clock },
};

const THEMES: Array<{ value: ThemePreference; label: MessageKey }> = [
    { value: 'light', label: 'settings.theme.light' },
    { value: 'dark', label: 'settings.theme.dark' },
    { value: 'system', label: 'settings.theme.system' },
];

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** The label and action for one place id; null for an id the app has no place for. */
function usePlace(placeId: string): { label: string; icon: LucideIcon; go: () => void } | null {
    const t = useT();
    const openSettings = useChatStore((s) => s.openSettings);
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const setShowMemoryDashboard = useChatStore((s) => s.setShowMemoryDashboard);
    const setShowDocLibrary = useChatStore((s) => s.setShowDocLibrary);
    const setShowSchedules = useChatStore((s) => s.setShowSchedules);
    const place = placeFor(placeId);
    if (!place) return null;
    if ('page' in place) {
        const page = PAGES[place.page];
        const open = { memory: setShowMemoryDashboard, documents: setShowDocLibrary, schedules: setShowSchedules }[place.page];
        return { label: t(page.label), icon: page.icon, go: () => open(true) };
    }
    const { section, target, provider } = place;
    return {
        label: t.compose((say) => say('failedTurn.openSettings', { tab: say(pageLabel(section)) })),
        icon: Settings,
        go: () => (target ? jumpToSetting({ section, target }, provider) : openSettings(section)),
    };
}

function OpenButton({ placeId }: { placeId: string }) {
    const place = usePlace(placeId);
    if (!place) return null;
    const Icon = place.icon;
    return (
        <button type="button" className="render-apphelp__open" onClick={place.go}>
            <Icon size={12} aria-hidden="true" />
            <span>{place.label}</span>
        </button>
    );
}

/** The quiet line under a control naming where the setting lives. */
function HomeLink({ placeId }: { placeId: string }) {
    const place = usePlace(placeId);
    if (!place) return null;
    return (
        <button type="button" className="render-apphelp__where" onClick={place.go}>
            {place.label}
        </button>
    );
}

function Switch({ label, checked, disabled, busy, onToggle }: {
    label: string;
    checked: boolean;
    disabled?: boolean;
    busy?: boolean;
    onToggle: (next: boolean) => void;
}) {
    return (
        <label className="render-apphelp__row">
            <span className="render-apphelp__label">{label}</span>
            <span className="toggle-switch">
                <input
                    type="checkbox"
                    role="switch"
                    checked={checked}
                    disabled={disabled}
                    aria-busy={busy || undefined}
                    aria-label={label}
                    onChange={(e) => onToggle(e.target.checked)}
                />
                <span className="toggle-track" />
            </span>
        </label>
    );
}

function Choice<V extends string>({ label, value, options, onPick }: {
    label: string;
    value: V;
    options: Array<{ value: V; label: string; lang?: string; dir?: 'ltr' | 'rtl' }>;
    onPick: (value: V) => void;
}) {
    const labelId = useId();
    return (
        <div className="render-apphelp__row">
            <span className="render-apphelp__label" id={labelId}>{label}</span>
            <RadioGroup className="segmented render-apphelp__choice" aria-labelledby={labelId}>
                {options.map((o) => (
                    <button
                        key={o.value}
                        type="button"
                        role="radio"
                        aria-checked={value === o.value}
                        className={value === o.value ? 'is-active' : ''}
                        lang={o.lang}
                        dir={o.dir}
                        onClick={() => onPick(o.value)}
                    >
                        {o.label}
                    </button>
                ))}
            </RadioGroup>
        </div>
    );
}

/** The memory setting as the server last confirmed it, shared by every card in the chat. */
interface MemorySwitchState {
    enabled: boolean | null;
    loading: boolean;
    saving: boolean;
    loadError: string | null;
    saveError: string | null;
    load: () => Promise<void>;
    toggle: () => Promise<void>;
}

export const useMemorySwitch = create<MemorySwitchState>((set, get) => ({
    enabled: null,
    loading: false,
    saving: false,
    loadError: null,
    saveError: null,
    load: async () => {
        if (get().loading) return;
        set({ loading: true, loadError: null });
        try {
            set({ enabled: (await memoryApi.getMemorySettings()).memory_enabled });
        } catch (err) {
            set({ loadError: errorText(err) });
        } finally {
            set({ loading: false });
        }
    },
    toggle: async () => {
        const { enabled, saving } = get();
        if (enabled === null || saving) return;
        set({ saving: true, saveError: null });
        try {
            set({ enabled: (await memoryApi.updateMemorySettings({ memory_enabled: !enabled })).memory_enabled });
        } catch (err) {
            set({ saveError: errorText(err) });
        } finally {
            set({ saving: false });
        }
    },
}));

/** Shows only what the server last confirmed, never the value it was asked to save. */
function MemoryControl() {
    const t = useT();
    const { enabled, loading, saving, loadError, saveError, load, toggle } = useMemorySwitch();
    // Settings and the Memory page change it too: read it again when either closes.
    const elsewhere = useChatStore((s) => s.settingsSection !== null || s.showMemoryDashboard);

    useEffect(() => {
        if (!elsewhere) void load();
    }, [elsewhere, load]);

    return (
        <>
            <Switch
                label={t('settings.memory.remember')}
                checked={enabled === true}
                disabled={enabled === null || saving}
                busy={saving || loading}
                onToggle={() => void toggle()}
            />
            {loadError && (
                <p className="render-apphelp__error" role="alert">
                    {t('appHelp.memory.loadFailed', { reason: loadError })}{' '}
                    <button type="button" className="render-apphelp__where" onClick={() => void load()} disabled={loading}>
                        {t('mem.retry')}
                    </button>
                </p>
            )}
            {saveError && !loadError && (
                <p className="render-apphelp__error" role="alert">{t('appHelp.memory.saveFailed', { reason: saveError })}</p>
            )}
        </>
    );
}

function AppearanceControl() {
    const t = useT();
    const pref = useChatStore((s) => s.themePreference);
    const setPref = useChatStore((s) => s.setThemePreference);
    return (
        <Choice
            label={t('settings.appearance')}
            value={pref}
            options={THEMES.map((th) => ({ value: th.value, label: t(th.label) }))}
            onPick={setPref}
        />
    );
}

function LanguageControl() {
    const t = useT();
    const locale = useChatStore((s) => s.pendingLocale ?? s.locale);
    const setLocale = useChatStore((s) => s.setLocale);
    return (
        <Choice
            label={t('settings.language')}
            value={locale}
            options={LOCALES.map(({ meta }) => ({ value: meta.code, label: localeOptionLabel(meta), lang: meta.code, dir: meta.dir }))}
            onPick={setLocale}
        />
    );
}

function ResourceUsageControl() {
    const t = useT();
    const visible = useResourceMonitorStore((s) => s.visible);
    const setVisible = useResourceMonitorStore((s) => s.setVisible);
    return <Switch label={t('resources.settings')} checked={visible} onToggle={setVisible} />;
}

/** The only settings the chat may draw; an id missing here draws nothing. */
const CONTROLS: Record<AppControlId, { Control: ComponentType; home: string }> = {
    memory: { Control: MemoryControl, home: 'settings.memory' },
    appearance: { Control: AppearanceControl, home: 'settings.general' },
    language: { Control: LanguageControl, home: 'settings.general' },
    resource_usage: { Control: ResourceUsageControl, home: 'settings.general' },
};

export function AppHelpCard({ data }: { data: unknown }) {
    const t = useT();
    if (!isAppHelpPayload(data)) {
        return <UnsupportedCard variant="invalid" render={APP_HELP_RENDER} data={data} />;
    }
    const controls: AppControlId[] = [];
    const opens: string[] = [];
    // A valid card from a desktop chat may have no actions on the web.
    const items = browserPaneApi() ? data.items : data.items.filter((item) => !('open' in item && item.open === 'settings.browser'));
    if (items.length === 0) return null;
    for (const item of items) {
        if ('setting' in item) {
            if (isAppControlId(item.setting) && !controls.includes(item.setting)) controls.push(item.setting);
        } else if (placeFor(item.open) && !opens.includes(item.open)) {
            opens.push(item.open);
        }
    }
    if (controls.length === 0 && opens.length === 0) {
        return <UnsupportedCard variant="invalid" render={APP_HELP_RENDER} data={data} />;
    }

    return (
        <div className="render-apphelp" role="group" aria-label={t('appHelp.label')}>
            {controls.map((id, at) => {
                const { Control, home } = CONTROLS[id];
                // One link per place: under the last control that lives there.
                const linked = !opens.includes(home) && !controls.slice(at + 1).some((next) => CONTROLS[next].home === home);
                return (
                    <div key={id} className="render-apphelp__control">
                        <Control />
                        {linked && <HomeLink placeId={home} />}
                    </div>
                );
            })}
            {opens.length > 0 && (
                <div className="render-apphelp__opens">
                    {opens.map((id) => <OpenButton key={id} placeId={id} />)}
                </div>
            )}
        </div>
    );
}
