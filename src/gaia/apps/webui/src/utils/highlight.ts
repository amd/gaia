// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A small highlighter for previews: comments, strings, numbers and keywords.
 * It reads tokens, not grammar, which is enough to scan a file by eye and
 * keeps a highlighting library out of the app.
 */

export type TokenKind = 'comment' | 'string' | 'number' | 'keyword' | 'tag';

export interface Token {
    text: string;
    kind?: TokenKind;
}

/** Past this a file is shown plain: every token is an element on the page. */
export const HIGHLIGHT_CHARS = 100_000;

const DOUBLE = String.raw`"(?:[^"\\\n]|\\.)*"?`;
const SINGLE = String.raw`'(?:[^'\\\n]|\\.)*'?`;
const BACKTICK = String.raw`\`(?:[^\`\\]|\\[^])*\`?`;
const TRIPLE = String.raw`"""[^]*?(?:"""|$)|'''[^]*?(?:'''|$)`;
const HASH = String.raw`(?<![^\s;])#[^\n]*`;
const SLASH = String.raw`\/\/[^\n]*`;
const BLOCK = String.raw`\/\*[^]*?(?:\*\/|$)`;
const DASHES = String.raw`--[^\n]*`;
const NUMBER = String.raw`(?<![\w$])(?:0x[\da-fA-F]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![\w$])`;

const WORDS = new Set((
    'abstract and as async await begin bool boolean break case catch char class const continue create def default defer del delete do double '
    + 'echo elif else elseif end enum except export extends extern false False final finally fi float fn for foreach from func function go goto '
    + 'group if impl implements import in include insert int interface into is join lambda let local long match mod module mut namespace new nil '
    + 'None nonlocal not null NULL number of on or order override package param pass private protected pub public raise readonly record return '
    + 'select self short signed static str string struct super switch table template then this throw throws trait true True try type typedef '
    + 'typeof undefined union unsafe unsigned update use using values var virtual void when where while with yield done esac'
).split(' '));

interface Family {
    comments: string[];
    strings: string[];
    /** SQL is written in either case. */
    anyCase?: boolean;
}

const C_LIKE: Family = { comments: [SLASH, BLOCK], strings: [DOUBLE, SINGLE] };
const FAMILIES: Array<readonly [string, Family]> = [
    ['js mjs cjs ts tsx jsx go', { comments: [SLASH, BLOCK], strings: [DOUBLE, SINGLE, BACKTICK] }],
    ['c h cc cpp hpp cs java kt swift scss php rs', C_LIKE],
    ['css', { comments: [BLOCK], strings: [DOUBLE, SINGLE] }],
    ['json jsonl ipynb', { comments: [], strings: [DOUBLE] }],
    ['py', { comments: [HASH], strings: [TRIPLE, DOUBLE, SINGLE] }],
    ['rb r sh bash ps1 yaml yml toml ini cfg env', { comments: [HASH], strings: [DOUBLE, SINGLE] }],
    ['sql lua', { comments: [DASHES], strings: [DOUBLE, SINGLE], anyCase: true }],
];
const BY_EXTENSION = new Map(FAMILIES.flatMap(([list, family]) => list.split(' ').map((ext) => [ext, family] as const)));
const MARKUP = new Set(['html', 'htm', 'xml', 'svg', 'vue']);

function markup(text: string): Token[] {
    return split(text, /(<!--[^]*?(?:-->|$))|(<\/?[A-Za-z][^<>]*>?)/g, (m) => (m[1] !== undefined ? 'comment' : 'tag'));
}

function split(text: string, re: RegExp, kindOf: (m: RegExpMatchArray) => TokenKind | undefined): Token[] {
    const out: Token[] = [];
    let at = 0;
    for (const m of text.matchAll(re)) {
        const kind = kindOf(m);
        if (!kind) continue;
        if (m.index! > at) out.push({ text: text.slice(at, m.index) });
        out.push({ text: m[0], kind });
        at = m.index! + m[0].length;
    }
    if (at < text.length) out.push({ text: text.slice(at) });
    return out;
}

/** Names a code fence uses where files use an extension. */
const LANGUAGES: Record<string, string> = {
    python: 'py', python3: 'py', javascript: 'js', typescript: 'ts', node: 'js', golang: 'go', rust: 'rs', ruby: 'rb', kotlin: 'kt',
    'c++': 'cpp', csharp: 'cs', 'c#': 'cs', shell: 'sh', zsh: 'sh', console: 'sh', powershell: 'ps1', pwsh: 'ps1', dockerfile: 'sh', docker: 'sh',
    json5: 'js', jsonc: 'js',
};

/** *text* cut into tokens whose texts join back into it exactly. */
export function highlight(text: string, path: string): Token[] {
    return highlightAs(text, /\.([^.\\/]+)$/.exec(path)?.[1] ?? '');
}

/** `highlight` for the language a code fence names. */
export function highlightAs(text: string, language: string): Token[] {
    const name = language.toLowerCase();
    const ext = LANGUAGES[name] ?? name;
    if (text.length > HIGHLIGHT_CHARS) return [{ text }];
    if (MARKUP.has(ext)) return markup(text);
    const family = BY_EXTENSION.get(ext);
    if (!family) return [{ text }];
    const re = new RegExp(`(${family.comments.join('|') || '(?!)'})|(${family.strings.join('|')})|(${NUMBER})|([A-Za-z_$][\\w$]*)`, 'g');
    return split(text, re, (m) => {
        if (m[1] !== undefined) return 'comment';
        if (m[2] !== undefined) return 'string';
        if (m[3] !== undefined) return 'number';
        return WORDS.has(family.anyCase ? m[4].toLowerCase() : m[4]) ? 'keyword' : undefined;
    });
}

const MOST_INDENT = 8_000_000;

/**
 * One-line JSON laid out over lines; anything else comes back as it is. The
 * values are never parsed and written again, which would round a long number.
 */
export function layOutJson(text: string): string {
    const source = text.trim();
    if (source.includes('\n')) return text;
    try {
        JSON.parse(source);
    } catch {
        return text; // not valid JSON: show what is really there
    }
    let depth = 0;
    let added = 0;
    // Indentation grows with the square of the nesting, so a small file can ask for gigabytes of it.
    const line = () => {
        added += 1 + depth * 2;
        return added > MOST_INDENT ? '' : `\n${'  '.repeat(depth)}`;
    };
    const laidOut = source.replace(/"(?:[^"\\]|\\.)*"|[{[]\s*[}\]]|[{}[\],:]|\s+/g, (part) => {
        if (part[0] === '"') return part;
        if (part.trim() === '') return '';
        if (part === '{' || part === '[') { depth += 1; return part + line(); }
        if (part === '}' || part === ']') { depth -= 1; return line() + part; }
        if (part === ',') return part + line();
        if (part === ':') return ': ';
        return part.replace(/\s+/g, '');
    });
    return added > MOST_INDENT ? text : laidOut;
}
