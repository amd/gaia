// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { SkillInfo } from '../types';
import type { MessageKey } from '../i18n/registry';
import { commandWords } from './skillCommand';

export type BuiltinCommandIcon = 'gaia-browser';

export interface BuiltinCommandDef {
    name: string;
    aliases: readonly string[];
    icon: BuiltinCommandIcon;
    desktopOnly: boolean;
    descriptionKey: MessageKey;
}

/** Built-in GAIA slash commands pinned above community skills in the `/` menu. */
export const BUILTIN_COMMANDS: readonly BuiltinCommandDef[] = [
    {
        name: 'gaia-browser',
        aliases: ['browser'],
        icon: 'gaia-browser',
        desktopOnly: true,
        descriptionKey: 'composer.builtin.gaiaBrowser',
    },
];

export function builtinCommandDef(name: string): BuiltinCommandDef | undefined {
    const lower = name.toLowerCase();
    return BUILTIN_COMMANDS.find((c) => c.name === lower);
}

export function builtinCommandSkills(
    desktop: boolean,
    translate: (key: MessageKey) => string,
): SkillInfo[] {
    return BUILTIN_COMMANDS
        .filter((c) => !c.desktopOnly || desktop)
        .map((c) => ({
            name: c.name,
            description: translate(c.descriptionKey),
            always_on: false,
            version: null,
            tier: 'builtin',
            tools: [],
            path: '',
        }));
}

/** Built-in commands whose `/name` or `/alias` starts with `typed` (lowercased, including `/`). */
export function matchBuiltinCommands(
    typed: string,
    desktop: boolean,
    translate: (key: MessageKey) => string,
): SkillInfo[] {
    const q = typed.toLowerCase();
    return BUILTIN_COMMANDS
        .filter((c) => (!c.desktopOnly || desktop) && (
            `/${c.name}`.startsWith(q) || c.aliases.some((a) => `/${a}`.startsWith(q))
        ))
        .map((c) => ({
            name: c.name,
            description: translate(c.descriptionKey),
            always_on: false,
            version: null,
            tier: 'builtin',
            tools: [],
            path: '',
        }));
}

/** Pasted or typed shortcuts should send exactly the command the menu inserts.
 * Only call this on the desktop, and only on the user's own message. */
export function expandDesktopCommands(text: string): string {
    if (!text.includes('/')) return text;
    let out = '';
    let start = 0;
    for (const word of commandWords(text)) {
        const command = BUILTIN_COMMANDS.find((c) => c.aliases.includes(word.name));
        if (!command) continue;
        out += text.slice(start, word.start) + '/' + command.name;
        start = word.end;
    }
    return start ? out + text.slice(start) : text;
}

/** True when `text` contains `/gaia-browser` as a standalone command word outside code blocks. */
export function hasGaiaBrowserCommand(text: string): boolean {
    return commandWords(text).some((w) => w.name === 'gaia-browser');
}

/** Merge built-in commands with installed skills into one lookup map (installed skills cannot shadow built-ins). */
export function mergeWithBuiltinCommands(
    skills: ReadonlyMap<string, SkillInfo> | null,
    desktop: boolean,
    translate: (key: MessageKey) => string,
): Map<string, SkillInfo> {
    const merged = new Map<string, SkillInfo>();
    if (skills) {
        for (const [k, v] of skills.entries()) merged.set(k, v);
    }
    for (const cmd of builtinCommandSkills(desktop, translate)) {
        merged.set(cmd.name, cmd);
        for (const alias of builtinCommandDef(cmd.name)?.aliases ?? []) merged.set(alias, cmd);
    }
    return merged;
}
