// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { LocaleMeta } from '../types';

/** Every interface language's name and direction, kept apart from its messages so the language lists don't load them. */
export const META = {
    en: { code: 'en', nativeName: 'English', englishName: 'English', dir: 'ltr', showEnglishInBrackets: false },
    ar: { code: 'ar', nativeName: 'العربية', englishName: 'Arabic', dir: 'rtl', showEnglishInBrackets: true },
    'pt-BR': {
        code: 'pt-BR',
        nativeName: 'Português do Brasil',
        englishName: 'Portuguese (Brazil)',
        dir: 'ltr',
        showEnglishInBrackets: false,
    },
    'es-419': {
        code: 'es-419',
        nativeName: 'Español Latino Americano',
        englishName: 'Latin American Spanish',
        dir: 'ltr',
        showEnglishInBrackets: false,
    },
    de: { code: 'de', nativeName: 'Deutsch', englishName: 'German', dir: 'ltr', showEnglishInBrackets: false },
} as const satisfies Record<string, LocaleMeta>;
