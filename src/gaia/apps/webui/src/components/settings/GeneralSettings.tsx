// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { RadioGroup } from '../RadioGroup';
import { ResourceChoices } from '../ResourceChoices';
import { useChatStore } from '../../stores/chatStore';
import { useResourceMonitorStore } from '../../stores/resourceMonitorStore';
import type { ThemePreference } from '../../utils/theme';
import { DesktopAppSettings } from './DesktopAppSettings';
import { SettingsDisclosure } from './SettingsDisclosure';
import { UpdatesSection } from './UpdatesSection';
import { DEFAULT_CUSTOM, PALETTES, type CustomColors, type PaletteId } from '../../utils/palette';
import { formatShortcut } from '../../utils/platform';
import { visibleShortcuts } from '../ShortcutsDialog';
import { LOCALES, localeOptionLabel, type MessageKey } from '../../i18n/registry';
import { useT } from '../../i18n/useT';

const THEMES: Array<{ value: ThemePreference; label: MessageKey }> = [
    { value: 'light', label: 'settings.theme.light' },
    { value: 'dark', label: 'settings.theme.dark' },
    { value: 'system', label: 'settings.theme.system' },
];

const PALETTE_NAME: Record<PaletteId, MessageKey> = {
    default: 'palette.default',
    brass: 'palette.brass',
    stone: 'palette.stone',
    marble: 'palette.marble',
    glacier: 'palette.glacier',
    forest: 'palette.forest',
    sage: 'palette.sage',
    basalt: 'palette.basalt',
    gold: 'palette.gold',
    dusk: 'palette.dusk',
    custom: 'settings.colors.custom',
};

export function GeneralSettings() {
    const t = useT();
    const locale = useChatStore((s) => s.locale);
    const setLocale = useChatStore((s) => s.setLocale);
    const pref = useChatStore((s) => s.themePreference);
    const setPref = useChatStore((s) => s.setThemePreference);
    const palette = useChatStore((s) => s.palette);
    const setPalette = useChatStore((s) => s.setPalette);
    const custom = useChatStore((s) => s.customColors);
    const setCustom = useChatStore((s) => s.setCustomColors);
    const chatIcons = useChatStore((s) => s.chatIcons);
    const setChatIcons = useChatStore((s) => s.setChatIcons);
    const showResources = useResourceMonitorStore((s) => s.visible);
    const setShowResources = useResourceMonitorStore((s) => s.setVisible);
    const pick = (key: keyof CustomColors) => (e: React.ChangeEvent<HTMLInputElement>) =>
        setCustom({ ...custom, [key]: e.target.value.toUpperCase() });

    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.general')}</h2>
            <div className="settings-field">
                <label className="settings-label" htmlFor="ui-language">{t('settings.language')}</label>
                <select
                    id="ui-language"
                    className="settings-input"
                    value={locale}
                    onChange={(e) => setLocale(e.target.value)}
                >
                    {LOCALES.map(({ meta }) => (
                        <option key={meta.code} value={meta.code} lang={meta.code} dir={meta.dir}>
                            {localeOptionLabel(meta)}
                        </option>
                    ))}
                </select>
            </div>
            <div className="settings-field">
                <span className="settings-label" id="appearance-label">{t('settings.appearance')}</span>
                <RadioGroup className="segmented" aria-labelledby="appearance-label">
                    {THEMES.map((th) => (
                        <button
                            key={th.value}
                            type="button"
                            role="radio"
                            aria-checked={pref === th.value}
                            className={pref === th.value ? 'is-active' : ''}
                            onClick={() => setPref(th.value)}
                        >
                            {t(th.label)}
                        </button>
                    ))}
                </RadioGroup>
            </div>
            <div className="settings-field">
                <label className="setting-row">
                    <span>{t('settings.chatIcons')}</span>
                    <span className="toggle-switch">
                        <input
                            type="checkbox"
                            checked={chatIcons}
                            onChange={(e) => setChatIcons(e.target.checked)}
                            aria-label={t('settings.chatIcons')}
                            aria-describedby="chat-icons-hint"
                        />
                        <span className="toggle-track" />
                    </span>
                </label>
                <span className="settings-hint" id="chat-icons-hint">{t('settings.chatIconsHint')}</span>
            </div>
            <div className="settings-field">
                <label className="setting-row">
                    <span>{t('resources.settings')}</span>
                    <span className="toggle-switch">
                        <input
                            type="checkbox"
                            checked={showResources}
                            onChange={(e) => setShowResources(e.target.checked)}
                            aria-label={t('resources.settings')}
                            aria-describedby="resources-hint"
                        />
                        <span className="toggle-track" />
                    </span>
                </label>
                <span className="settings-hint" id="resources-hint">{t('resources.settingsHint')}</span>
            </div>
            <SettingsDisclosure title={t('resources.choose')} titleId="resource-choices-label">
                <ResourceChoices />
            </SettingsDisclosure>
            <SettingsDisclosure title={t('settings.colors')} titleId="palette-label" defaultOpen={palette === 'custom'}>
                <RadioGroup className="palette-grid" aria-labelledby="palette-label">
                    {PALETTES.map((p) => (
                        <button
                            key={p.id}
                            type="button"
                            role="radio"
                            aria-checked={palette === p.id}
                            className={`palette-tile${palette === p.id ? ' is-active' : ''}`}
                            onClick={() => setPalette(p.id)}
                        >
                            <span className="palette-swatch" aria-hidden="true">
                                {p.swatch.map((c) => <i key={c} style={{ background: c }} />)}
                            </span>
                            {t(PALETTE_NAME[p.id])}
                        </button>
                    ))}
                    <button
                        type="button"
                        role="radio"
                        aria-checked={palette === 'custom'}
                        className={`palette-tile${palette === 'custom' ? ' is-active' : ''}`}
                        onClick={() => setPalette('custom')}
                    >
                        <span className="palette-swatch" aria-hidden="true">
                            <i style={{ background: custom.base }} />
                            <i style={{ background: custom.accent }} />
                        </span>
                        {t('settings.colors.custom')}
                    </button>
                </RadioGroup>
                {palette === 'custom' && (
                    <div className="palette-custom">
                        <label className="palette-color" htmlFor="custom-accent">
                            <input id="custom-accent" type="color" value={custom.accent} onChange={pick('accent')} />
                            <span>{t('settings.colors.accent')}<small>{t('settings.colors.accentHint')}</small></span>
                        </label>
                        <label className="palette-color" htmlFor="custom-base">
                            <input id="custom-base" type="color" value={custom.base} onChange={pick('base')} />
                            <span>{t('settings.colors.base')}<small>{t('settings.colors.baseHint')}</small></span>
                        </label>
                        <button type="button" className="btn-secondary" onClick={() => setCustom(DEFAULT_CUSTOM)}>{t('settings.colors.reset')}</button>
                    </div>
                )}
            </SettingsDisclosure>
            <DesktopAppSettings />
            <UpdatesSection />
            <SettingsDisclosure title={t('settings.shortcuts')} targetId="shortcuts">
                <dl className="shortcut-list">
                    {visibleShortcuts().map(({ label, keys }) => (
                        <div key={label} className="shortcut-row">
                            <dt><kbd dir="ltr">{formatShortcut(keys)}</kbd></dt>
                            <dd>{t(label)}</dd>
                        </div>
                    ))}
                </dl>
            </SettingsDisclosure>
        </div>
    );
}
