// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Interface languages.
 *
 * To add a language:
 *   1. Copy `locales/ar.ts` to `locales/<code>.ts` and translate every message.
 *      It is typed `Messages`, so tsc fails on a missing or misspelled key, and
 *      `__tests__/i18n.test.tsx` checks every registered locale against English.
 *   2. Add its `meta` to `locales/meta.ts`: BCP-47 `code`, `nativeName`,
 *      `englishName`, `dir` ('rtl' mirrors the layout), and `showEnglishInBrackets`.
 *   3. Add its loader to `LOADERS` below and its import to `allLocales.ts`.
 * The Settings > General language list and `<html lang dir>` pick it up; no
 * component changes. `jsx/` styles the bracketed English of any such language.
 *
 * A new string goes into `locales/en.ts` first, then into every other locale.
 */

import { en } from './locales/en';
import { META } from './locales/meta';
import type { Locale, LocaleMeta, MessageKey, PluralKey } from './types';

export type { Locale, LocaleMeta, MessageKey, PluralKey } from './types';

/** Registered locales, in the order Settings lists them. English is the source and comes first. */
export const LOCALES: readonly { readonly meta: LocaleMeta }[] = Object.values(META).map((meta) => ({ meta }));

export const DEFAULT_LOCALE = en.meta.code;

// Each language but English loads when picked, so the window parses and holds only the one it shows.
const LOADERS: Readonly<Record<string, () => Promise<Locale>>> = {
    ar: () => import('./locales/ar').then((m) => m.ar),
    'pt-BR': () => import('./locales/pt-BR').then((m) => m.ptBR),
    'es-419': () => import('./locales/es-419').then((m) => m.es419),
    de: () => import('./locales/de').then((m) => m.de),
};

const BY_CODE = new Map(LOCALES.map((l) => [l.meta.code, l.meta]));
const LOADED = new Map<string, Locale>([[en.meta.code, en]]);

export function isLocaleCode(code: unknown): code is string {
    return typeof code === 'string' && BY_CODE.has(code);
}

/** Make a language's messages available; `allLocales.ts` registers every one up front. */
export function registerLocale(locale: Locale): void {
    LOADED.set(locale.meta.code, locale);
}

export function isLocaleLoaded(code: string): boolean {
    return LOADED.has(code);
}

/** Load a language's messages before it is shown. */
export async function loadLocale(code: string): Promise<void> {
    if (LOADED.has(code)) return;
    const load = LOADERS[code];
    if (!load) throw unknownLocale(code);
    registerLocale(await load());
}

function unknownLocale(code: string): Error {
    return new Error(
        `Unknown UI locale "${code}". Registered: ${[...BY_CODE.keys()].join(', ')}. ` +
            'Add it to locales/meta.ts and LOADERS in src/i18n/registry.ts.',
    );
}

/**
 * The registered code for a system language tag: an exact match ("pt-BR"), else
 * a locale of the same language ("pt-PT" and "pt" read as "pt-BR", "es-MX" as "es-419", "de-AT" as "de"); undefined if none.
 */
export function matchLocale(tag: string): string | undefined {
    const wanted = tag.trim().replace(/_/g, '-').toLowerCase();
    if (!wanted) return undefined;
    const exact = LOCALES.find((l) => l.meta.code.toLowerCase() === wanted);
    if (exact) return exact.meta.code;
    const language = wanted.split('-')[0];
    return LOCALES.find((l) => l.meta.code.toLowerCase().split('-')[0] === language)?.meta.code;
}

export function getLocale(code: string): Locale {
    const locale = LOADED.get(code);
    if (locale) return locale;
    if (!BY_CODE.has(code)) throw unknownLocale(code);
    throw new Error(`UI locale "${code}" isn't loaded yet: await loadLocale("${code}") before showing it.`);
}

/** A language's name and direction, loaded or not. */
export function getLocaleMeta(code: string): LocaleMeta {
    const meta = BY_CODE.get(code);
    if (!meta) throw unknownLocale(code);
    return meta;
}

// Unicode isolates: LRI / RLI open a left-to-right / right-to-left island, PDI closes it.
const LRI = '\u2066';
const RLI = '\u2067';
const FSI = '\u2068';
const PDI = '\u2069';
const ISOLATES = /[\u2066-\u2069]/g;

/** `text` as its own bidi island, so neighbouring text can't reorder its brackets and punctuation. */
export function isolate(text: string, dir: 'ltr' | 'rtl'): string {
    return `${dir === 'rtl' ? RLI : LRI}${text}${PDI}`;
}

/** `text` without bidi isolates, for comparing what a label says. */
export function stripIsolates(text: string): string {
    return text.replace(ISOLATES, '');
}

/** "<label> (<hint>)", the hint kept whole when the label reads right to left. */
export function withHint(code: string, label: string, hint: string): string {
    return getLocaleMeta(code).dir === 'rtl' ? `${label} ${isolate(`(${hint})`, 'ltr')}` : `${label} (${hint})`;
}

/** How Settings lists a locale: "English", "العربية (Arabic)"; one without bracketed English shows only its own name. */
export function localeOptionLabel(meta: LocaleMeta): string {
    if (meta.nativeName === meta.englishName || !meta.showEnglishInBrackets) return meta.nativeName;
    return meta.dir === 'rtl'
        ? `${isolate(meta.nativeName, 'rtl')} ${isolate(`(${meta.englishName})`, 'ltr')}`
        : `${meta.nativeName} (${meta.englishName})`;
}

/** A message used as a param, so each language fills in its own wording of it. */
export interface MessageRef {
    readonly ref: MessageKey;
    readonly params?: Params;
}

export const ref = (key: MessageKey, params?: Params): MessageRef => ({ ref: key, params });

export type Param = string | number | MessageRef;
export type Params = { readonly [name: string]: Param };

/** A message in one language with no English brackets, for assembling a longer line. */
export type Say = (key: MessageKey, params?: Params) => string;

let variantPrefix: string | null = null;

/** Opt in to a variant of every message that has a `<prefix><key>` entry, e.g. the phone's "your PC" wording; the web never sets one. */
export function setVariantPrefix(prefix: string | null): void {
    variantPrefix = prefix;
}

/**
 * A key built at run time (often from backend data) can name no message. Tests fail on it;
 * a running app logs it and shows the English, else the key, so one bad key can't take a page down.
 */
function missingMessage(locale: Locale, key: string): string {
    const problem = `No UI message "${key}" in ${locale.meta.code} or English. Add it to src/i18n/locales/en.ts and every other locale.`;
    // The phone app compiles this file too, so no Vite-only import.meta here.
    const env = (globalThis as { process?: { env?: { NODE_ENV?: string } } }).process?.env?.NODE_ENV;
    if (env === 'test') throw new Error(problem);
    console.error(problem);
    return key ?? '';
}

function messageText(locale: Locale, key: MessageKey): string {
    const variant = variantPrefix === null ? undefined : (locale.messages as Readonly<Record<string, string>>)[variantPrefix + key];
    return variant ?? locale.messages[key] ?? en.messages[key] ?? missingMessage(locale, key);
}

/** The `.one` form when the language's own rule says so for `n` (Portuguese counts 0 as singular), else `key`. */
function pluralForLocale(locale: Locale, key: MessageKey, params: Params | undefined): MessageKey {
    const n = params?.n;
    if (typeof n !== 'number' || !key.endsWith('.other')) return key;
    const one = `${key.slice(0, -'.other'.length)}.one` as MessageKey;
    return one in locale.messages && new Intl.PluralRules(locale.meta.code).select(n) === 'one' ? one : key;
}

/** `isolateText`: wrap string params (names, folders, paths) so their own direction can't spill into the label. */
function fill(locale: Locale, key: MessageKey, params: Params | undefined, isolateText = false): string {
    return messageText(locale, pluralForLocale(locale, key, params)).replace(/\{(\w+)\}/g, (_, name: string) => {
        const value = params?.[name];
        if (value === undefined) {
            throw new Error(`Message "${key}" needs a {${name}} param, and the caller passed none.`);
        }
        if (typeof value === 'object') {
            // An object that names no message is broken data, not a missing translation.
            if (typeof value.ref !== 'string') throw new Error(`UI message "${key}" got an object for {${name}} that is not a message reference.`);
            return fill(locale, value.ref, value.params, isolateText);
        }
        if (!isolateText || typeof value !== 'string') return String(value);
        // A list GAIA built is only isolates and commas, which FSI would lay out left to right.
        return `${value.startsWith(FSI) ? RLI : FSI}${value}${PDI}`;
    });
}

/**
 * A message in `code`; a bracketed locale renders "<translation> (<English>)".
 * Each half is a bidi isolate: unwrapped, an RTL paragraph pulls the English's
 * brackets and final punctuation to the wrong end ("Good) (?evening").
 */
export function translate(code: string, key: MessageKey, params?: Params): string {
    return compose(code, (say) => say(key, params));
}

/**
 * A line `build` assembles from several messages, written once per language and
 * bracketed once: "فهرس المستندات، استعلم في ملف (Indexed documents, queried file)",
 * not a bracket after every piece. `build` also gets the language it is writing, so a
 * time or date in the English half can be English too.
 */
export function compose(code: string, build: (say: Say, code: string) => string): string {
    const locale = getLocale(code);
    const rtl = locale.meta.dir === 'rtl';
    const own = build((key, params) => fill(locale, key, params, rtl), code);
    if (!locale.meta.showEnglishInBrackets || locale === en) return own;
    const english = build((key, params) => fill(en, key, params, rtl), en.meta.code);
    if (own === english) return own;
    return `${isolate(own, locale.meta.dir)}${BRACKET_JOIN}${isolate(`(${english})`, 'ltr')}`;
}

/**
 * A message in `code` alone, never bracketed: for a short word joining pieces of a
 * line, e.g. "of" in "1.2K of 64K tokens", where "من (of)" would only get in the way.
 */
export function translateBare(code: string, key: MessageKey, params?: Params): string {
    const locale = getLocale(code);
    return fill(locale, key, params, locale.meta.dir === 'rtl');
}

const BRACKET_JOIN = ' ';

/**
 * A bracketed label as its two halves, so a renderer can keep each on one line
 * and wrap only between them; one part when the label isn't bracketed.
 */
export function bracketParts(label: string): string[] {
    const at = label.indexOf(`${PDI}${BRACKET_JOIN}${LRI}(`);
    return at < 0 ? [label] : [label.slice(0, at + 1), label.slice(at + 1 + BRACKET_JOIN.length)];
}

export interface GlossPart {
    readonly text: string;
    readonly gloss: boolean;
}

/** Where the isolate opened at `start` closes; a name inside the English nests its own. */
function isolateEnd(text: string, start: number): number {
    let depth = 0;
    for (let i = start; i < text.length; i++) {
        const c = text[i];
        if (c === LRI || c === RLI || c === FSI) depth++;
        else if (c === PDI && --depth === 0) return i;
    }
    return -1;
}

/**
 * `text` split around each "(<English>)" half of a bracketed label, isolates kept
 * so bidi order doesn't change; null when it holds none. `text` may be that half
 * alone, as `bracketParts` hands it to a renderer.
 */
export function glossParts(text: string): GlossPart[] | null {
    const opening = `${LRI}(`;
    const joined = `${PDI}${BRACKET_JOIN}${opening}`;
    const parts: GlossPart[] = [];
    let done = 0;
    let from = text.startsWith(opening) ? -1 : 0;
    for (;;) {
        const at = from < 0 ? -1 : text.indexOf(joined, from);
        if (from >= 0 && at < 0) break;
        const start = from < 0 ? 0 : at + 1 + BRACKET_JOIN.length;
        const end = isolateEnd(text, start);
        if (end < 0) break;
        if (start > done) parts.push({ text: text.slice(done, start), gloss: false });
        parts.push({ text: text.slice(start, end + 1), gloss: true });
        done = end + 1;
        from = end;
    }
    if (parts.length === 0) return null;
    if (done < text.length) parts.push({ text: text.slice(done), gloss: false });
    return parts;
}

/** The `.one` / `.other` half of a plural message, by the English rule. */
export function pluralKey(base: PluralKey, n: number): MessageKey {
    return `${base}.${n === 1 ? 'one' : 'other'}` as MessageKey;
}

export function isMessageKey(key: string): key is MessageKey {
    return Object.prototype.hasOwnProperty.call(en.messages, key);
}

/** Single writer for `<html lang dir>`, so the layout direction always matches the language. */
export function applyLocale(code: string): void {
    const meta = getLocaleMeta(code);
    document.documentElement.lang = meta.code;
    document.documentElement.dir = meta.dir;
}
