// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useId, useState, type ComponentType } from 'react';
import { Brain, Clock, FileText, Settings, type LucideIcon } from 'lucide-react';
import * as memoryApi from '../../services/memoryApi';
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
        label: t.compose((say) => say('failedTurn.openSettings', { tab: say(`settings.section.${section}`) })),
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

/** Shows only what the server last confirmed, never the value it was asked to save. */
function MemoryControl() {
    const t = useT();
    const [enabled, setEnabled] = useState<boolean | null>(null);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        let live = true;
        memoryApi.getMemorySettings()
            .then((s) => { if (live) setEnabled(s.memory_enabled); })
            .catch((err) => { if (live) setError(errorText(err)); });
        return () => { live = false; };
    }, []);

    const toggle = useCallback(async () => {
        if (enabled === null) return;
        setSaving(true);
        setError(null);
        try {
            const saved = await memoryApi.updateMemorySettings({ memory_enabled: !enabled });
            setEnabled(saved.memory_enabled);
        } catch (err) {
            setError(errorText(err));
        } finally {
            setSaving(false);
        }
    }, [enabled]);

    return (
        <>
            <Switch
                label={t('settings.memory.remember')}
                checked={enabled === true}
                disabled={enabled === null || saving}
                busy={saving}
                onToggle={() => void toggle()}
            />
            {error && <p className="render-apphelp__error" role="alert">{error}</p>}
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
    const locale = useChatStore((s) => s.locale);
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
    for (const item of data.items) {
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
