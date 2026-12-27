// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { enMessages } from '../locales/en';
import { LOCALES, getLocale, getLocaleMeta, localeOptionLabel, ref, setVariantPrefix, stripIsolates, translate, type MessageKey } from '../registry';
import { ALL_LOCALES } from '../allLocales';
import { PALETTES } from '../../utils/palette';
import { translator, useT } from '../useT';
import { readLocale, useChatStore } from '../../stores/chatStore';
import { readsAs } from '../../test/readsAs';
import { GeneralSettings } from '../../components/settings/GeneralSettings';
import { LanguagePicker } from '../../components/setup/LanguagePicker';

const EN_KEYS = Object.keys(enMessages).sort();
const ar =(key: MessageKey, params?: Parameters<typeof translate>[2]) => stripIsolates(translate('ar', key, params));
const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

afterEach(() => {
    act(() => useChatStore.getState().setLocale('en'));
    localStorage.removeItem('gaia-chat-locale');
});

describe('locale registry', () => {
    it.each(ALL_LOCALES.map((l) => [l.meta.code, l] as const))('%s has exactly the English keys, each translated', (_code, locale) => {
        expect(Object.keys(locale.messages).sort()).toEqual(EN_KEYS);
        for (const key of EN_KEYS as MessageKey[]) {
            expect(locale.messages[key].trim(), key).not.toBe('');
            // A dropped or misspelled {param} would render raw or throw at runtime.
            // A plural form for one exact number may leave {n} out ("دقيقتين", two minutes).
            const own = (text: string) => placeholders(text).filter((p) => p !== 'n' || !/\.(zero|one|two)$/.test(key));
            expect(own(locale.messages[key]), key).toEqual(own(enMessages[key]));
        }
    });

    it('registers each code once, with metadata Settings can list', () => {
        const codes = LOCALES.map((l) => l.meta.code);
        expect(new Set(codes).size).toBe(codes.length);
        expect(LOCALES.map((l) => stripIsolates(localeOptionLabel(l.meta)))).toEqual(['English', 'العربية (Arabic)', 'Português do Brasil', 'Español Latino Americano', 'Deutsch']);
        expect(getLocale('ar').meta.dir).toBe('rtl');
        expect(getLocale('pt-BR').meta.dir).toBe('ltr');
        expect(getLocale('es-419').meta.dir).toBe('ltr');
        expect(getLocale('de').meta.dir).toBe('ltr');
    });

    it('refuses an unregistered code instead of guessing', () => {
        expect(() => getLocale('xx')).toThrow(/Unknown UI locale "xx"/);
    });

    it('lists the same languages, with the same metadata, that it can load', () => {
        expect(ALL_LOCALES.map((l) => l.meta)).toEqual(LOCALES.map((l) => l.meta));
        for (const locale of ALL_LOCALES) expect(getLocaleMeta(locale.meta.code)).toBe(locale.meta);
    });
});

describe('right-to-left messages keep a Latin phrase in order', () => {
    const rtl = ALL_LOCALES.filter((l) => l.meta.dir === 'rtl');
    it.each(rtl.map((l) => [l.meta.code, l] as const))('%s writes sizes and versions so they read left to right', (_code, locale) => {
        for (const [key, text] of Object.entries(locale.messages)) {
            // "412 MB" in an RTL line reads "MB 412": a size comes as one {param}, which is isolated.
            expect(text, key).not.toMatch(/(\d|\})\s?(KB|MB|GB|TB)\b/);
            // "GAIA {version}" reads "0.25.4 GAIA" unless the pair is one left-to-right island.
            expect(text, key).not.toMatch(/(?<!⁦)(GAIA \{|\bv\{)/);
        }
    });
});

describe('translate', () => {
    it('renders English as-is', () => {
        expect(translate('en', 'sidebar.newChat')).toBe('New chat');
        expect(translate('en', 'composer.remove', { name: 'a.pdf' })).toBe('Remove a.pdf');
    });

    it('renders Brazilian Portuguese without English brackets', () => {
        expect(translate('pt-BR', 'sidebar.newChat')).toBe('Nova conversa');
        expect(translate('pt-BR', 'composer.remove', { name: 'a.pdf' })).toBe('Remover a.pdf');
        expect(translator('pt-BR').plural('docs.count', 3)).toBe('3 documentos');
    });

    it('renders Latin American Spanish without English brackets', () => {
        expect(translate('es-419', 'sidebar.newChat')).toBe('Nuevo chat');
        expect(translate('es-419', 'composer.remove', { name: 'a.pdf' })).toBe('Quitar a.pdf');
        expect(translator('es-419').plural('docs.count', 3)).toBe('3 documentos');
    });

    it('renders German without English brackets', () => {
        expect(translate('de', 'sidebar.newChat')).toBe('Neuer Chat');
        expect(translate('de', 'composer.remove', { name: 'a.pdf' })).toBe('a.pdf entfernen');
        expect(translator('de').plural('docs.count', 1)).toBe('1 Dokument');
        expect(translator('de').plural('docs.count', 3)).toBe('3 Dokumente');
    });

    it('counts zero by each language\'s own rule', () => {
        expect(translator('pt-BR').plural('docs.count', 0)).toBe('0 documento');
        expect(translator('pt-BR').plural('docs.count', 2)).toBe('2 documentos');
        expect(translator('de').plural('docs.count', 0)).toBe('0 Dokumente');
        expect(translator('en').plural('docs.count', 0)).toBe('0 documents');
    });

    it('renders Arabic with the English in brackets', () => {
        expect(ar('sidebar.newChat')).toBe('محادثة جديدة (New chat)');
        expect(ar('sidebar.documents')).toBe('المستندات (Documents)');
        expect(ar('composer.send')).toBe('إرسال (Send)');
    });

    it('isolates each half, so RTL text cannot reorder the English brackets and punctuation', () => {
        // RLI <arabic> PDI, then LRI (<english>) PDI.
        expect(translate('ar', 'sidebar.empty')).toBe('\u2067لا توجد محادثات بعد.\u2069 \u2066(No chats yet.)\u2069');
    });

    it('fills params in both halves', () => {
        expect(ar('composer.remove', { name: 'تقرير.pdf' })).toBe('إزالة تقرير.pdf (Remove تقرير.pdf)');
    });

    it('resolves a message param in each language, without nested brackets', () => {
        expect(ar('tool.failed', { label: ref('tool.query_documents.active') }))
            .toBe('تعذّر: الاستعلام في المستندات (Searching your documents failed)');
        expect(translate('en', 'tool.failed', { label: ref('tool.query_documents.active') }))
            .toBe('Searching your documents failed');
    });

    it('fails loudly when a param is missing', () => {
        expect(() => translate('en', 'composer.remove')).toThrow(/needs a \{name\} param/);
    });

    it('picks the plural form by count', () => {
        const t = translator('en');
        expect(t.plural('docs.count', 1)).toBe('1 document');
        expect(t.plural('docs.count', 3)).toBe('3 documents');
        expect(stripIsolates(translator('ar').plural('docs.count', 3))).toBe('المستندات: 3 (3 documents)');
    });

    describe('variant prefix', () => {
        afterEach(() => setVariantPrefix(null));

        it('swaps in the variant of a message that has one, in both languages, and leaves the rest', () => {
            const phone = 'mobileApp.yourPc.';
            expect(translate('en', 'resources.error')).toBe("Can't read this PC's usage. Trying again…");
            setVariantPrefix(phone);
            expect(translate('en', 'resources.error')).toBe("Can't read your PC's usage. Trying again…");
            expect(stripIsolates(translate('ar', 'resources.error'))).toContain('الكمبيوتر لديك');
            expect(translate('en', 'composer.remove', { name: 'a.txt' })).toBe(getLocale('en').messages['composer.remove'].replace('{name}', 'a.txt'));
            setVariantPrefix(null);
            expect(translate('en', 'resources.error')).toBe("Can't read this PC's usage. Trying again…");
        });
    });
});

function Label({ k }: { k: MessageKey }) {
    const t = useT();
    return <span>{t(k)}</span>;
}

describe('useT and the language setting', () => {
    it('re-renders in the chosen language', () => {
        render(<Label k="sidebar.newChat" />);
        expect(screen.getByText('New chat')).toBeInTheDocument();
        act(() => useChatStore.getState().setLocale('ar'));
        expect(screen.getByText(readsAs('محادثة جديدة (New chat)'))).toBeInTheDocument();
    });

    it('flips the document to right-to-left, and back', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        expect(document.documentElement.dir).toBe('rtl');
        expect(document.documentElement.lang).toBe('ar');
        act(() => useChatStore.getState().setLocale('en'));
        expect(document.documentElement.dir).toBe('ltr');
        expect(document.documentElement.lang).toBe('en');
    });

    it('remembers the choice across reloads', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        expect(localStorage.getItem('gaia-chat-locale')).toBe('ar');
        expect(readLocale()).toBe('ar');
    });

    it("starts a first run in the PC's own language when GAIA has it, else English", () => {
        const languages = vi.spyOn(navigator, 'languages', 'get');
        try {
            languages.mockReturnValue(['ar-SA', 'en-US']);
            expect(readLocale()).toBe('ar');
            languages.mockReturnValue(['fr-FR', 'it-IT']);
            expect(readLocale()).toBe('en');
            // A regional tag finds its locale, and a sibling region reads as the one GAIA has.
            languages.mockReturnValue(['pt-BR']);
            expect(readLocale()).toBe('pt-BR');
            languages.mockReturnValue(['pt-PT', 'en-US']);
            expect(readLocale()).toBe('pt-BR');
            languages.mockReturnValue(['es-419']);
            expect(readLocale()).toBe('es-419');
            languages.mockReturnValue(['es-MX', 'en-US']);
            expect(readLocale()).toBe('es-419');
            languages.mockReturnValue(['de-DE']);
            expect(readLocale()).toBe('de');
            languages.mockReturnValue(['de-AT', 'en-US']);
            expect(readLocale()).toBe('de');
            // A saved choice always wins over the PC's.
            localStorage.setItem('gaia-chat-locale', 'en');
            languages.mockReturnValue(['ar-SA']);
            expect(readLocale()).toBe('en');
        } finally {
            languages.mockRestore();
        }
    });

    it('reads a saved code that is no longer registered as English', () => {
        localStorage.setItem('gaia-chat-locale', 'xx');
        expect(readLocale()).toBe('en');
    });

    it('is a Settings > General option listing every registered locale', async () => {
        render(<GeneralSettings />);
        const select = screen.getByLabelText('Language') as HTMLSelectElement;
        expect([...select.options].map((o) => stripIsolates(o.textContent ?? ''))).toEqual(['English', 'العربية (Arabic)', 'Português do Brasil', 'Español Latino Americano', 'Deutsch']);
        await userEvent.selectOptions(select, 'ar');
        expect(useChatStore.getState().locale).toBe('ar');
        expect(screen.getByLabelText(readsAs('اللغة (Language)'))).toHaveValue('ar');
        expect(screen.getByRole('heading', { name: readsAs('عام (General)') })).toBeInTheDocument();
        expect(screen.getByText(readsAs('أردوازي (Slate)'))).toBeInTheDocument();
    });

    describe.each([
        { place: 'Settings', Picker: GeneralSettings },
        { place: 'Setup', Picker: LanguagePicker },
    ])('$place language picker', ({ Picker }) => {
        afterEach(() => { vi.restoreAllMocks(); });

        it.each(['loads', 'fails'])('can switch back to English before Arabic %s', async (outcome) => {
            useChatStore.getState().setLocale('en');
            // The test setup preloads all translations. Hold just this request.
            const registry = await import('../registry');
            let finish!: () => void;
            let fail!: (error: Error) => void;
            const loading = new Promise<void>((resolve, reject) => {
                finish = resolve;
                fail = reject;
            });
            vi.spyOn(registry, 'isLocaleLoaded').mockReturnValueOnce(false);
            vi.spyOn(registry, 'loadLocale').mockReturnValueOnce(loading);
            render(<Picker />);
            const select = screen.getByRole('combobox', { name: 'Language' });
            await userEvent.selectOptions(select, 'ar');
            // A native select won't fire another change if English is still selected.
            expect(select).toHaveValue('ar');
            expect(useChatStore.getState().locale).toBe('en');
            expect(document.documentElement.dir).toBe('ltr');
            expect(localStorage.getItem('gaia-chat-locale')).toBe('en');

            await userEvent.selectOptions(select, 'en');
            expect(select).toHaveValue('en');
            await act(async () => {
                if (outcome === 'loads') finish();
                else fail(new Error('missing language file'));
            });
            expect(select).toHaveValue('en');
            expect(useChatStore.getState()).toMatchObject({ locale: 'en', failedLocale: null });
            expect(document.documentElement.dir).toBe('ltr');
            expect(localStorage.getItem('gaia-chat-locale')).toBe('en');
        });
    });

    it('names every palette in English exactly as the palette list does', () => {
        for (const p of PALETTES) expect(translate('en', `palette.${p.id}` as MessageKey)).toBe(p.name);
    });
});
