// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Download, Sparkles, Trash2 } from 'lucide-react';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { useThemeStore } from '../../stores/themeStore';
import { useT } from '../../i18n/useT';
import { customThemeIdOf, toCustomThemeSelection } from '../../utils/palette';
import { requestErrorText } from '../../utils/requestErrors';
import type { CustomTheme } from '../../types';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { AddThemesFromLink } from './AddThemesFromLink';

interface ThemeGroup {
    key: string;
    label: string;
    primary: CustomTheme;
    variants: CustomTheme[];
}

function groupThemes(themes: readonly CustomTheme[], mode: 'light' | 'dark'): ThemeGroup[] {
    const byLabel = new Map<string, CustomTheme[]>();
    for (const item of themes) {
        const list = byLabel.get(item.label) ?? [];
        list.push(item);
        byLabel.set(item.label, list);
    }
    return [...byLabel.entries()].map(([label, variants]) => {
        const primary = variants.find((v) => v.mode === mode) ?? variants[0];
        return { key: primary.id, label, primary, variants };
    });
}

/** Installed custom themes under ~/.gaia/themes/, link installer, and export/remove actions. */
export function CustomThemesSection({ onUseSkill }: { onUseSkill?: (name: string) => void }) {
    const t = useT();
    const palette = useChatStore((s) => s.palette);
    const mode = useChatStore((s) => s.theme);
    const setPalette = useChatStore((s) => s.setPalette);
    const setThemePreference = useChatStore((s) => s.setThemePreference);

    const themes = useThemeStore((s) => s.themes);
    const invalid = useThemeStore((s) => s.invalid);
    const loadThemes = useThemeStore((s) => s.loadThemes);
    const removeTheme = useThemeStore((s) => s.removeTheme);

    const [removing, setRemoving] = useState<{ item: CustomTheme; busy: boolean } | null>(null);
    const [actionError, setActionError] = useState<string | null>(null);

    const refresh = useCallback(() => {
        void loadThemes();
    }, [loadThemes]);

    useEffect(() => {
        refresh();
        window.addEventListener('focus', refresh);
        return () => window.removeEventListener('focus', refresh);
    }, [refresh]);

    const activeId = customThemeIdOf(palette);
    const groups = useMemo(() => groupThemes(themes, mode), [themes, mode]);

    const selectGroup = (group: ThemeGroup) => {
        const target = group.variants.find((v) => v.mode === mode) ?? group.primary;
        setPalette(toCustomThemeSelection(target.id));
        if (target.mode !== mode) {
            setThemePreference(target.mode);
        }
    };

    const handleExport = async (item: CustomTheme) => {
        setActionError(null);
        try {
            const blob = await api.exportThemeZip(item.id);
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `${item.id}.zip`;
            document.body.appendChild(a);
            a.click();
            a.remove();
            URL.revokeObjectURL(url);
        } catch (err) {
            setActionError(requestErrorText(err, t));
        }
    };

    const confirmRemove = async () => {
        if (!removing) return;
        const target = removing.item;
        setRemoving({ item: target, busy: true });
        setActionError(null);
        try {
            await removeTheme(target.id);
            if (activeId === target.id) setPalette('default');
        } catch (err) {
            setActionError(requestErrorText(err, t));
        } finally {
            setRemoving(null);
        }
    };

    return (
        <div className="custom-themes-section">
            <div className="custom-themes-header">
                <span className="settings-label">{t('settings.themes.heading')}</span>
                {onUseSkill && (
                    <button
                        type="button"
                        className="btn-secondary custom-themes-create"
                        onClick={() => onUseSkill('themes')}
                    >
                        <Sparkles size={13} aria-hidden="true" />
                        {t('settings.themes.create')}
                    </button>
                )}
            </div>
            {actionError && <p className="settings-error" role="alert">{actionError}</p>}
            {groups.length > 0 ? (
                <div className="palette-grid custom-themes-grid">
                    {groups.map((group) => {
                        const isActive = group.variants.some((v) => v.id === activeId);
                        const hasWallpaper = group.variants.some((v) => Boolean(v.wallpapers?.home || v.wallpapers?.chat));
                        return (
                            <div key={group.key} className={`custom-theme-card${isActive ? ' is-active' : ''}`}>
                                <button
                                    type="button"
                                    role="radio"
                                    aria-checked={isActive}
                                    className="custom-theme-pick"
                                    onClick={() => selectGroup(group)}
                                >
                                    <span className="palette-swatch" aria-hidden="true">
                                        {group.primary.swatch.map((c, idx) => <i key={`${c}-${idx}`} style={{ background: c }} />)}
                                    </span>
                                    <span className="custom-theme-meta">
                                        <span className="custom-theme-name">{group.label}</span>
                                        {hasWallpaper && <span className="theme-mode-badge">{t('settings.themes.wallpaper')}</span>}
                                    </span>
                                </button>
                                <div className="custom-theme-actions">
                                    <button
                                        type="button"
                                        className="icon-btn"
                                        onClick={() => void handleExport(group.primary)}
                                        aria-label={t('settings.themes.exportAria', { name: group.label })}
                                        title={t('settings.themes.export')}
                                    >
                                        <Download size={13} aria-hidden="true" />
                                    </button>
                                    <button
                                        type="button"
                                        className="icon-btn"
                                        onClick={() => setRemoving({ item: group.primary, busy: false })}
                                        aria-label={t('settings.themes.removeAria', { name: group.label })}
                                        title={t('settings.themes.remove')}
                                    >
                                        <Trash2 size={13} aria-hidden="true" />
                                    </button>
                                </div>
                            </div>
                        );
                    })}
                </div>
            ) : (
                <p className="settings-hint">{t('settings.themes.empty', { path: '~/.gaia/themes' })}</p>
            )}
            {Object.keys(invalid).length > 0 && (
                <div className="settings-card" role="alert">
                    <span className="settings-label">{t('settings.themes.skipped')}</span>
                    <ul className="grant-list">
                        {Object.entries(invalid).map(([name, reason]) => (
                            <li key={name}>{name}: {reason}</li>
                        ))}
                    </ul>
                </div>
            )}
            <AddThemesFromLink onAdded={refresh} />
            {removing && (
                <ConfirmSheet
                    title={t('settings.themes.removeTitle', { name: removing.item.label })}
                    confirmLabel={t('settings.themes.remove')}
                    cancelLabel={t('settings.themes.keep')}
                    danger
                    busy={removing.busy}
                    onConfirm={() => void confirmRemove()}
                    onCancel={() => setRemoving(null)}
                >
                    <p>{t('settings.themes.removeBody')}</p>
                </ConfirmSheet>
            )}
        </div>
    );
}
