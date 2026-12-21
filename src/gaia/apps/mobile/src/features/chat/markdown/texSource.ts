// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The phone draws no formulas, so it shows their TeX as written. Markdown would eat the delimiters
 * (`\(` is an escape) and read `_` and `*` inside as emphasis, so each formula is swapped for a
 * token before parsing and put back in the tree after.
 */

const TEXT_FIELDS = ['value', 'url', 'title', 'alt', 'label'] as const;

// A formula ends at a blank line, a quote marker or a code fence, so an unclosed `\[` can't swallow the answer.
const BODY = '(?:(?!\\n[ \\t]*(?:\\n|>|`{3}|~{3}))[\\s\\S])+?';
const FENCE = '(?:^|\\n)[ \\t>]*(?:(?:[-*+]|\\d+[.)])[ \\t]+)*(`{3,}|~{3,})[\\s\\S]*?(?:\\n[ \\t>]*\\1[`~]*[ \\t]*(?=\\n|$)|$)';
const CODE_SPAN = '(?<!`)(`+)(?!`)(?:(?!\\n[ \\t]*\\n)[\\s\\S])*?[^`]\\2(?!`)';
const FORMULA = `(?<!\\\\)(\\\\\\(${BODY}\\\\\\)|\\\\\\[${BODY}\\\\\\]|\\$\\$${BODY}\\$\\$)`;
const CODE_OR_FORMULA = new RegExp(`${FENCE}|${CODE_SPAN}|${FORMULA}`, 'g');
const TOKEN = /\uE000(\d+)\uE001/g;

export function holdFormulas(text: string): { text: string; formulas: string[] } {
    const formulas: string[] = [];
    if (!text.includes('\\') && !text.includes('$$')) return { text, formulas };
    const held = text.replace(CODE_OR_FORMULA, (match: string, _fence?: string, _tick?: string, formula?: string) =>
        formula === undefined ? match : `\uE000${formulas.push(formula) - 1}\uE001`,
    );
    return { text: held, formulas };
}

export function putBackFormulas(node: object, formulas: readonly string[]): void {
    if (formulas.length === 0) return;
    const fields = node as Record<string, unknown>;
    for (const field of TEXT_FIELDS) {
        const value = fields[field];
        if (typeof value === 'string') fields[field] = value.replace(TOKEN, (token: string, i: string) => formulas[Number(i)] ?? token);
    }
    (node as { children?: object[] }).children?.forEach((child) => putBackFormulas(child, formulas));
}
