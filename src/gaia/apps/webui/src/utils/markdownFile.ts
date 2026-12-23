// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What Markdown files have and answers don't: front matter, raw HTML, heading links and paths beside the file. */

interface Node {
    type: string;
    tagName?: string;
    properties?: Record<string, unknown>;
    children?: Node[];
    value?: string;
}

const FRONT_MATTER = /^\uFEFF?(---|\+\+\+)[ \t]*\r?\n/;
/** A line of YAML or TOML: a key, a list item, a comment, a table, a closing bracket or an indented value. */
const FIELD = /^(?:\s|#|-(?:\s|$)|["']?[\p{L}_][\p{L}\p{N}_ .-]*["']?\s*[:=](?:\s|$|["'[{])|[[\]{}])/u;
const KEY = /^["']?[\p{L}_][\p{L}\p{N}_ .-]*["']?\s*[:=]/u;
/** No key is longer; a hostile line costs time by its length. */
const KEY_ROOM = 200;

/** The fields at the top of *text* and the document after them. *open* also takes fields still being written. */
export function splitFrontMatter(text: string, open = false): { fields: string; body: string } {
    const whole = { fields: '', body: text };
    const start = FRONT_MATTER.exec(text);
    if (!start) return whole;
    const lines = text.slice(start[0].length).split('\n');
    const end = lines.findIndex((l) => l.trimEnd() === start[1]);
    if (end === -1 && !open) return whole;
    const fields = end === -1 ? lines : lines.slice(0, end);
    // Two rules with prose between them are not fields. The last line of an unfinished block may be half a key.
    const checked = end === -1 ? fields.slice(0, -1) : fields;
    if (!checked.every((l) => l.trim() === '' || FIELD.test(l.slice(0, KEY_ROOM)))) return whole;
    if (checked.length > 0 && !checked.some((l) => KEY.test(l.slice(0, KEY_ROOM)))) return whole;
    return { fields: fields.join('\n').trimEnd(), body: end === -1 ? '' : lines.slice(end + 1).join('\n') };
}

/**
 * The file a link or picture in *file* names, or null when it names none this
 * app may ask for: another scheme, a network share, a site's own root.
 */
export function resolveLocalPath(file: string, target: string): string | null {
    if (/^[\\/]{2}/.test(file)) return null;
    const windows = /^[A-Za-z]:[\\/]/.test(file);
    let path = target.replace(/[?#][^]*$/, '');
    try {
        path = decodeURIComponent(path);
    } catch {
        // a stray "%" in a name, not an escape
    }
    path = path.replace(/^file:\/\/(?=\/)/i, '').replace(/^\/(?=[A-Za-z]:[\\/])/, '');
    if (windows) path = path.replace(/\//g, '\\');
    if (!path || path.includes('\0') || /^[\\/]{2}/.test(path)) return null;
    const drive = windows && /^[A-Za-z]:\\/.test(path);
    if (windows ? path.slice(drive ? 2 : 0).includes(':') : /^[A-Za-z][\w+.-]*:/.test(path)) return null;
    if (windows && path.startsWith('\\')) return null;
    const separator = windows ? '\\' : '/';
    const base = windows ? file.replace(/\//g, '\\') : file;
    const full = drive || path.startsWith('/') ? path : base.slice(0, base.lastIndexOf(separator) + 1) + path;
    const [root, ...parts] = full.split(separator);
    const out: string[] = [];
    for (const part of parts) {
        if (part === '..') out.pop();
        else if (part !== '' && part !== '.') out.push(part);
    }
    return [root, ...out].join(separator);
}

/** Whether a picture may load without a click: only from the file's own drive, never a mapped network one. */
export function onSameDrive(file: string, path: string): boolean {
    const drive = (p: string) => /^[A-Za-z]:/.exec(p)?.[0].toLowerCase() ?? '';
    return drive(file) === drive(path);
}

/** A long file is drawn in pieces of about this many characters, each in well under a tenth of a second. */
const PIECE = 16_000;
/** A fence may open inside a list or a quote. */
const FENCE = /^(?:\s|[-*+]\s|\d{1,9}[.)]\s|>)*(`{3,}|~{3,}|\$\$)(.*)$/;
const DEFINITION = /^ {0,3}\[([^\]]+)\]:\s*\S/;
const label = (name: string) => name.trim().replace(/\s+/g, ' ').toLowerCase();
const isDelimiterRow = (line: string) => line.includes('|') && line.includes('-') && /^[\s|:-]+$/.test(line);

/** *lines*, with the addresses from elsewhere in the file that their links use; a definition draws nothing. */
function withDefinitions(lines: string[], defined: ReadonlyMap<string, string>): string {
    const text = lines.join('\n');
    if (defined.size === 0) return text;
    const here = new Set<string>();
    const used = new Set<string>();
    for (const line of lines) {
        const own = DEFINITION.exec(line);
        if (own) here.add(label(own[1]));
        else for (const [, name] of line.matchAll(/\[([^[\]]{1,999})\]/g)) used.add(label(name));
    }
    const missing = [...used].filter((name) => defined.has(name) && !here.has(name)).map((name) => defined.get(name));
    return missing.length ? `${text}\n\n${missing.join('\n')}\n` : text;
}

/**
 * *text* in pieces that draw as they would together: cut before a heading, or
 * later at a paragraph, never inside a code block, a formula or a folded part.
 */
export function splitLongMarkdown(text: string): string[] {
    if (text.length <= PIECE * 2) return [text];
    const lines = text.split('\n');
    const defined = new Map<string, string>();
    const pieces: string[][] = [[]];
    let size = 0;
    let fence = '';
    let folded = 0;
    let afterBlank = false;
    let table: string[] | null = null;
    let previous = '';
    for (const line of lines) {
        const [, mark, rest = ''] = FENCE.exec(line) ?? [];
        const free = !fence && folded <= 0;
        if ((free && afterBlank && ((size > PIECE && /^#{1,6}\s/.test(line)) || (size > PIECE * 2 && /^[^\s|>*+\-\d<]/.test(line))))
            || (!fence && size > PIECE * (table ? 2 : 4))) {
            // The rest of a table needs its header to be one.
            pieces.push(table ? [...table] : []);
            size = 0;
        }
        const bare = line.replace(/^[\s>]+/, '').trimEnd();
        if (mark && !fence) {
            // "```code```" and "$$x$$ is" open and close on their own line.
            if (!rest.includes(mark[0] === '~' ? '\n' : mark[0] === '`' ? '`' : '$$')) fence = mark;
        } else if (fence && (fence === '$$' ? line.includes('$$') : bare.startsWith(fence) && /^(`+|~+)$/.test(bare))) fence = '';
        else if (!fence) {
            folded += (line.match(/<details\b/gi)?.length ?? 0) - (line.match(/<\/details>/gi)?.length ?? 0);
            const name = DEFINITION.exec(line)?.[1];
            if (name && !defined.has(label(name))) defined.set(label(name), line);
            if (line.trim() === '') table = null;
            else if (isDelimiterRow(line) && previous.includes('|')) table = [previous, line];
        }
        previous = line;
        pieces[pieces.length - 1].push(line);
        size += line.length + 1;
        afterBlank = line.trim() === '';
    }
    return pieces.map((p) => withDefinitions(p, defined));
}

/** What the parser takes seconds over, or fails on: past any of these the text is shown as it is written. */
const MOST_MARKS = 1_000;
const MOST_CELLS = 20_000;
const DEEPEST_FORMULA = 60;

/** Whether *text* would hold the window while it is parsed. Real documents don't come near it. */
export function isTangled(text: string): boolean {
    let fence = '';
    let marks = 0;
    let columns = 0;
    let cells = 0;
    let formula = 0;
    for (const line of text.split('\n')) {
        const bare = line.trim();
        if (fence) {
            if (bare.startsWith(fence)) fence = '';
            continue;
        }
        const opens = /^(`{3,}|~{3,})[^`]*$/.exec(bare)?.[1];
        if (opens) {
            fence = opens;
            continue;
        }
        const row = columns > 0 && bare !== '';
        if (bare === '' || row || /^(?:[-*+#|]|\d{1,9}[.)])/.test(bare)) marks = 0;
        marks += line.match(/\*+|~+|\[|`+|(?<![\p{L}\p{N}])_+|_+(?![\p{L}\p{N}])/gu)?.length ?? 0;
        if (marks > MOST_MARKS) return true;
        if (isDelimiterRow(line)) columns = line.split('|').length;
        else if (bare === '') columns = 0;
        cells += columns;
        if (cells > MOST_CELLS) return true;
        if (/\\(?:[gex]?def|let|(?:re|provide)?(?:new)?command)\b/.test(line)) return true;
        if (bare === '') formula = 0;
        for (const c of line) {
            if (c === '{') formula += 1;
            else if (c === '}') formula = Math.max(0, formula - 1);
            if (formula > DEEPEST_FORMULA) return true;
        }
    }
    return false;
}

/** HTML a README lays text out with. Everything else keeps its words and loses its tag. */
const KEPT = new Set((
    'a b blockquote br code dd del details div dl dt em h1 h2 h3 h4 h5 h6 hr i img ins kbd li mark ol p pre q s samp span strong '
    + 'sub summary sup table tbody td tfoot th thead tr ul'
).split(' '));
const UNWRAPPED = new Set((
    'abbr article aside audio big body button center cite figcaption figure font footer form header html input label main nav '
    + 'picture section small source strike tt u var video wbr'
).split(' '));
/** Their content is not words. */
const DROPPED = new Set('canvas embed head iframe math noscript object script select style svg template textarea title'.split(' '));
const VOID = new Set(['br', 'hr', 'img', 'input', 'source', 'wbr', 'embed']);
/** Tags often left unclosed, and what the next one ends. */
const ENDS: Record<string, readonly string[]> = {
    p: ['p'], li: ['li', 'p'], dt: ['dt', 'dd', 'p'], dd: ['dt', 'dd', 'p'], td: ['td', 'th', 'p'], th: ['td', 'th', 'p'], tr: ['tr', 'td', 'th', 'p'],
    tbody: ['thead', 'tbody', 'tr', 'td', 'th', 'p'], tfoot: ['thead', 'tbody', 'tr', 'td', 'th', 'p'],
};
const DEEPEST = 40;

const ENTITIES: Record<string, string> = {
    amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0', copy: '©', reg: '®', trade: '™', mdash: '—', ndash: '–',
    hellip: '…', middot: '·', bull: '•', rarr: '→', larr: '←', times: '×', check: '✓',
};

function decode(text: string): string {
    return text.replace(/&(?:#(\d{1,7})|#[xX]([\da-fA-F]{1,6})|(\w{2,8}));/g, (all, dec?: string, hex?: string, name?: string) => {
        if (name) return ENTITIES[name] ?? all;
        const code = dec ? parseInt(dec, 10) : parseInt(hex!, 16);
        return code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : all;
    });
}

/** Where the tag opened at *from* ends, past any ">" inside quotes; -1 when it never does. */
function tagEnd(html: string, from: number): number {
    let quote = '';
    for (let i = from; i < html.length; i++) {
        const c = html[i];
        if (quote) {
            if (c === quote) quote = '';
        } else if (c === '>') return i;
        else if ((c === '"' || c === "'") && html[i - 1] === '=') quote = c;
    }
    return -1;
}

function attribute(tag: string, name: string): string | null {
    const m = new RegExp(`\\s${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s"'>]+))`, 'i').exec(tag);
    return m ? decode(m[1] ?? m[2] ?? m[3]) : null;
}

/** An element built from *tag*. Only these properties are ever read, so no style, class or handler gets through. */
function elementFor(name: string, tag: string): Node {
    const properties: Record<string, unknown> = {};
    if (name === 'a') properties.href = attribute(tag, 'href') ?? undefined;
    if (name === 'img') {
        properties.src = attribute(tag, 'src') ?? '';
        properties.alt = attribute(tag, 'alt') ?? '';
        const width = attribute(tag, 'width');
        if (width && /^\d{1,4}(px|%)?$/.test(width)) properties.width = width;
    }
    if (name === 'details' && /\sopen\b/i.test(tag)) properties.open = true;
    const anchor = attribute(tag, 'id') ?? (name === 'a' ? attribute(tag, 'name') : null);
    if (anchor) properties.dataAnchor = anchor;
    return { type: 'element', tagName: name, properties, children: [] };
}

/** Rebuilds *parent*'s children with its raw HTML as elements. A tag may open in one node and close in another. */
function weave(parent: Node): void {
    const root: Node = { type: 'root', children: [] };
    const open: Node[] = [root];
    const top = () => open[open.length - 1].children!;
    const text = (value: string) => { if (value) top().push({ type: 'text', value: decode(value) }); };
    const close = (name: string) => {
        let at = open.length - 1;
        while (at > 0 && open[at].tagName !== name) at -= 1;
        if (at > 0) open.length = at;
    };
    const feed = (html: string) => {
        const lower = html.toLowerCase();
        let at = 0;
        while (at < html.length) {
            const lt = html.indexOf('<', at);
            if (lt === -1) break;
            text(html.slice(at, lt));
            at = lt;
            if (html.startsWith('<!--', lt)) {
                const end = html.indexOf('-->', lt + 4);
                if (end === -1) return;
                at = end + 3;
                continue;
            }
            const end = tagEnd(html, lt);
            if (end === -1) break;
            const tag = html.slice(lt, end + 1);
            at = end + 1;
            const name = /^<\/?([a-z][a-z0-9-]*)(?=[\s/>])/i.exec(tag)?.[1].toLowerCase();
            if (!name || !(KEPT.has(name) || UNWRAPPED.has(name) || DROPPED.has(name))) {
                // "<name>" in prose is a placeholder; "<!doctype>" and "<?xml?>" are not words.
                if (name || !/^<[!?]/.test(tag)) text(tag);
                continue;
            }
            const closing = tag[1] === '/';
            if (DROPPED.has(name)) {
                if (closing || VOID.has(name) || tag.endsWith('/>')) continue;
                const until = lower.indexOf(`</${name}`, at);
                if (until === -1) return;
                at = until;
                continue;
            }
            if (!KEPT.has(name)) continue;
            if (closing) {
                close(name);
                continue;
            }
            while (open.length > 1 && ENDS[name]?.includes(open[open.length - 1].tagName!)) open.pop();
            const element = elementFor(name, tag);
            const centred = !['td', 'th', 'img'].includes(name) && /^center$/i.test(attribute(tag, 'align') ?? '');
            top().push(centred ? { type: 'element', tagName: 'div', properties: { className: ['md-centred'] }, children: [element] } : element);
            if (!VOID.has(name) && !tag.endsWith('/>') && open.length < DEEPEST) open.push(element);
        }
        text(html.slice(at));
    };
    for (const child of parent.children ?? []) {
        if (child.type === 'raw') feed(child.value ?? '');
        else {
            if (child.children) weave(child);
            top().push(child);
        }
    }
    parent.children = root.children;
}

/** A `<pre>` written as HTML holds one piece of code, whatever tags coloured it. */
function plainCode(node: Node): void {
    if (node.tagName === 'pre') {
        const [only, ...more] = node.children ?? [];
        if (only?.tagName !== 'code' || more.length || (only.children ?? []).some((c) => c.type !== 'text')) {
            node.children = [{ type: 'element', tagName: 'code', properties: {}, children: [{ type: 'text', value: textOf(node).replace(/^\n/, '') }] }];
        }
    } else node.children?.forEach(plainCode);
}

/**
 * Rehype plugin: a file's raw HTML as plain elements. The tags and attributes
 * are picked from fixed lists, so what a file says can never run, style the app
 * or load anything; links and pictures still pass `safeUrlTransform`.
 */
export function rehypeInertHtml() {
    return (tree: Node) => { if (hasRaw(tree)) { weave(tree); plainCode(tree); } };
}

function hasRaw(node: Node): boolean {
    return node.type === 'raw' || (node.children?.some(hasRaw) ?? false);
}

function textOf(node: Node): string {
    return node.type === 'text' ? node.value ?? '' : (node.children ?? []).map(textOf).join('');
}

/** The name GitHub gives a heading, which a table of contents links to. */
export function headingSlug(text: string): string {
    return text.trim().toLowerCase().replace(/[^\p{L}\p{M}\p{N}\p{Pc}\- ]/gu, '').replace(/ /g, '-');
}

/** Rehype plugin: headings and footnotes carry the name links use. Not an `id`, which could take one the app uses. */
export function rehypeHeadingAnchors() {
    return (tree: Node) => {
        const visit = (node: Node) => {
            if (node.type === 'element') {
                const name = node.properties?.dataAnchor ?? node.properties?.id
                    ?? (/^h[1-6]$/.test(node.tagName ?? '') ? headingSlug(textOf(node)) : undefined);
                if (name) node.properties = { ...node.properties, dataAnchor: name };
            }
            node.children?.forEach(visit);
        };
        visit(tree);
    };
}

/** Bring the heading *hash* names into view, and the keyboard with it. False when it isn't drawn. */
export function goToAnchor(from: Element, hash: string): boolean {
    let name = hash.replace(/^#/, '');
    try {
        name = decodeURIComponent(name);
    } catch {
        // a stray "%", not an escape
    }
    const all = [...((from.closest('.dp-page') ?? from.closest('.md-content'))?.querySelectorAll<HTMLElement>('[data-anchor]') ?? [])];
    // The second heading of a name is "name-1", counted over the whole file.
    const seen = new Map<string, number>();
    const names = all.map((e) => {
        const own = e.dataset.anchor!;
        const n = seen.get(own) ?? 0;
        seen.set(own, n + 1);
        return n ? `${own}-${n}` : own;
    });
    let at = names.indexOf(name);
    if (at === -1) at = names.findIndex((n) => n.toLowerCase() === name.toLowerCase());
    const target = all[at];
    if (!target) return false;
    for (let d = target.closest('details'); d; d = d.parentElement?.closest('details') ?? null) d.open = true;
    target.tabIndex = -1;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: 'start' });
    return true;
}
