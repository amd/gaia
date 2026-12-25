// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ExpoConfig } from 'expo/config';

export type AppEnv = 'development' | 'production';

// Also the URL scheme, which stays fixed because pairing links use it.
const APP_IDS: Record<AppEnv, string> = {
    development: 'ai.amd.gaia.mobile.dev',
    production: 'ai.amd.gaia.mobile',
};

// Android's dev build allows plain HTTP only to this computer: the emulator's alias for it, and loopback.
const DEV_HTTP_HOSTS = ['10.0.2.2', '127.0.0.1', 'localhost'];

// webui's LOCALES codes, in its order; Expo's config loader can't import its TypeScript, so src/appConfig.test.ts checks the copy.
const LOCALE_CODES = ['en', 'ar', 'pt-BR', 'es-419', 'de'];

// One text per permission, passed to every plugin that writes it, so plugin order can't change it.
const CAMERA_USE = 'GAIA uses the camera to scan the pairing code on your PC.';
const LOCAL_NETWORK_USE = 'GAIA uses this to talk to your PC directly over your home Wi\u2011Fi.';
// bgPrimary light and dark in src/ui/tokens/generated.ts; Expo's config loader can't import it, so src/appConfig.test.ts checks the copies.
const BACKGROUND_LIGHT = '#F2F1EE';
const BACKGROUND_DARK = '#20201E';

export function readAppEnv(value: string | undefined): AppEnv {
    if (value === 'development' || value === 'production') return value;
    throw new Error(
        `APP_ENV must be "development" or "production", but it is ${value === undefined ? 'not set' : `"${value}"`}. ` +
            'Set it on every Expo command, for example `APP_ENV=development npx expo start`; see src/gaia/apps/mobile/README.md.',
    );
}

const BUNDLE_ID_PATTERN = /^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/;

/** The iOS bundle id, from GAIA_IOS_BUNDLE_ID (production) or GAIA_IOS_BUNDLE_ID_DEV (development); unset or empty keeps the default. */
export function readIosBundleId(env: AppEnv, source: Record<string, string | undefined> = process.env): string {
    const name = env === 'development' ? 'GAIA_IOS_BUNDLE_ID_DEV' : 'GAIA_IOS_BUNDLE_ID';
    const value = source[name];
    if (value === undefined || value === '') return APP_IDS[env];
    if (BUNDLE_ID_PATTERN.test(value)) return value;
    throw new Error(
        `${name} must be a reverse-DNS bundle id such as "com.example.gaia", but it is "${value}". ` +
            'Unset it to keep the default; see src/gaia/apps/mobile/README.md.',
    );
}

export default function appConfig(): ExpoConfig {
    const env = readAppEnv(process.env.APP_ENV);
    const dev = env === 'development';
    const id = APP_IDS[env];
    const iosId = readIosBundleId(env);
    return {
        name: 'GAIA',
        slug: 'gaia-mobile',
        version: '0.1.0',
        scheme: id,
        userInterfaceStyle: 'automatic',
        icon: './assets/icon.png',
        // iOS permission prompts and the app name in Arabic; Expo writes ar.lproj/InfoPlist.strings from it.
        locales: { ar: './locales/ios/ar.json' },
        ios: {
            icon: './assets/icon.png',
            bundleIdentifier: iosId,
            supportsTablet: true,
            infoPlist: {
                // Only the dev client needs plain HTTP. Production leaves the key out: set to false, iOS refuses the paired PC as well.
                NSAppTransportSecurity: dev
                    ? { NSAllowsArbitraryLoads: false, NSAllowsLocalNetworking: true }
                    : { NSAllowsArbitraryLoads: false },
                NSLocalNetworkUsageDescription: LOCAL_NETWORK_USE,
            },
        },
        android: {
            package: id,
            adaptiveIcon: { foregroundImage: './assets/adaptive-icon-foreground.png', backgroundColor: BACKGROUND_DARK },
            // No cloud backup. plugins/withBackupExclusions also keeps every app file out of device-to-device
            // transfer, so a paired PC's records never reach another phone, where its Keystore key can't follow.
            allowBackup: false,
            // Android 14+ previews where back leads; React Native's BackHandler runs through OnBackPressedDispatcher.
            predictiveBackGestureEnabled: true,
        },
        plugins: [
            'expo-router',
            // Only development builds embed the Expo dev client.
            ...(dev ? ['expo-dev-client'] : []),
            ['expo-localization', { supportsRTL: true, supportedLocales: LOCALE_CODES }],
            ['expo-camera', { cameraPermission: CAMERA_USE, microphonePermission: false, barcodeScannerEnabled: true }],
            ['expo-audio', { microphonePermission: false, enableBackgroundPlayback: true, enableBackgroundRecording: false }],
            [
                'expo-splash-screen',
                {
                    image: './assets/splash-logo.png',
                    imageWidth: 200,
                    resizeMode: 'contain',
                    backgroundColor: BACKGROUND_LIGHT,
                    dark: { backgroundColor: BACKGROUND_DARK },
                },
            ],
            // Without the system's contrast scrim, the transparent button bar takes the style GAIA's theme sets.
            ['expo-navigation-bar', { enforceContrast: false }],
            ['./plugins/withCleartextHosts', { hosts: dev ? DEV_HTTP_HOSTS : [] }],
            './plugins/withBackupExclusions',
            './plugins/withNinjaJobs',
            './plugins/withWorkManagerKeep',
        ],
    };
}
