// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Registers every interface language at import, for code that reads a language
 * synchronously before it can await one: the phone app and the tests. The
 * desktop window loads only the language it shows (`loadLocale`).
 */

import { ar } from './locales/ar';
import { de } from './locales/de';
import { en } from './locales/en';
import { es419 } from './locales/es-419';
import { ptBR } from './locales/pt-BR';
import { registerLocale } from './registry';
import type { Locale } from './types';

export const ALL_LOCALES: readonly Locale[] = [en, ar, ptBR, es419, de];

for (const locale of ALL_LOCALES) registerLocale(locale);
