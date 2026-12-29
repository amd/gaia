// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { ALL_LOCALES } from '../allLocales';

/** What the English hint adds beyond CPU, memory, GPU, NPU and network, as each language says it. */
const EXTRA_READINGS: Record<string, string[]> = {
    en: ['power', 'temperature', 'speed'],
    'pt-BR': ['energia', 'temperatura', 'velocidade'],
    'es-419': ['energía', 'temperatura', 'velocidad'],
    de: ['leistung', 'temperatur', 'geschwindigkeit'],
    ar: ['الطاقة', 'الحرارة', 'سرعة'],
};

describe('the resource usage setting hint', () => {
    it.each(ALL_LOCALES.map((l) => l.meta.code))('names power, temperature and model speed in %s', (code) => {
        const hint = ALL_LOCALES.find((l) => l.meta.code === code)!.messages['resources.settingsHint'];
        for (const word of EXTRA_READINGS[code]) expect(hint.toLowerCase()).toContain(word);
    });
});
