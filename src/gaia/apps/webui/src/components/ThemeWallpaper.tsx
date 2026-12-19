// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import { useThemeStore } from '../stores/themeStore';
import { customThemeIdOf, resolveCustomThemeVariant } from '../utils/palette';
import './ThemeWallpaper.css';

export type WallpaperSurface = 'home' | 'chat';

interface ThemeWallpaperProps {
    surface: WallpaperSurface;
    onLoadedChange?: (loaded: boolean) => void;
}

/** Renders the active custom theme's local wallpaper for Home or Chat. */
export function ThemeWallpaper({ surface, onLoadedChange }: ThemeWallpaperProps) {
    const palette = useChatStore((s) => s.palette);
    const mode = useChatStore((s) => s.theme);
    const themes = useThemeStore((s) => s.themes);
    const revision = useThemeStore((s) => s.revision);

    const activeId = customThemeIdOf(palette);
    const resolved = activeId ? resolveCustomThemeVariant(themes, activeId, mode) : null;
    const spec = resolved?.wallpapers?.[surface] ?? null;
    const themeId = resolved?.id ?? null;
    const src = spec?.src ?? null;

    const [blobUrl, setBlobUrl] = useState<string | null>(null);
    const [failed, setFailed] = useState(false);

    useEffect(() => {
        if (!themeId || !src) {
            setBlobUrl(null);
            setFailed(false);
            onLoadedChange?.(false);
            return undefined;
        }
        const fetchAsset = api.fetchThemeAssetBlob;
        if (typeof fetchAsset !== 'function') {
            setBlobUrl(null);
            setFailed(true);
            onLoadedChange?.(false);
            return undefined;
        }

        const controller = new AbortController();
        let objectUrl: string | null = null;
        setFailed(false);

        fetchAsset(themeId, src, controller.signal)
            .then((blob) => {
                if (controller.signal.aborted) return;
                objectUrl = URL.createObjectURL(blob);
                setBlobUrl(objectUrl);
            })
            .catch(() => {
                if (controller.signal.aborted) return;
                setBlobUrl(null);
                setFailed(true);
                onLoadedChange?.(false);
            });

        return () => {
            controller.abort();
            if (objectUrl) URL.revokeObjectURL(objectUrl);
        };
    }, [themeId, src, revision, onLoadedChange]);

    if (!spec || !blobUrl || failed) return null;

    return (
        <div className={`theme-wallpaper theme-wallpaper--${surface}`} aria-hidden="true">
            <img
                className="theme-wallpaper-img"
                src={blobUrl}
                alt=""
                style={{
                    opacity: spec.opacity,
                    imageRendering: spec.rendering === 'pixelated' ? 'pixelated' : undefined,
                }}
                onLoad={() => onLoadedChange?.(true)}
                onError={() => {
                    setFailed(true);
                    onLoadedChange?.(false);
                }}
            />
        </div>
    );
}
