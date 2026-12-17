// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Where a message names a skill as `/<name>`, read the way the agent reads it
 * (`gaia.skills.command`; the TUI mirrors it in `research.go`).
 *
 * A command is one whitespace-separated word: `/name` or a Claude Code
 * plugin's `/plugin:name`, in any case, then any sentence punctuation. It may
 * start the message or come later in it. `/tmp/x.txt`, `/etc/hosts`, a URL
 * and a word inside code are never one. The first word that names an installed skill is the one
 * that runs.
 */

const COMMAND_WORD = /(?<!\S)\/((?:[a-z0-9]+(?:-[a-z0-9]+)*:)?[a-z0-9]+(?:-[a-z0-9]+)*)[.,!?;:،؟]*(?!\S)/gi;

/** `/name` in the text: *start* is the slash, *end* is just past the name. */
export interface SkillWord {
    start: number;
    end: number;
    /** Lowercased, as the agent reads it. */
    name: string;
}

/** Code is quoted text, never a command: fenced blocks, then inline spans. */
const CODE = /^[ \t]*(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^[ \t]*\1[ \t]*$|(?![\s\S]))|`[^`\n]+`/gm;

/** *text* with its code blanked to spaces, so offsets still line up. */
function withoutCode(text: string): string {
    return text.replace(CODE, (code) => ' '.repeat(code.length));
}

/** Every word shaped like a skill command, installed or not, in order. */
export function commandWords(text: string): SkillWord[] {
    return Array.from(withoutCode(text).matchAll(COMMAND_WORD), (m) => ({
        start: m.index,
        end: m.index + 1 + m[1].length,
        name: m[1].toLowerCase(),
    }));
}

/** The skill command that runs when *text* is sent: the first word naming an installed skill. */
export function findSkillCommand(text: string, installed: ReadonlySet<string> | ReadonlyMap<string, unknown>): SkillWord | null {
    return commandWords(text).find((word) => installed.has(word.name)) ?? null;
}

/** Whether *text* holds any word shaped like a skill command, so the installed list is worth reading. */
export function namesASkill(text: string): boolean {
    return commandWords(text).length > 0;
}

/** A `/` word being typed: `/`, `/na`, or `/plugin:na`. */
const TYPING_COMMAND = /^\/[a-z0-9-]*(?::[a-z0-9-]*)?$/i;

/** The `/` word the caret is in or just after: what the menu filters by, and what a pick replaces. */
export interface TypedCommand {
    start: number;
    end: number;
    /** From the slash to the caret. */
    typed: string;
}

/** The `/` word at *caret* that the skill menu offers names for, or null. */
export function commandAtCaret(text: string, caret: number): TypedCommand | null {
    let start = caret;
    while (start > 0 && !/\s/.test(text[start - 1])) start--;
    let end = caret;
    while (end < text.length && !/\s/.test(text[end])) end++;
    if (start === caret || !TYPING_COMMAND.test(text.slice(start, end))) return null;
    return { start, end, typed: text.slice(start, caret) };
}

/**
 * How well a skill name matches what was typed after `/` (lower ranks higher,
 * null = no match):
 *   0: exact full name (`/pdf` -> `pdf`, `/pstack:bro` -> `pstack:bro`)
 *   1: exact skill name after a plugin prefix (`/bro` -> `pstack:bro`)
 *   2: prefix of full name, or plugin prefix + exact skill (`/pd` -> `pdf`, `/ps:bro` -> `pstack:bro`)
 *   3: prefix of skill name after a plugin prefix (`/br` -> `pstack:bro`, `/ps:br` -> `pstack:bro`)
 *   4: prefix of a hyphen-separated word (`/report` -> `research-report`, `/words` -> `pstack:in-your-own-words`)
 *   5: substring of 3+ letters anywhere in the name (`/teto` -> `pstack:poteto-mode`, `/stack` -> `pstack:bro`)
 */
// Shorter words match inside too many names, and Enter would swap them for a skill.
const MIN_SUBSTRING = 3;

export function matchSkillCommandRank(skillName: string, typed: string): number | null {
    const query = (typed.startsWith('/') ? typed.slice(1) : typed).toLowerCase();
    if (!query) return 0;
    const lower = skillName.toLowerCase();
    const colon = lower.indexOf(':');
    const bare = colon >= 0 ? lower.slice(colon + 1) : lower;

    if (lower === query) return 0;

    const queryColon = query.indexOf(':');
    if (queryColon >= 0) {
        if (colon < 0) return null;
        const plugin = lower.slice(0, colon);
        const qPlugin = query.slice(0, queryColon);
        const qSkill = query.slice(queryColon + 1);
        if (!plugin.startsWith(qPlugin)) return null;
        if (!qSkill) return plugin === qPlugin ? 2 : 3;
        if (bare === qSkill) return 2;
        if (bare.startsWith(qSkill)) return plugin === qPlugin ? 2 : 3;
        if (bare.includes(`-${qSkill}`)) return 4;
        if (qSkill.length >= MIN_SUBSTRING && bare.includes(qSkill)) return 5;
        return null;
    }

    if (colon >= 0 && bare === query) return 1;
    if (lower.startsWith(query)) return 2;
    if (colon >= 0 && bare.startsWith(query)) return 3;
    if (lower.includes(`-${query}`)) return 4;
    if (query.length >= MIN_SUBSTRING && lower.includes(query)) return 5;
    return null;
}

/**
 * Filter and rank skills for a `/` word at the caret, keeping each rank in its
 * original order so exact and prefix matches appear before partial matches.
 */
export function filterSkillCommands<T extends { readonly name: string }>(
    skills: Iterable<T>,
    typed: string,
): T[] {
    const ranked: { readonly item: T; readonly rank: number }[] = [];
    for (const item of skills) {
        const rank = matchSkillCommandRank(item.name, typed);
        if (rank !== null) ranked.push({ item, rank });
    }
    ranked.sort((a, b) => a.rank - b.rank);
    return ranked.map((entry) => entry.item);
}
