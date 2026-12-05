// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ActivityRow } from './AgentActivity';

/** Kinds of look-only step a run of rows can share; each has `activity.group.<kind>.*` labels. */
export type StepKind = 'explore' | 'web' | 'documents';

const KIND_OF_TOOL: Record<string, StepKind> = {
    read_file: 'explore',
    get_file_info: 'explore',
    search_file: 'explore',
    search_files: 'explore',
    search_file_content: 'explore',
    search_directory: 'explore',
    browse_directory: 'explore',
    list_directory: 'explore',
    list_recent_files: 'explore',
    find_files: 'explore',
    glob_files: 'explore',
    search_web: 'web',
    web_search: 'web',
    fetch_page: 'web',
    fetch_webpage: 'web',
    query_documents: 'documents',
    query_specific_file: 'documents',
    search_indexed_chunks: 'documents',
    list_indexed_documents: 'documents',
};

/** Fewest calls a run needs before it becomes one row; two is barely shorter than the rows themselves. */
export const GROUP_MIN_CALLS = 3;

/** Commands that only look; the read-only part of ALLOWED_COMMANDS in shell_tools.py, and their kin. */
const READ_ONLY_COMMANDS = new Set([
    'ls', 'dir', 'pwd', 'cd', 'cat', 'head', 'tail', 'more', 'less', 'grep', 'egrep', 'fgrep', 'rg',
    'find', 'wc', 'sort', 'uniq', 'diff', 'cmp', 'comm', 'file', 'stat', 'du', 'df', 'tree', 'which',
    'whereis', 'basename', 'dirname', 'realpath', 'readlink', 'echo', 'printf', 'whoami', 'hostname',
    'uname', 'date', 'ps', 'cut', 'tr', 'nl', 'column', 'paste', 'tac', 'rev', 'fold', 'seq', 'expr',
    'strings', 'od', 'xxd', 'hexdump', 'md5', 'md5sum', 'shasum', 'sha256sum', 'jq', 'test', '[',
    'true', 'false', 'type', 'read', 'findstr', 'awk', 'gawk', 'sed',
]);

const READ_ONLY_GIT = new Set([
    'status', 'log', 'diff', 'show', 'rev-parse', 'ls-files', 'ls-tree', 'blame', 'shortlog',
    'describe', 'cat-file', 'rev-list', 'grep',
]);

/** Listing flags only; `git branch x` or `git tag x` would make one. */
const GIT_LISTING = new Set(['branch', 'tag', 'remote']);
const GIT_LIST_FLAGS = /^(-a|-r|-v|-vv|-l|--all|--list|--remotes|--verbose|--show-current)$/;

const FIND_WRITES = new Set(['-delete', '-fprint', '-fprint0', '-fprintf', '-fls']);
const FIND_RUNS = new Set(['-exec', '-execdir', '-ok', '-okdir']);

/** `find` only looks when it writes nothing and every command it runs (`-exec wc -l {} +`) only looks. */
function readOnlyFind(args: string[]): boolean {
    for (let i = 0; i < args.length; i++) {
        if (FIND_WRITES.has(args[i])) return false;
        if (!FIND_RUNS.has(args[i])) continue;
        const end = args.findIndex((a, j) => j > i && /^(?:\\?;|\+|Q)$/.test(a));
        const runs = args.slice(i + 1, end < 0 ? undefined : end);
        if (runs.length === 0 || !readOnlyWords(runs)) return false;
        if (end < 0) break;
        i = end;
    }
    return true;
}

/** xargs flags that take a value, so the command it runs starts after it. */
const XARGS_VALUE_FLAGS = new Set(['-I', '-n', '-P', '-L', '-d', '-s', '-E']);

/** Words that open or close a loop or branch; what follows them is the command. */
const SHELL_KEYWORD = /^(?:do|then|else|elif|if|while|until|!|\{|\()\s+/;

function readOnlySegment(segment: string): boolean {
    let text = segment.trim();
    while (SHELL_KEYWORD.test(text)) text = text.replace(SHELL_KEYWORD, '');
    if (/^(?:done|fi|else|\}|\))?$/.test(text)) return true;
    // `for f in a b c` only names what the loop walks over.
    if (/^for\s+\w+(?:\s+in\b|$)/.test(text)) return true;
    const words = text.split(/\s+/);
    while (words.length > 1 && /^\w+=/.test(words[0])) words.shift();
    return readOnlyWords(words);
}

function readOnlyWords(words: string[]): boolean {
    const name = words[0].slice(words[0].lastIndexOf('/') + 1);
    const args = words.slice(1);
    if (name === 'git') {
        // `git -C <dir> log` names the folder first.
        while (args[0] === '-C' || args[0] === '--no-pager') args.splice(0, args[0] === '-C' ? 2 : 1);
        const sub = args[0];
        if (!sub) return false;
        if (READ_ONLY_GIT.has(sub)) return true;
        return GIT_LISTING.has(sub) && args.slice(1).every((a) => GIT_LIST_FLAGS.test(a));
    }
    if (name === 'xargs') {
        let i = 0;
        while (i < args.length && args[i].startsWith('-')) i += XARGS_VALUE_FLAGS.has(args[i]) ? 2 : 1;
        return i < args.length && readOnlyWords(args.slice(i));
    }
    if (name === 'find') return readOnlyFind(args);
    if (name === 'sort') return !args.some((a) => a === '-o' || a.startsWith('--output'));
    if (name === 'sed') return !args.some((a) => a.startsWith('--in-place') || /^-[a-zA-Z]*i/.test(a));
    return READ_ONLY_COMMANDS.has(name);
}

/** Whether every part of a shell command only reads; anything unknown counts as a change. */
export function isReadOnlyCommand(command: string): boolean {
    let text = command;
    // awk can run a command of its own.
    if (/\bsystem\s*\(/.test(text)) return false;
    // A command run inside another (`$(...)`, backticks) must only read too.
    for (let inner = /\$\(([^()]*)\)|`([^`]*)`|<\(([^()]*)\)/.exec(text); inner; inner = /\$\(([^()]*)\)|`([^`]*)`|<\(([^()]*)\)/.exec(text)) {
        if (!isReadOnlyCommand(inner[1] ?? inner[2] ?? inner[3])) return false;
        text = text.slice(0, inner.index) + 'X' + text.slice(inner.index + inner[0].length);
    }
    if (/\$\(|`/.test(text)) return false;
    // Quoted text is an argument, whatever it holds.
    text = text.replace(/'[^']*'|"(?:[^"\\]|\\.)*"/g, 'Q');
    text = text.replace(/\s*(?:\d|&)?>\s*\/dev\/null|\s*\d>&\d/g, ' ');
    if (/[>'"]/.test(text)) return false;
    return text.split(/&&|\|\||[;|&\n]/).every(readOnlySegment);
}

/** The command a shell row runs: in full once it ran, else from its arguments (cut at 150 characters). */
function commandOf(row: ActivityRow): string | undefined {
    if (row.commandOutput?.command) return row.commandOutput.command;
    const m = /^command: ([\s\S]*?)(?:(?:, |\n)[A-Za-z_][\w.-]{0,29}: [\s\S]*)?$/.exec(row.detail ?? '');
    const command = m?.[1]?.trim();
    // A cut-off command may hide its last part.
    return command && !command.endsWith('...') ? command : undefined;
}

/** What a step only looked at, or undefined for one that must keep its own row. */
export function stepKind(row: ActivityRow, awaitingUser = false): StepKind | undefined {
    if (row.type !== 'tool' || row.success === false || row.needsModel) return undefined;
    if (row.declined || row.timedOut || row.refused || row.autoDeclined || row.skipped) return undefined;
    // A call held for the user's yes is theirs to see.
    if (row.active && awaitingUser) return undefined;
    const bare = (row.tool ?? '').slice((row.tool ?? '').lastIndexOf('/') + 1);
    if (Object.prototype.hasOwnProperty.call(KIND_OF_TOOL, bare)) return KIND_OF_TOOL[bare];
    if (bare === 'run_shell_command') {
        const command = commandOf(row);
        return command && isReadOnlyCommand(command) ? 'explore' : undefined;
    }
    return undefined;
}

/** The note GAIA adds after a call it ran without asking; it belongs to that call. */
export function isAutoApprovalNotice(row: ActivityRow): boolean {
    return row.type === 'status' && row.success === false
        && /^(?:Full access|Accept edits) is on, so GAIA didn't ask first\./.test(row.label);
}

/** One line of the step list: a row of its own, or a run of look-only steps shown as one. */
export type GroupedRow =
    | { kind: 'row'; row: ActivityRow }
    | { kind: 'group'; id: number; stepKind: StepKind; rows: ActivityRow[]; calls: number };

const calls = (rows: ActivityRow[]) => rows.reduce((n, r) => n + (r.type === 'tool' ? r.count ?? 1 : 0), 0);

/**
 * Fold each run of same-kind look-only steps into one group. Reasoning between
 * them stays in the run; anything that failed, waits on the user or changes
 * something ends it and keeps its own row.
 */
export function groupRuns(rows: ActivityRow[], awaitingUser = false): GroupedRow[] {
    const out: GroupedRow[] = [];
    let run: { kind: StepKind; rows: ActivityRow[] } | undefined;
    let held: ActivityRow[] = [];

    const flush = () => {
        if (run && calls(run.rows) >= GROUP_MIN_CALLS) {
            out.push({ kind: 'group', id: run.rows[0].id, stepKind: run.kind, rows: run.rows, calls: calls(run.rows) });
        } else if (run) {
            for (const row of run.rows) out.push({ kind: 'row', row });
        }
        for (const row of held) out.push({ kind: 'row', row });
        run = undefined;
        held = [];
    };

    for (const row of rows) {
        const kind = stepKind(row, awaitingUser);
        if (kind && run?.kind === kind) {
            run.rows.push(...held, row);
            held = [];
        } else if (kind) {
            flush();
            run = { kind, rows: [row] };
        } else if (run && held.length === 0 && isAutoApprovalNotice(row)) {
            run.rows.push(row);
        } else if (run && row.type === 'thinking') {
            held.push(row);
        } else {
            flush();
            out.push({ kind: 'row', row });
        }
    }
    flush();
    return out;
}
