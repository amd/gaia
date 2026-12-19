// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { CLAIMS_ESCAPE } from '../../hooks/useEscapeToClose';
import { requestErrorText } from '../../utils/requestErrors';
import type { ThemeLinkEntry, ThemeLinkPreview } from '../../types';

/** Preview and install custom themes or theme packs from a pasted HTTPS link. */
export function AddThemesFromLink({ onAdded }: { onAdded: () => void }) {
    const t = useT();
    const [url, setUrl] = useState('');
    const [busy, setBusy] = useState<'preview' | 'add' | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [preview, setPreview] = useState<ThemeLinkPreview | null>(null);
    const [picked, setPicked] = useState<Set<string>>(new Set());
    const [status, setStatus] = useState<string | null>(null);

    const addable = (entry: ThemeLinkEntry) => !entry.error;

    const read = async () => {
        const trimmed = url.trim();
        if (!trimmed) return;
        setBusy('preview');
        setError(null);
        setStatus(null);
        setPreview(null);
        try {
            const res = await api.previewThemeLink(trimmed);
            setPreview(res);
            setPicked(new Set(res.themes.filter((item) => addable(item) && !item.installed).map((item) => item.id)));
        } catch (err) {
            setError(requestErrorText(err, t));
        } finally {
            setBusy(null);
        }
    };

    const toggle = (id: string) => {
        setPicked((prev) => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
        });
    };

    const add = async () => {
        if (!preview || picked.size === 0) return;
        setBusy('add');
        setError(null);
        setStatus(null);
        try {
            const res = await api.addThemesFromLink(preview.link, [...picked], preview.pin, true);
            const names = res.added.map((a) => a.label);
            const failedCount = Object.keys(res.failed).length;
            if (names.length > 0) {
                setStatus(t('settings.themes.link.added', { count: names.length, names: names.join(', ') }));
                setPreview(null);
                setUrl('');
                onAdded();
            }
            if (failedCount > 0) {
                setError(t('settings.themes.link.failedSome', { count: failedCount }));
            }
        } catch (err) {
            setError(requestErrorText(err, t));
        } finally {
            setBusy(null);
        }
    };

    return (
        <div className="theme-link-import">
            <label className="settings-label" htmlFor="theme-link-input">{t('settings.themes.link.title')}</label>
            <div className="theme-link-row">
                <input
                    id="theme-link-input"
                    type="url"
                    className="settings-input"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                            e.preventDefault();
                            void read();
                        }
                    }}
                    {...CLAIMS_ESCAPE}
                    placeholder={t('settings.themes.link.placeholder')}
                />
                <button
                    type="button"
                    className="btn-secondary"
                    disabled={busy !== null || !url.trim()}
                    onClick={() => void read()}
                >
                    {busy === 'preview' ? <Loader2 size={13} className="spin" aria-hidden="true" /> : t('settings.themes.link.preview')}
                </button>
            </div>
            {error && <p className="settings-error" role="alert">{error}</p>}
            {status && <p className="settings-hint" role="status">{status}</p>}
            {preview && (
                <div className="theme-link-preview">
                    <ul className="theme-link-list">
                        {preview.themes.map((entry) => {
                            const canPick = addable(entry);
                            return (
                                <li key={entry.id} className="theme-link-item">
                                    <label className="theme-link-check">
                                        <input
                                            type="checkbox"
                                            disabled={!canPick || busy !== null}
                                            checked={canPick && picked.has(entry.id)}
                                            onChange={() => toggle(entry.id)}
                                        />
                                        <span className="palette-swatch" aria-hidden="true">
                                            {entry.swatch.map((c, idx) => <i key={`${c}-${idx}`} style={{ background: c }} />)}
                                        </span>
                                        <span className="theme-link-label">{entry.label}</span>
                                        <span className="theme-mode-badge">{t(entry.mode === 'light' ? 'settings.theme.light' : 'settings.theme.dark')}</span>
                                        {entry.has_wallpapers && (
                                            <span className="theme-mode-badge">{t('settings.themes.wallpaper')}</span>
                                        )}
                                        {entry.installed && (
                                            <span className="theme-mode-badge">{t('settings.themes.link.installed')}</span>
                                        )}
                                    </label>
                                    {entry.error && <span className="settings-error">{entry.error}</span>}
                                </li>
                            );
                        })}
                    </ul>
                    <button
                        type="button"
                        className="btn-secondary"
                        disabled={busy !== null || picked.size === 0}
                        onClick={() => void add()}
                    >
                        {busy === 'add' ? <Loader2 size={13} className="spin" aria-hidden="true" /> : t('settings.themes.link.add', { count: picked.size })}
                    </button>
                </div>
            )}
        </div>
    );
}
