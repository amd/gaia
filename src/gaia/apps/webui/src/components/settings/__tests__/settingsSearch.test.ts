// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What the Settings search finds: plain names, other words for a setting, typos, and nothing for nonsense. */

import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { SEARCH_ENTRIES, fold, searchSettings, type SearchEntry } from '../settingsSearch';
import { LOCALES, translate, type MessageKey } from '../../../i18n/registry';
import { useDeviceStore } from '../../../stores/deviceStore';

type Win = { gaiaAPI?: unknown; gaiaUpdater?: unknown; gaiaBrowserPane?: unknown };
const win = window as unknown as Win;
const asDesktopApp = () => { win.gaiaAPI = { tray: {} }; win.gaiaUpdater = {}; };
/** The desktop app on a PC with device pairing on: every setting shows. */
const everythingShown = () => { asDesktopApp(); win.gaiaBrowserPane = {}; useDeviceStore.setState({ available: true }); };

afterEach(() => { delete win.gaiaAPI; delete win.gaiaUpdater; delete win.gaiaBrowserPane; useDeviceStore.setState({ available: null }); });

const labels = (query: string, locale = 'en') => searchSettings(query, locale).map((e) => e.label);
const sections = (query: string, locale = 'en') => searchSettings(query, locale).map((e) => e.section);
const CODES = LOCALES.map((l) => l.meta.code);

/** `query` must put `label` in the first `within` results. */
type Case = [query: string, label: MessageKey, within?: number];

const FINDS: Case[] = [
    // The name, or the start of it.
    ['language', 'settings.language', 1],
    ['Keyboard shortcuts', 'settings.shortcuts', 1],
    ['keyboard', 'settings.shortcuts', 1],
    ['api key', 'settings.key.title', 1],
    ['local only', 'settings.privacy.localOnlyTitle', 1],
    ['logs', 'logs.title', 1],
    ['license', 'settings.about.license', 1],
    ['documentation', 'settings.about.docs', 1],
    ['run setup again', 'settings.setup.runAgain', 1],
    ['discord', 'settings.messaging.discord', 1],
    ['speed', 'readAloud.settings.speed', 1],
    ['customize', 'features.customize', 1],
    ['mcp', 'settings.advanced.mcp', 1],
    ['priv', 'settings.section.privacy', 1],
    ['notif', 'settings.section.notifications', 1],
    ['perm', 'settings.section.permissions', 1],
    ['agent', 'settings.section.agent', 1],
    // What people call it, which is not what the screen calls it.
    ['dark mode', 'settings.appearance', 1],
    ['night mode', 'settings.appearance', 1],
    ['theme', 'settings.appearance', 2],
    ['light', 'settings.appearance', 3],
    ['arabic', 'settings.language', 1],
    ['rtl', 'settings.language', 1],
    ['translation', 'settings.language', 1],
    ['hotkeys', 'settings.shortcuts', 1],
    ['keybindings', 'settings.shortcuts', 1],
    ['celsius', 'resources.choose', 1],
    ['fahrenheit', 'resources.choose', 1],
    ['tokens per second', 'resources.settings', 1],
    ['cpu usage', 'resources.settings', 1],
    ['accent color', 'settings.colors', 1],
    ['palette', 'settings.colors', 1],
    ['password', 'settings.key.title', 1],
    ['credentials', 'settings.key.title', 1],
    ['openai', 'settings.providers.addTitle', 1],
    ['endpoint', 'settings.providers.addTitle', 2],
    ['budget', 'settings.spend.title', 1],
    ['monthly limit', 'settings.spend.title', 1],
    ['billing', 'settings.spend.title', 1],
    ['context window', 'settings.ctx.label', 2],
    ['num ctx', 'settings.ctx.label', 2],
    ['ctx', 'settings.ctx.label', 2],
    ['reasoning', 'settings.think.label', 1],
    ['temperature', 'settings.sampling.temperature', 1],
    ['repeat penalty', 'settings.sampling.temperature', 1],
    ['vram', 'gpu.settingsTitle', 1],
    ['video memory', 'gpu.settingsTitle', 1],
    ['gguf', 'settings.custom.title', 1],
    ['hugging face', 'settings.custom.title', 1],
    ['delete model', 'settings.models.manage', 1],
    ['free disk space', 'settings.models.manage', 1],
    ['uninstall', 'settings.models.manage', 1],
    ['change model', 'runMode.settings.title', 1],
    ['default model', 'runMode.settings.title', 1],
    ['model in use', 'settings.model.inUseTitle', 1],
    ['stable diffusion', 'settings.section.images', 1],
    ['ocr', 'setup.job.vision', 1],
    ['screenshots', 'setup.job.vision', 1],
    ['yolo', 'settings.permissions.fullAccess', 1],
    ['auto approve', 'settings.permissions.fullAccess', 1],
    ['without asking', 'settings.permissions.fullAccess', 1],
    ['revoke', 'settings.permissions.chats', 2],
    ['plugin', 'settings.section.skills', 1],
    ['gmail', 'settings.section.connectors', 1],
    ['github', 'settings.section.connectors', 1],
    ['oauth', 'settings.section.connectors', 1],
    ['sign in', 'settings.section.connectors', 1],
    ['bot token', 'settings.messaging.discord', 1],
    ['cron', 'settings.section.automations', 1],
    ['reminder', 'settings.section.automations', 1],
    ['forget', 'settings.section.memory', 2],
    ['compaction', 'settings.memory.summarize', 1],
    ['embeddings', 'settings.memory.embedder.label', 1],
    ['rag', 'settings.memory.embedder.label', 1],
    ['mute', 'settings.alerts.sound', 1],
    ['banner', 'settings.alerts.when', 2],
    ['tts', 'settings.section.voice', 1],
    ['text to speech', 'settings.section.voice', 1],
    ['autoplay', 'readAloud.settings.auto', 4],
    ['offline', 'settings.privacy.localOnlyTitle', 2],
    ['air gapped', 'settings.privacy.localOnlyTitle', 1],
    ['data folder', 'settings.privacy.whereTitle', 1],
    ['diagnostics', 'settings.privacy.reportTitle', 1],
    ['bug report', 'settings.privacy.reportTitle', 2],
    ['backup', 'settings.privacy.undo', 1],
    ['checkpoints', 'settings.privacy.undo', 1],
    ['auto delete', 'settings.privacy.retention', 1],
    ['clear history', 'settings.privacy.deleteTitle', 1],
    ['wipe', 'settings.privacy.deleteTitle', 1],
    ['lemonade', 'settings.advanced.serverTitle', 1],
    ['port', 'settings.advanced.serverTitle', 1],
    ['vulkan', 'settings.advanced.serverTitle', 1],
    ['llama.cpp', 'settings.advanced.serverTitle', 1],
    ['model id', 'settings.advanced.customTitle', 1],
    ['debug', 'logs.title', 3],
    ['changelog', 'settings.about.whatsNew', 3],
    ['build number', 'settings.about.copy', 2],
    ['help', 'settings.about.docs', 1],
    ['wizard', 'settings.setup.runAgain', 2],
    ['lightweight', 'features.customize', 2],
    ['hybrid', 'settings.section.model', 1],
    ['gaiacpp', 'settings.section.agent', 1],
    ['lazy tool loading', 'settings.advanced.dynamicTitle', 1],
    ['model context protocol', 'settings.advanced.mcp', 1],
    // Word order, case, spacing and punctuation.
    ['size context', 'settings.ctx.label', 1],
    ['chats delete', 'settings.privacy.deleteTitle', 2],
    ['MODEL   provider', 'settings.section.model', 1],
    ['  Local   ONLY  ', 'settings.privacy.localOnlyTitle', 1],
    ['local-only', 'settings.privacy.localOnlyTitle', 1],
    ['full-access', 'settings.permissions.fullAccess', 1],
    ['"api key"', 'settings.key.title', 1],
    ['read aloud?', 'readAloud.settings.auto', 1],
    ['voice mode?', 'settings.section.voice', 1],
    // Typing slips: a swapped, missing, extra or wrong letter.
    ['langauge', 'settings.language', 1],
    ['languge', 'settings.language', 1],
    ['apperance', 'settings.appearance', 1],
    ['notifcations', 'settings.section.notifications', 1],
    ['privcy', 'settings.section.privacy', 1],
    ['permisions', 'settings.section.permissions', 1],
    ['shortcts', 'settings.shortcuts', 1],
    ['keybord', 'settings.shortcuts', 1],
    ['devloper', 'settings.section.developer', 1],
    ['memroy', 'settings.section.memory', 1],
    ['contxt size', 'settings.ctx.label', 1],
    ['lemonde', 'settings.advanced.serverTitle', 1],
    ['bugdet', 'settings.spend.title', 1],
    ['diagnostcs', 'settings.privacy.reportTitle', 1],
];

const DESKTOP_FINDS: Case[] = [
    ['autostart', 'settings.desktop.startOnLogin', 3],
    ['start on login', 'settings.desktop.startOnLogin', 3],
    ['sign in', 'settings.desktop.startOnLogin', 1],
    ['tray', 'settings.desktop.startMinimized', 3],
    ['keep running', 'settings.desktop.keepRunning', 1],
    ['updates', 'update.settings.title', 1],
    ['updtes', 'update.settings.title', 1],
    ['beta', 'update.settings.title', 1],
    ['release candidate', 'update.settings.title', 1],
    ['check for updates', 'update.settings.title', 1],
    ['downgrade', 'update.settings.title', 1],
    ['flash the taskbar', 'settings.alerts.flash', 1],
    ['prevent sleep', 'settings.alerts.keepAwakeTitle', 1],
    ['battery', 'settings.alerts.keepAwakeTitle', 1],
    ['hibernate', 'settings.alerts.keepAwakeTitle', 1],
    ['keep_awake', 'settings.alerts.keepAwakeTitle', 1],
    ['hibrenate', 'settings.alerts.keepAwakeTitle', 1],
];

const OTHER_LANGUAGES: Array<[locale: string, ...rest: Case]> = [
    ['es-419', 'modo oscuro', 'settings.appearance', 1],
    ['es-419', 'privacidad', 'settings.section.privacy', 1],
    ['es-419', 'notificaciones', 'settings.section.notifications', 1],
    ['es-419', 'clave api', 'settings.key.title', 2],
    ['es-419', 'contrasena', 'settings.key.title', 1],
    ['es-419', 'atajos', 'settings.shortcuts', 1],
    ['es-419', 'creacion de imagenes', 'settings.section.images', 1],
    ['es-419', 'sin conexion', 'settings.privacy.localOnlyTitle', 2],
    ['pt-BR', 'modo escuro', 'settings.appearance', 1],
    ['pt-BR', 'memoria', 'settings.section.memory', 1],
    ['pt-BR', 'privacidade', 'settings.section.privacy', 1],
    ['pt-BR', 'atalhos', 'settings.shortcuts', 1],
    ['pt-BR', 'notificacoes', 'settings.section.notifications', 1],
    ['pt-BR', 'orcamento', 'settings.spend.title', 1],
    // Swiss German writes ß as ss.
    ['de', 'Größe', 'images.settings.size', 1],
    ['de', 'Grösse', 'images.settings.size', 1],
    ['de', 'GROSSE', 'images.settings.size', 1],
    ['ar', 'الخصوصية', 'settings.section.privacy', 1],
    ['ar', 'الوضع الداكن', 'settings.appearance', 1],
    ['ar', 'الذاكرة', 'settings.section.memory', 1],
    ['ar', 'اختصارات', 'settings.shortcuts', 1],
    // Arabic labels carry their English in brackets, so English still finds them.
    ['ar', 'dark mode', 'settings.appearance', 1],
    ['ar', 'privacy', 'settings.section.privacy', 1],
    ['ar', 'api key', 'settings.key.title', 1],
];

const NOTHING = [
    'zzzz', 'qwertyuiop', 'asdfgh', 'xyzzy', 'kubernetes', 'bitcoin', 'printer', 'spreadsheet', 'weather',
    '🙂', '!!!', '....', '   ', '', '\n\t', '%%%', '()[]{}', '\\', '<script>alert(1)</script>', 'null', 'undefined',
    'xq', 'zx', 'jjjjjjjj', '1234567890', '😀😀😀😀',
];

function expectFound(query: string, label: MessageKey, within = 3, locale = 'en') {
    const at = labels(query, locale).indexOf(label);
    expect(at, `"${query}" (${locale}) should find ${label}; got ${labels(query, locale).slice(0, 6).join(', ') || 'nothing'}`).toBeGreaterThanOrEqual(0);
    expect(at, `"${query}" (${locale}) should list ${label} in the first ${within}; got ${labels(query, locale).slice(0, 6).join(', ')}`).toBeLessThan(within);
}

describe('what a search finds', () => {
    it.each(FINDS)('"%s" finds %s', (query, label, within) => expectFound(query, label, within));

    it.each(DESKTOP_FINDS)('in the desktop app, "%s" finds %s', (query, label, within) => {
        asDesktopApp();
        expectFound(query, label, within);
    });

    it.each(OTHER_LANGUAGES)('%s: "%s" finds %s', (locale, query, label, within) => expectFound(query, label, within, locale));

    it.each(NOTHING.map((q) => [q]))('%j finds nothing', (query) => {
        expect(labels(query)).toEqual([]);
    });

    it('lists a section first, then every setting in it', () => {
        const found = searchSettings('privacy', 'en');
        expect(found[0].label).toBe('settings.section.privacy');
        const inPrivacy = SEARCH_ENTRIES.filter((e) => e.section === 'privacy');
        for (const e of inPrivacy) expect(found, e.label).toContain(e);
        expect(found.slice(0, inPrivacy.length).every((e) => e.section === 'privacy')).toBe(true);
    });

    it('prefers a whole word to part of a longer one', () => {
        expect(labels('port')[0]).toBe('settings.advanced.serverTitle');
        expect(labels('port')).toContain('settings.language');
    });

    it('narrows as more words are typed', () => {
        const one = labels('model');
        const two = labels('model server');
        expect(one.length).toBeGreaterThan(two.length);
        for (const label of two) expect(one).toContain(label);
        expect(two[0]).toBe('settings.advanced.serverTitle');
    });

    it('guesses at a typo only when nothing matches as typed', () => {
        // "modal" is one letter from "model"; "model" itself must not drag in look-alikes.
        const exact = searchSettings('model', 'en');
        for (const e of exact) expect(fold([translate('en', e.label, e.params), translate('en', `settings.section.${e.section}` as MessageKey), ...(e.also ?? []).map((k) => translate('en', k)), e.words ? translate('en', e.words) : ''].join(' '), 'en')).toContain('model');
        expect(labels('modal').length).toBeGreaterThan(0);
    });

    it('does not guess at short words', () => {
        expect(labels('gpx')).toEqual([]);
        expect(labels('ttz')).toEqual([]);
    });
});

describe('settings this install does not have', () => {
    const DESKTOP_ONLY: MessageKey[] = [
        'settings.desktop.keepRunning', 'settings.desktop.startOnLogin', 'settings.desktop.startMinimized', 'update.settings.title', 'settings.alerts.flash', 'settings.alerts.keepAwakeTitle',
    ];

    it('are left out in the browser, whatever is typed', () => {
        for (const query of ['autostart', 'tray', 'updates', 'beta', 'check for updates', 'flash', 'keep awake', 'battery', 'start', 'desktop', 'general', 'a', 'e']) {
            for (const label of labels(query)) expect(DESKTOP_ONLY, `"${query}"`).not.toContain(label);
        }
        expect(labels('autostart')).toEqual([]);
        expect(labels('check for updates')).toEqual([]);
    });

    it.each(CODES)('finds Browser only with the browser pane, including a cached search (%s)', (locale) => {
        const query = translate(locale, 'settings.section.browser');
        expect(sections(query, locale)).not.toContain('browser');
        asDesktopApp();
        expect(sections(query, locale)).not.toContain('browser');
        win.gaiaBrowserPane = {};
        expect(sections(query, locale)).toContain('browser');
        delete win.gaiaBrowserPane;
        expect(sections(query, locale)).not.toContain('browser');
    });

    it('find Phones and tablets only on a PC with device pairing on', () => {
        expect(labels('Phones and tablets')).not.toContain('settings.section.devices');
        useDeviceStore.setState({ available: false });
        expect(labels('Phones and tablets')).not.toContain('settings.section.devices');
        useDeviceStore.setState({ available: true });
        expect(labels('Phones and tablets')[0]).toBe('settings.section.devices');
    });

    it('come back the moment the desktop app is there', () => {
        asDesktopApp();
        for (const label of DESKTOP_ONLY) expect(labels(translate('en', label, SEARCH_ENTRIES.find((e) => e.label === label)!.params))).toContain(label);
    });
});

describe('every setting in the index', () => {
    const everywhere = () => { everythingShown(); return SEARCH_ENTRIES; };
    const sameName = (entry: SearchEntry, locale: string) => {
        const name = fold(translate(locale, entry.label, entry.params), locale);
        return SEARCH_ENTRIES.filter((e) => fold(translate(locale, e.label, e.params), locale) === name).length;
    };

    it.each(CODES)('is found first by its own name (%s)', (locale) => {
        for (const entry of everywhere()) {
            const name = translate(locale, entry.label, entry.params);
            const at = searchSettings(name, locale).indexOf(entry);
            expect(at, `${entry.label} by "${name}"`).toBeGreaterThanOrEqual(0);
            expect(at, `${entry.label} by "${name}"`).toBeLessThan(sameName(entry, locale));
        }
    });

    it.each(CODES)('is found by its name in capitals, and by the first half of it (%s)', (locale) => {
        for (const entry of everywhere()) {
            const name = translate(locale, entry.label, entry.params);
            expect(searchSettings(name.toLocaleUpperCase(locale), locale), `${entry.label} in capitals`).toContain(entry);
            const half = fold(name, locale).slice(0, Math.max(2, Math.ceil(fold(name, locale).length / 2)));
            expect(searchSettings(half, locale), `${entry.label} by "${half}"`).toContain(entry);
        }
    });

    it.each(CODES)('is found by each other word people call it (%s)', (locale) => {
        for (const entry of everywhere()) {
            if (!entry.words) continue;
            for (const word of fold(translate(locale, entry.words), locale).split(' ')) {
                expect(searchSettings(word, locale), `${entry.label} by "${word}"`).toContain(entry);
            }
        }
    });

    it('is found with one letter of its name mistyped', () => {
        for (const entry of everywhere()) {
            const words = fold(translate('en', entry.label, entry.params), 'en').split(' ');
            const longest = [...words].sort((a, b) => b.length - a.length)[0];
            if (longest.length < 6) continue;
            // Swap two letters in the middle: the commonest slip.
            const mid = Math.floor(longest.length / 2);
            if (longest[mid] === longest[mid - 1]) continue;
            const typo = longest.slice(0, mid - 1) + longest[mid] + longest[mid - 1] + longest.slice(mid + 1);
            expect(searchSettings(typo, 'en'), `${entry.label} by "${typo}"`).toContain(entry);
        }
    });

    it('is named once per section, and every string it uses is translated', () => {
        const ids = SEARCH_ENTRIES.map((e) => `${e.section}:${e.label}`);
        expect(new Set(ids).size).toBe(ids.length);
        for (const locale of CODES) {
            for (const e of SEARCH_ENTRIES) {
                for (const key of [e.label, ...(e.also ?? []), ...(e.words ? [e.words] : [])]) {
                    // Throws if the message needs a {param} the index does not pass.
                    expect(translate(locale, key, key === e.label ? e.params : undefined).trim(), key).not.toBe('');
                }
            }
        }
    });

    it('points only at places the settings panes really render', () => {
        const dir = join(__dirname, '..');
        const source = readdirSync(dir).filter((f) => f.endsWith('.tsx')).map((f) => readFileSync(join(dir, f), 'utf8')).join('\n');
        const renders = (target: string): boolean => {
            // `[id="…"]` for an id the colour-literal check would read as hex (`#fea…`).
            const idMatch = /^(?:#([\w-]+)|\[id="([\w-]+)"\])$/.exec(target);
            const id = idMatch?.[1] ?? idMatch?.[2];
            if (id) {
                return source.includes(`id="${id}"`) || source.includes(`titleId="${id}"`)
                    // The tray switches take their id from the setting's key.
                    || (id.startsWith('desktop-') && source.includes('id={`desktop-${key}`}') && source.includes(`key: '${id.slice('desktop-'.length)}'`));
            }
            const named = /^\[data-settings-target="([\w-]+)"\]$/.exec(target)?.[1];
            if (named) return source.includes(`data-settings-target="${named}"`) || source.includes(`targetId="${named}"`);
            const testId = /^\[data-testid="([\w-]+)"\]$/.exec(target)?.[1];
            if (testId) return source.includes(`data-testid="${testId}"`);
            const cls = /^\.([\w-]+)$/.exec(target)?.[1];
            return !!cls && new RegExp(`className="[^"]*\\b${cls}\\b`).test(source);
        };
        for (const { target, label } of SEARCH_ENTRIES) {
            if (target) expect(renders(target), `${label} → ${target}`).toBe(true);
        }
    });

    it('covers every section', () => {
        const SECTIONS = ['general', 'setup', 'agent', 'model', 'features', 'images', 'permissions', 'skills', 'connectors', 'messaging', 'devices', 'automations', 'memory', 'browser', 'notifications', 'voice', 'privacy', 'advanced', 'developer', 'about'];
        expect([...new Set(SEARCH_ENTRIES.map((e) => e.section))].sort()).toEqual([...SECTIONS].sort());
    });
});

describe('under stress', () => {
    /** A small fixed-seed generator, so a failure can be reproduced. */
    const random = (seed: number) => () => {
        seed = (seed * 1664525 + 1013904223) >>> 0;
        return seed / 2 ** 32;
    };
    const ALPHABET = 'abcdefghijklmnopqrstuvwxyz     0123456789-_&.,\'"()[]{}*+?^$|\\/éñçãøßıİΩжש中あ🙂‏⁨́';

    it('never throws, repeats itself, or returns a hidden or unknown setting', () => {
        const next = random(20261209);
        const chars = [...ALPHABET];
        for (let n = 0; n < 4000; n++) {
            const length = Math.floor(next() * 24);
            let query = '';
            for (let i = 0; i < length; i++) query += chars[Math.floor(next() * chars.length)];
            const locale = CODES[n % CODES.length];
            const found = searchSettings(query, locale);
            expect(new Set(found).size, query).toBe(found.length);
            for (const e of found) {
                expect(SEARCH_ENTRIES, query).toContain(e);
                expect(e.shown?.() ?? true, query).toBe(true);
            }
            expect(searchSettings(query, locale), query).toEqual(found);
        }
    });

    it('survives any real word scrambled or cut short', () => {
        const next = random(7);
        everythingShown();
        for (const entry of SEARCH_ENTRIES) {
            const name = fold(translate('en', entry.label, entry.params), 'en');
            for (let n = 0; n < 20; n++) {
                const from = Math.floor(next() * name.length);
                const piece = name.slice(from, from + 1 + Math.floor(next() * 12));
                const shuffled = [...piece].sort(() => next() - 0.5).join('');
                expect(() => searchSettings(piece, 'en')).not.toThrow();
                expect(() => searchSettings(shuffled, 'en')).not.toThrow();
                // Any run of letters taken from a name still finds that name.
                if (piece.trim()) expect(searchSettings(piece, 'en'), `${entry.label} by "${piece}"`).toContain(entry);
            }
        }
    });

    it('stays quick on huge and hostile input', () => {
        const hostile = [
            'a'.repeat(100_000),
            'settings '.repeat(20_000),
            'privcy '.repeat(5_000),
            'x'.repeat(39) + ' ' + 'notifcations '.repeat(2_000),
            '(a+)+$'.repeat(2_000),
            '́'.repeat(50_000),
            'ﷺ'.repeat(5_000),
            'ı'.repeat(10_000) + 'İ'.repeat(10_000),
        ];
        const started = performance.now();
        for (const query of hostile) for (const locale of CODES) searchSettings(query, locale);
        expect(performance.now() - started).toBeLessThan(5000);
        expect(labels('a'.repeat(100_000))).toEqual([]);
    });

    it('answers a burst of typing well inside a frame each', () => {
        const typed = 'keyboard shortcuts for the model server context window';
        searchSettings('warm', 'en');
        const started = performance.now();
        for (let round = 0; round < 50; round++) {
            for (let i = 1; i <= typed.length; i++) searchSettings(typed.slice(0, i), 'en');
        }
        const each = (performance.now() - started) / (50 * typed.length);
        expect(each).toBeLessThan(8);
    });

    it('treats every way of writing the same text alike', () => {
        const same = [
            ['local only', 'LOCAL ONLY', 'Local Only', 'local\tonly', 'ｌｏｃａｌ ｏｎｌｙ', 'local—only', 'lócal only'],
            ['privacy', 'PRIVACY', 'Ｐｒｉｖａｃｙ', ' privacy ', 'privacy.', '«privacy»'],
        ];
        for (const group of same) {
            const want = labels(group[0]);
            expect(want.length).toBeGreaterThan(0);
            for (const query of group.slice(1)) expect(labels(query), query).toEqual(want);
        }
        expect(sections('creación', 'es-419')).toEqual(sections('creacion', 'es-419'));
    });
});
