// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { commandAtCaret, filterSkillCommands, type TypedCommand } from './skillCommand';

/** The `/` word being typed at the end of the text, anywhere in the message. No DOM, so the phone shares it. */
export function typingSkillCommand(value: string): TypedCommand | null {
    return commandAtCaret(value, value.length);
}

export function isTypingSkillCommand(value: string): boolean {
    return typingSkillCommand(value) !== null;
}

/** *value* with the `/` word being typed replaced by `/name `. */
export function pickSkillCommand(value: string, name: string): string {
    const word = typingSkillCommand(value);
    return `${word ? value.slice(0, word.start) : value}/${name} `;
}

/** The skills matching what is typed, best match first (the PC's menu ranking); none unless a command is being typed. */
export function matchSkillCommands<T extends { name: string; always_on?: boolean | null }>(skills: readonly T[], value: string): T[] {
    const word = typingSkillCommand(value);
    if (!word) return [];
    // An always-on skill (GAIA's voice) shapes every answer; there is nothing to run.
    return filterSkillCommands(skills.filter((s) => !s.always_on), word.typed);
}

/** A skill description's first sentence: they are written for models and run long. */
export function firstSentence(text: string): string {
    const flat = text.replace(/\s+/g, ' ').trim();
    const end = flat.indexOf('. ');
    return end >= 0 ? flat.slice(0, end + 1) : flat;
}
