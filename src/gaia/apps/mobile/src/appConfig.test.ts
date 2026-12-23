// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { existsSync, readFileSync } from 'fs';
import { resolve } from 'path';

import type { ExpoConfig } from 'expo/config';

import { LOCALES } from '@webui/i18n/registry';
import { colors } from '@/ui/tokens/generated';

import appConfig, { readIosBundleId, readAppEnv, type AppEnv } from '../app.config';

function configFor(env: AppEnv): ExpoConfig {
    const saved = process.env.APP_ENV;
    process.env.APP_ENV = env;
    try {
        return appConfig();
    } finally {
        if (saved === undefined) delete process.env.APP_ENV;
        else process.env.APP_ENV = saved;
    }
}

function pluginOptions(config: ExpoConfig, name: string): Record<string, unknown> {
    for (const plugin of config.plugins ?? []) {
        if (Array.isArray(plugin) && plugin[0] === name) return (plugin as [string, Record<string, unknown>])[1];
    }
    throw new Error(`app.config.ts no longer applies ${name}`);
}

describe('app config', () => {
    it('takes the iOS bundle id from the environment and keeps the URL scheme fixed', () => {
        expect(readIosBundleId('production', {})).toBe('ai.amd.gaia.mobile');
        expect(readIosBundleId('development', { GAIA_IOS_BUNDLE_ID_DEV: '' })).toBe('ai.amd.gaia.mobile.dev');
        expect(readIosBundleId('production', { GAIA_IOS_BUNDLE_ID: 'com.example.gaia' })).toBe('com.example.gaia');
        expect(() => readIosBundleId('production', { GAIA_IOS_BUNDLE_ID: 'not a id' })).toThrow(/GAIA_IOS_BUNDLE_ID .* "not a id"/);

        const saved = process.env.GAIA_IOS_BUNDLE_ID;
        process.env.GAIA_IOS_BUNDLE_ID = 'com.example.gaia';
        try {
            const config = configFor('production');
            expect(config.ios?.bundleIdentifier).toBe('com.example.gaia');
            expect(config.scheme).toBe('ai.amd.gaia.mobile');
        } finally {
            if (saved === undefined) delete process.env.GAIA_IOS_BUNDLE_ID;
            else process.env.GAIA_IOS_BUNDLE_ID = saved;
        }
    });

    it('refuses to load without a known APP_ENV', () => {
        expect(() => readAppEnv(undefined)).toThrow(/APP_ENV .* not set/);
        expect(() => readAppEnv('staging')).toThrow(/"staging"/);
    });

    it('relaxes ATS for local networking and embeds the dev client only in development', () => {
        const dev = configFor('development');
        const prod = configFor('production');

        expect(dev.ios?.infoPlist?.NSAppTransportSecurity).toEqual({
            NSAllowsArbitraryLoads: false,
            NSAllowsLocalNetworking: true,
        });
        expect(pluginOptions(dev, './plugins/withCleartextHosts').hosts).toEqual(['10.0.2.2', '127.0.0.1', 'localhost']);
        expect(dev.plugins).toContain('expo-dev-client');

        // Production reaches the PC through the pinned native transport; arbitrary loads
        // stay off and the local-networking exception and dev client are gone.
        expect(prod.ios?.infoPlist?.NSAppTransportSecurity).toEqual({
            NSAllowsArbitraryLoads: false,
            NSAllowsLocalNetworking: false,
        });
        expect(pluginOptions(prod, './plugins/withCleartextHosts').hosts).toEqual([]);
        expect(prod.plugins).not.toContain('expo-dev-client');
    });

    it('trusts only system CAs on Android and turns off cloud backup', () => {
        const { securityConfig } = jest.requireActual('../plugins/withCleartextHosts') as { securityConfig: (hosts: string[]) => string };
        const release = securityConfig([]);
        expect(release).toContain('<base-config cleartextTrafficPermitted="false">');
        expect(release).toContain('<certificates src="system" />');
        expect(release).not.toMatch(/src="user"|debug-overrides|cleartextTrafficPermitted="true"/);
        expect(securityConfig(['10.0.2.2'])).toContain('<domain includeSubdomains="false">10.0.2.2</domain>');
        expect(configFor('production').android?.allowBackup).toBe(false);
        expect(configFor('development').android?.allowBackup).toBe(false);
    });

    it('keeps every storage domain out of cloud backup and device-to-device transfer', () => {
        const { extractionRules } = jest.requireActual('../plugins/withBackupExclusions') as { extractionRules: () => string };
        const rules = extractionRules();
        expect(rules).not.toContain('<include');
        for (const section of ['cloud-backup', 'device-transfer']) {
            const body = new RegExp(`<${section}>([\\s\\S]*?)</${section}>`).exec(rules)?.[1] ?? '';
            const domains = [...body.matchAll(/<exclude domain="(\w+)" path="\." \/>/g)].map((m) => m[1]);
            expect(domains.sort()).toEqual(
                ['database', 'device_database', 'device_file', 'device_root', 'device_sharedpref', 'external', 'file', 'root', 'sharedpref'],
            );
        }
        expect(configFor('production').plugins).toContain('./plugins/withBackupExclusions');
    });

    it('declares the web UI languages to iOS and Android', () => {
        expect(pluginOptions(configFor('development'), 'expo-localization').supportedLocales).toEqual(
            LOCALES.map((locale) => locale.meta.code),
        );
    });

    it('uses existing icon files, an opaque iOS icon, and the theme backgrounds', () => {
        const config = configFor('production');
        const file = (path: string | undefined): string => {
            const full = resolve(__dirname, '..', path ?? '');
            expect(existsSync(full)).toBe(true);
            return full;
        };
        // IHDR colour type, byte 25: 2 is RGB with no alpha, 6 is RGBA.
        const colorType = (full: string): number => readFileSync(full)[25];

        expect(config.icon).toBe(config.ios?.icon);
        expect(colorType(file(config.icon))).toBe(2);
        const adaptive = config.android?.adaptiveIcon;
        expect(colorType(file(adaptive?.foregroundImage))).toBe(6);
        expect(adaptive?.backgroundColor).toBe(colors.dark.bgPrimary);

        const splash = pluginOptions(config, 'expo-splash-screen') as {
            image: string;
            backgroundColor: string;
            dark: { backgroundColor: string };
        };
        expect(colorType(file(splash.image))).toBe(6);
        expect(splash.backgroundColor).toBe(colors.light.bgPrimary);
        expect(splash.dark.backgroundColor).toBe(colors.dark.bgPrimary);
    });

    it('localizes every iOS permission prompt and the app name in Arabic', () => {
        const config = configFor('development');
        const file = (config.locales as Record<string, string> | undefined)?.ar;
        expect(file).toBeDefined();
        const path = resolve(__dirname, '..', file as string);
        expect(existsSync(path)).toBe(true);
        const locale = JSON.parse(readFileSync(path, 'utf8')) as Record<string, unknown>;
        // Under `ios` only: Expo writes top-level keys to Android strings too, where they break release lint.
        expect(Object.keys(locale)).toEqual(['ios']);
        const arabic = locale.ios as Record<string, string>;

        const keys = new Set<string>(['CFBundleDisplayName']);
        for (const key of Object.keys(config.ios?.infoPlist ?? {})) {
            if (/^NS\w+UsageDescription$/.test(key)) keys.add(key);
        }
        const pluginKeys: Record<string, string> = {
            cameraPermission: 'NSCameraUsageDescription',
            microphonePermission: 'NSMicrophoneUsageDescription',
            photosPermission: 'NSPhotoLibraryUsageDescription',
        };
        for (const plugin of ['expo-camera', 'expo-audio']) {
            for (const [option, value] of Object.entries(pluginOptions(config, plugin))) {
                // A permission set to false writes no prompt.
                if (pluginKeys[option] && value !== false) keys.add(pluginKeys[option]);
            }
        }
        expect(Object.keys(arabic).sort()).toEqual([...keys].sort());
        for (const [key, value] of Object.entries(arabic)) {
            expect({ key, ok: value.trim() !== '' }).toEqual({ key, ok: true });
            // GAIA and Wi-Fi (plain or with the non-breaking hyphen U+2011) are names, kept in Latin as the in-app Arabic catalog keeps them.
            expect({ key, latin: value.replace(/GAIA|Wi[-\u2011]Fi/g, '').match(/[A-Za-z]/g) }).toEqual({ key, latin: null });
        }
        expect(arabic.NSLocalNetworkUsageDescription).toContain('Wi\u2011Fi');
        expect(arabic.NSLocalNetworkUsageDescription).not.toContain('Wi-Fi');
    });
});
