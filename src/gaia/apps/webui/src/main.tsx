// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import { EngineInstallScreen } from './components/EngineInstallScreen';
import { ErrorBoundary } from './components/ErrorBoundary';
import { LocaleNotices } from './components/LocaleLoadError';
import { isInstallScreen } from './utils/engineInstall';
import { purgeLegacyAlwaysAllow } from './stores/notificationStore';
import { applyTheme, markTitleBar, resolveTheme, syncTitleBar, watchTitleBarScrim } from './utils/theme';
import { applyPalette } from './utils/palette';
import { useChatStore } from './stores/chatStore';
import { DEFAULT_LOCALE, applyLocale, loadLocale } from './i18n/registry';
import { log } from './utils/logger';
import { registerServiceWorker } from './pwa/register';
import './styles/index.css';
import './styles/palettes.css';
import './styles/status.css';
import './styles/motion.css';

// Always-allow tool grants are session-scoped; drop anything an older build
// persisted so a past tick cannot silently approve tools in this session.
purgeLegacyAlwaysAllow();

markTitleBar();

// Paint the saved theme before React mounts; with none saved, follow the OS.
const savedTheme = localStorage.getItem('gaia-chat-theme');
applyTheme(resolveTheme(savedTheme === 'light' || savedTheme === 'dark' ? savedTheme : 'system'));
// Then the saved palette, which reads the theme it is painted in.
useChatStore.setState({ awaitingStatus: true });
const ui = useChatStore.getState();
applyPalette(ui.palette, ui.customColors, ui.theme);
// And the language, so an RTL layout never paints left-to-right first.
applyLocale(ui.locale);
// The window controls follow the language, because it moves the sidebar under them.
syncTitleBar();
watchTitleBarScrim();

function render(): void {
    ReactDOM.createRoot(document.getElementById('root')!).render(
        <React.StrictMode>
            <ErrorBoundary area="app" variant="window">
                <LocaleNotices>
                    {isInstallScreen() ? <EngineInstallScreen /> : <App />}
                </LocaleNotices>
            </ErrorBoundary>
        </React.StrictMode>,
    );
}

// The saved language's messages load before the first paint; only English is built in.
loadLocale(ui.locale).then(render, (e: unknown) => {
    log.system.error(`Couldn't load the "${ui.locale}" interface language; showing English.`, e);
    // The saved choice stays, so a reload tries it again.
    useChatStore.setState({ locale: DEFAULT_LOCALE, failedLocale: ui.locale });
    applyLocale(DEFAULT_LOCALE);
    syncTitleBar();
    render();
});

window.addEventListener('load', () => {
    void registerServiceWorker({
        isProduction: import.meta.env.PROD,
        protocol: window.location.protocol,
        serviceWorker: 'serviceWorker' in navigator ? navigator.serviceWorker : undefined,
    });
});
