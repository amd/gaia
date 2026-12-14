// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Checks the PC's voice settings and status answers; a missing or bad field is an error, never a default. */

import type { VoiceSettings, VoiceStatus } from '../types/api.gen';

type Rule = 'bool' | 'string' | 'nullableString' | 'percent' | 'duration' | 'turnTaking' | 'models' | 'skip';

// Keyed by the generated type, so a field renamed on the PC fails the typecheck here.
const SETTINGS_RULES: { [K in keyof Required<VoiceSettings>]: Rule } = {
    asr_model: 'string',
    captions: 'bool',
    chime: 'bool',
    language: 'nullableString',
    silence_ms: 'duration',
    status_updates: 'bool',
    turn_taking: 'turnTaking',
    volume: 'percent',
    wake_word: 'bool',
};

const STATUS_RULES: { [K in keyof Required<VoiceStatus>]: Rule } = {
    asr_model: 'skip',
    captions: 'bool',
    chime: 'bool',
    error: 'skip',
    error_code: 'skip',
    language: 'string',
    models: 'models',
    ready: 'bool',
    silence_ms: 'duration',
    speaks: 'bool',
    status_updates: 'bool',
    tts_model: 'skip',
    turn_taking: 'turnTaking',
    volume: 'percent',
    wake_word: 'bool',
};

const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

function ruleHolds(rule: Rule, value: unknown): boolean {
    switch (rule) {
        case 'bool': return typeof value === 'boolean';
        case 'string': return typeof value === 'string';
        case 'nullableString': return value === null || typeof value === 'string';
        case 'percent': return finite(value) && value >= 0 && value <= 100;
        case 'duration': return finite(value) && value >= 0;
        case 'turnTaking': return value === 'hands_free' || value === 'push_to_talk';
        case 'models': return Array.isArray(value);
        case 'skip': return true;
    }
}

/** The PC answered with a field missing or out of range: *fields* names each one. */
export class VoiceReplyInvalidError extends Error {
    readonly fields: string[];

    constructor(readonly source: 'settings' | 'status', fields: string[]) {
        super(`The PC's voice ${source} are missing or invalid: ${fields.join(', ')}`); // english: logged only, never shown
        this.name = 'VoiceReplyInvalidError';
        this.fields = fields;
    }
}

function badFields(raw: unknown, rules: Record<string, Rule>): string[] {
    if (typeof raw !== 'object' || raw === null) return Object.keys(rules);
    const record = raw as Record<string, unknown>;
    return Object.keys(rules).filter((key) => rules[key] !== 'skip' && (!(key in record) || !ruleHolds(rules[key], record[key])));
}

export function checkVoiceSettings<T>(raw: T): T {
    const bad = badFields(raw, SETTINGS_RULES);
    if (bad.length) throw new VoiceReplyInvalidError('settings', bad);
    return raw;
}

export function checkVoiceStatus<T>(raw: T): T {
    const bad = badFields(raw, STATUS_RULES);
    if (bad.length) throw new VoiceReplyInvalidError('status', bad);
    return raw;
}
