// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Permission-prompt wording and consent rules, with no store, so the phone app can import them. */

import type { GaiaNotification } from '../types/agent';
import { isMessageKey, ref, type MessageKey, type MessageRef, type Say } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/translator';
import { askedFiles, askedFilesText, askedPaths } from './permissionFiles.core';

/** These decisions apply to one displayed snapshot or code scope, never a tool name. */
/** The prompt raised when a tool reaches outside the chat's files (security.py). */
export const PATH_ACCESS_TOOL = 'allow_path_access';

/** The prompt asking whether to read a folder's CLAUDE.md, AGENTS.md and skills. Answered per folder, never "always". */
export const PROJECT_TRUST_TOOL = 'trust_project_folder';

function pathAccessArgs(args: unknown): { target: string | null; kind: unknown; removed: boolean } {
  const { path, kind, removed } = (args ?? {}) as { path?: unknown; kind?: unknown; removed?: unknown };
  return { target: typeof path === 'string' && path.trim() ? path : null, kind, removed: removed === true };
}

/**
 * The question a path-access prompt asks. `kind` is the agent's: it omits it only
 * when nothing exists at the path yet, so a prompt that names no path at all
 * says nothing about whether it exists. `followUp` means it backs a call just allowed.
 */
export function pathAccessQuestion(
  args: unknown,
  followUp = false,
  t: Translate = tEn,
  mark: (path: string) => string = (p) => p,
): string {
  const { target, kind, removed } = pathAccessArgs(args);
  const several = askedPaths(args as Record<string, unknown> | undefined);
  if (several.length) return t('prompt.path.askFiles', { n: several.length });
  // The user took this file off the chat; say so, so an Allow is a choice to bring it back.
  if (target && removed && !followUp) {
    return t('prompt.path.askRemoved', { path: mark(target.split(/[\\/]/).pop() || target) });
  }
  const what = !target
    ? ref('prompt.path.what.unknown')
    : ref(kind === 'folder' ? 'prompt.path.what.folder' : kind === 'file' ? 'prompt.path.what.file' : 'prompt.path.what.new', {
      path: mark(target),
    });
  return t(followUp ? 'prompt.path.askAlso' : 'prompt.path.ask', { what });
}

/** The path-access prompt's heading, in the user's terms rather than the tool's name. */
export function pathAccessTitle(args: unknown, followUp = false, t: Translate = tEn): string {
  const { kind } = pathAccessArgs(args);
  if (kind === 'files') return t('prompt.path.title.files');
  const noun = kind === 'folder' ? 'folder' : kind === 'file' ? 'file' : 'location';
  return t(`prompt.path.${followUp ? 'titleAlso' : 'title'}.${noun}`);
}

/**
 * A permission prompt's heading and question, worded from the call in the UI
 * language rather than from its stored English title and message.
 */
/** Calls asked about in the user's words, not as "Allow running python?". */
const PLAIN_TITLES: Record<string, MessageKey> = {
  run_python: 'prompt.title.python',
  execute_python_file: 'prompt.title.pythonFile',
  run_shell_command: 'prompt.title.command',
};

export function permissionPromptText(
  n: GaiaNotification,
  t: Translate = tEn,
  mark: (text: string) => string = (s) => s,
): { heading: string; question: string } {
  const args = n.toolArgs ?? {};
  if (n.tool === PATH_ACCESS_TOOL) {
    return {
      heading: pathAccessTitle(args, n.pathFollowUp, t),
      question: pathAccessQuestion(args, n.pathFollowUp, t, mark),
    };
  }
  const files = askedFiles(n);
  if (files) return { heading: askedFilesText(files, t, mark).heading, question: '' };
  if (n.tool === PROJECT_TRUST_TOOL) {
    return { heading: t('prompt.trust.title'), question: t('prompt.trust.ask') };
  }
  const mcp = mcpCall(n);
  if (mcp) {
    const server = mark(mcp.server);
    const tool = mcp.tool ? mcpToolWords(mcp.tool) : server;
    return {
      heading: t('prompt.mcp.title', { server }),
      question: t('prompt.mcp.ask', { server, tool }),
    };
  }
  const plain = PLAIN_TITLES[n.tool ?? ''];
  const actionKey = toolActionKey(n);
  if (actionKey) {
    if (actionKey.isAction) {
      const tool = ref(actionKey.key);
      return {
        heading: plain ? t(plain) : t('prompt.title.tool', { tool }),
        question: t('prompt.needsOk', { tool }),
      };
    }
    const lowerActive = (say: Say) => {
      const label = say(actionKey.key);
      return label.charAt(0).toLowerCase() + label.slice(1);
    };
    return {
      heading: plain ? t(plain) : t.compose((say) => say('prompt.title.tool', { tool: lowerActive(say) })),
      question: t.compose((say) => say('prompt.needsOk', { tool: lowerActive(say) })),
    };
  }
  const tool = mark(n.toolLabel ?? n.tool ?? '');
  return {
    heading: plain ? t(plain) : t(n.toolLabel ? 'prompt.title.tool' : 'prompt.title.toolId', { tool }),
    question: t('prompt.needsOk', { tool }),
  };
}

function toolActionKey(n: GaiaNotification): { key: MessageKey; isAction: boolean } | null {
  if (!n.toolLabel || !n.tool) return null;
  const actionKey = `tool.${n.tool}.action`;
  if (isMessageKey(actionKey)) return { key: actionKey, isAction: true };
  const activeKey = `tool.${n.tool}.active`;
  if (isMessageKey(activeKey)) return { key: activeKey, isAction: false };
  return null;
}

/** The call in the language `say` writes ("writing file"), preferring infinitive `.action` over `.active`. */
function toolAction(n: GaiaNotification, say: Say): string | null {
  const found = toolActionKey(n);
  if (!found) return null;
  const label = say(found.key);
  return found.isAction ? label : label.charAt(0).toLowerCase() + label.slice(1);
}

/** The scope of a folder grant shared by writes, edits and renames. */
const FILE_CHANGE_SCOPE = 'changes to files in ';
/** A connector's tool grant (`MCP_SCOPE_PREFIX` in tool_grants.py): this chat only. */
const MCP_SCOPE = 'mcp:';
/** A chat's grants that also open a folder outside its own (`is_chat_only_scope` in native_tools.py). */
const NEW_FILES_SCOPE = 'new files in ';
const READING_SCOPE = 'reading files in ';
/** The places outside the chat's folders that a command's card lists. */
const PLACES_SCOPE = 'these places';
/** A grant for a skill's tool, gaiacpp's `run_skill_tool:<skill>/<tool>`; it ends with the chat. */
const SKILL_TOOL_SCOPE = 'run_skill_tool:';
/** A site grant in GAIA Browser: gaiacpp's key for it, or its words in `grantLabel` (cpp/src/approval_text.cpp). */
const BROWSER_SCOPE = /^(?:browser_site:site:|Use GAIA Browser on )(.+)$/;
const BASH_EXACT_SCOPE = 'bash_execute:exact:';
const BASH_CMD_SCOPE = 'bash_execute:cmd:';
/** Programs that run any code they are given, allowed for this chat only. */
const CHAT_COMMAND_SCOPE = /^(?:bash_execute|wait_for_condition):chat:/;
const CODE_LANGUAGES: Record<string, string> = {
  python: 'Python', node: 'JavaScript', perl: 'Perl', ruby: 'Ruby', php: 'PHP', rscript: 'R',
};

/** A shell grant that ends with the chat. */
export function chatOnlyCommand(scope: string | undefined): boolean {
  return !!scope && CHAT_COMMAND_SCOPE.test(scope);
}

/**
 * Localized message ref for a gaiacpp shell grant (`bash_execute:exact:` / `bash_execute:cmd:`),
 * so both the UI language and any bracketed English gloss translate without raw backticks.
 */
export function alwaysCommandScopeRef(
  alwaysScope: string | undefined,
  formatCommand: (cmd: string) => string = (s) => s,
): MessageRef | null {
  if (alwaysScope?.startsWith(BASH_EXACT_SCOPE)) {
    const command = alwaysScope.slice(BASH_EXACT_SCOPE.length);
    if (command) return ref('prompt.always.command', { command: formatCommand(command) });
  }
  if (alwaysScope?.startsWith(BASH_CMD_SCOPE)) {
    const command = alwaysScope.slice(BASH_CMD_SCOPE.length);
    if (command) return ref('prompt.always.commands', { command: formatCommand(command) });
  }
  if (alwaysScope && chatOnlyCommand(alwaysScope)) {
    const command = alwaysScope.replace(CHAT_COMMAND_SCOPE, '');
    const language = CODE_LANGUAGES[command];
    if (language) return ref('prompt.always.code', { language });
    if (command) return ref('prompt.always.commands', { command: formatCommand(command) });
  }
  return null;
}

/**
 * Localized message ref for a translated "always allow" scope (`changes to files in ...`,
 * `<tool> on ...`, `bash_execute:exact:...`, `bash_execute:cmd:...`), so both the UI
 * language and any bracketed English gloss translate without leaking UI words into English.
 */
export function alwaysScopeRef(
  n: GaiaNotification,
  formatName: (value: string) => string = (s) => s,
): MessageRef | null {
  const bashRef = alwaysCommandScopeRef(n.alwaysScope, formatName);
  if (bashRef) return bashRef;
  if (n.alwaysScope?.startsWith(FILE_CHANGE_SCOPE)) {
    return ref('prompt.always.changes', { folder: formatName(n.alwaysScope.slice(FILE_CHANGE_SCOPE.length)) });
  }
  for (const [start, key] of [[NEW_FILES_SCOPE, 'prompt.always.newFiles'], [READING_SCOPE, 'prompt.always.reading']] as const) {
    if (n.alwaysScope?.startsWith(start)) return ref(key, { folder: formatName(n.alwaysScope.slice(start.length)) });
  }
  if (n.alwaysScope === `${SKILL_TOOL_SCOPE}send-email/create_draft`) return ref('prompt.always.drafts');
  if (n.alwaysScope === `${SKILL_TOOL_SCOPE}slide-decks/update_deck_prefs`) return ref('prompt.always.deckStyle');
  const site = n.alwaysScope && BROWSER_SCOPE.exec(n.alwaysScope)?.[1];
  if (site) return ref('prompt.always.browser', { site: formatName(site) });
  const found = toolActionKey(n);
  const prefix = `${n.tool} `;
  if (!found?.isAction || !n.alwaysScope?.startsWith(prefix)) return null;
  const rest = n.alwaysScope.slice(prefix.length);
  if (rest.startsWith('on files in ')) {
    return ref('prompt.always.folder', {
      action: ref(found.key),
      folder: formatName(rest.slice('on files in '.length)),
    });
  }
  return ref('prompt.always.file', {
    action: ref(found.key),
    name: formatName(rest.startsWith('on ') ? rest.slice(3) : rest),
  });
}

/**
 * What an "always allow" answer covers, in the UI language. The backend words
 * its scope in English (`write_file on notes.txt`, `changes to files in /x`,
 * `bash_execute:exact:...`, `bash_execute:cmd:...`); null when the scope isn't
 * one of those, and the caller keeps the backend's text.
 */
export function alwaysScopeText(n: GaiaNotification, t: Translate): string | null {
  return alwaysScopeWith(n, (key, params) => t.bare(key, params));
}

/** `alwaysScopeText` in the language `say` writes, for a line built inside `t.compose`. */
export function alwaysScopeWith(n: GaiaNotification, say: Say, wrapName: (name: string) => string = (name) => name): string | null {
  const scopeRef = alwaysScopeRef(n, wrapName);
  if (scopeRef) return say(scopeRef.ref, scopeRef.params);
  const action = toolAction(n, say);
  const prefix = `${n.tool} `;
  if (!action || !n.alwaysScope?.startsWith(prefix)) return null;
  const rest = n.alwaysScope.slice(prefix.length);
  if (rest.startsWith('on files in ')) return say('prompt.always.folder', { action, folder: wrapName(rest.slice('on files in '.length)) });
  return say('prompt.always.file', { action, name: wrapName(rest.startsWith('on ') ? rest.slice(3) : rest) });
}

/**
 * The path in the backend's "outside this chat's folders" risk note, else null.
 * The backend sends only that English sentence (`call_risk` has no structured flag), so the
 * phone matches it and words the note from the catalog.
 */
export function outsideFolderPath(note: string): string | null {
  const m = /^([^]+) is outside this chat's folders\. Allowing this also lets GAIA use that file for the rest of the chat\.$/.exec(note);
  return m ? m[1] : null;
}

/** `C:\A\b.txt` and `c:/a/b.txt/` compare equal. Picks card wording only; too loose for an access check. */
function normalizePath(p: string): string {
  return p.trim().replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

/** The path a gated tool call acts on, if its arguments name one. */
function toolTargetPath(args: Record<string, unknown> | undefined): string | null {
  const value = ['file_path', 'path', 'directory', 'dir_path', 'destination']
    .map((k) => args?.[k])
    .find((v) => typeof v === 'string' && v.trim());
  return typeof value === 'string' ? value : null;
}

/**
 * Whether a path-access request backs the call this chat just allowed — the same
 * path, or a folder holding it. Only then may the prompt read as a follow-up.
 */
export function isPathAccessFollowUp(
  notifications: GaiaNotification[],
  sessionId: string,
  args: unknown,
): boolean {
  const previous = notifications.find((n) => n.type === 'permission_request' && n.sessionId === sessionId);
  if (!previous || previous.response !== 'allow' || previous.tool === PATH_ACCESS_TOOL) return false;
  const acted = toolTargetPath(previous.toolArgs);
  const { path } = (args ?? {}) as { path?: unknown };
  if (!acted || typeof path !== 'string' || !path.trim()) return false;
  const a = normalizePath(acted);
  const p = normalizePath(path);
  if (a === p || a.startsWith(`${p}/`)) return true;
  // A relative argument resolves against a directory the prompt doesn't show.
  const relative = !/^([a-z]:)?\//.test(a) && !a.startsWith('~');
  return relative && p.endsWith(`/${a.replace(/^\.\//, '')}`);
}

export function requiresFreshConsent(tool: string | undefined): boolean {
  return tool === 'share_engineering_context'
    || tool === 'append_engineering_context'
    || tool === 'approve_engineering_code'
    || tool === 'start_gaia_fix'
    || tool === 'open_engineering_app'
    || tool === 'revoke_engineering_context'
    || tool === PATH_ACCESS_TOOL
    || tool === PROJECT_TRUST_TOOL;
}

export type ChatOnlyKind = 'new' | 'reading' | 'places';

/**
 * How the lasting answer of each kind is worded, for the desktop and phone cards alike:
 * a kind missing here doesn't compile. `suggest` is false where a card must never
 * highlight the lasting answer by itself.
 */
export const CHAT_ONLY_ANSWERS: Record<ChatOnlyKind, { label: MessageKey; suggest: boolean }> = {
  new: { label: 'prompt.files.allowFolder', suggest: true },
  reading: { label: 'prompt.files.allowReading', suggest: true },
  places: { label: 'prompt.allowPlaces', suggest: false },
};

/** The folder a chat-only grant covers ('' for the places a card lists), and what it is for; null for any other scope. */
export function chatOnlyScope(scope: string | undefined): { kind: ChatOnlyKind; folder: string } | null {
  if (scope === PLACES_SCOPE) return { kind: 'places', folder: '' };
  if (scope?.startsWith(NEW_FILES_SCOPE)) return { kind: 'new', folder: scope.slice(NEW_FILES_SCOPE.length) };
  if (scope?.startsWith(READING_SCOPE)) return { kind: 'reading', folder: scope.slice(READING_SCOPE.length) };
  return null;
}

/**
 * Grants for outside folders, skill tools and connectors end with the chat
 * (`is_chat_only_scope` in native_tools.py). A connector may send a label
 * instead of the scope key, so also check the connector identity.
 */
export function isChatOnlyGrant(
  n: Pick<GaiaNotification, 'tool' | 'alwaysScope' | 'mcpServer' | 'mcpServerLabel' | 'mcpTool'>,
): boolean {
  return chatOnlyScope(n.alwaysScope) !== null
    || n.alwaysScope?.startsWith(SKILL_TOOL_SCOPE) === true
    || n.alwaysScope?.startsWith(MCP_SCOPE) === true
    || mcpCall(n) !== null;
}

/** The lasting answer a card may offer: none where every call asks afresh, but reading a folder's files is one. */
export function offeredScope(n: Pick<GaiaNotification, 'tool' | 'alwaysScope' | 'toolArgs'>): string | undefined {
  // An older relay may forward the scope without the list. Never offer to
  // open places for the chat if the card cannot show all of them.
  if (n.alwaysScope === PLACES_SCOPE) {
    const places = n.toolArgs?._places;
    if (n.toolArgs?.kind === 'files' || !Array.isArray(places) || !places.length
      || !places.every((path) => typeof path === 'string' && path.trim())) return undefined;
  }
  if (!requiresFreshConsent(n.tool)) return n.alwaysScope;
  return n.tool === PATH_ACCESS_TOOL && chatOnlyScope(n.alwaysScope)?.kind === 'reading' ? n.alwaysScope : undefined;
}

/**
 * How many earlier prompts in this chat asked the same thing and were allowed:
 * same tool, same "always" scope, same risk. Only counts when "always" is on
 * offer, so the prompt can point at it instead of asking a tenth time.
 */
export function repeatedAllowCount(notifications: GaiaNotification[], prompt: GaiaNotification): number {
  if (!prompt.alwaysScope || !prompt.sessionId || requiresFreshConsent(prompt.tool)) return 0;
  if (prompt.risk === 'destructive') return 0;
  return notifications.filter((n) =>
    n.id !== prompt.id
    && n.type === 'permission_request'
    && n.sessionId === prompt.sessionId
    && n.response === 'allow'
    && n.tool === prompt.tool
    && n.alwaysScope === prompt.alwaysScope
    && n.risk === prompt.risk
  ).length;
}

/** One-line description of a tool call, e.g. `run_shell_command · git status`, and the argument it came from. */
export function summarize(n: GaiaNotification): { key: string; text: string } {
  if (mcpCall(n)) return { key: '_mcp_args', text: mcpCallLine(n) };
  const args = n.toolArgs ?? {};
  // Native downloads bind approval to both the source and the new local file.
  if (n.tool === 'download_file' && typeof args.url === 'string' && typeof args.path === 'string') {
    return { key: 'path', text: args.url + ' → ' + args.path };
  }
  // _site: the site a browser-pane read would show the model (SITE_ARG in tool_grants.py).
  const key = ['command', 'file_path', 'path', 'url', '_site', 'query', 'name']
    .find((k) => typeof args[k] === 'string' && (args[k] as string).trim());
  return key ? { key, text: args[key] as string } : { key: '', text: '' };
}

/** Tools whose relayed summary is a command and its risk note (`COMMAND_SUMMARY_TOOLS` in sse_translation.py). */
export const COMMAND_SUMMARY_TOOLS = new Set(['run_shell_command', 'wait_for_condition']);

/**
 * A connector's tool call: the server it reaches and the tool's own name, as
 * the backend sent them. Null for anything that is not an MCP tool.
 */
export function mcpCall(
  n: Pick<GaiaNotification, 'tool' | 'mcpServer' | 'mcpServerLabel' | 'mcpTool'>,
): { server: string; tool: string } | null {
  if (!n.tool?.startsWith('mcp_')) return null;
  const rest = n.tool.slice('mcp_'.length);
  const tool = (n.mcpTool ?? '').trim();
  const raw = (n.mcpServer ?? '').trim();
  const server = (n.mcpServerLabel ?? '').trim() || raw
    || (tool && rest.endsWith(`_${tool}`) ? rest.slice(0, -tool.length - 1) : rest)
    || n.tool;
  return {
    server,
    // A prompt saved before the identity travelled: read the tool off the tail.
    tool: tool || (raw && rest.startsWith(`${raw}_`) ? rest.slice(raw.length + 1) : ''),
  };
}

/** An MCP tool's name for a sentence: `tide_height` -> "tide height". */
function mcpToolWords(tool: string): string {
  return tool.replace(/[_-]+/g, ' ').trim();
}

/** Nesting past this depth prints as an ellipsis, the cap `argsText` uses too. */
const MAX_ARG_DEPTH = 64;

/**
 * *value* as one line of JSON, built with a stack and a depth cap, never recursion:
 * an argument nested deeply enough to overflow `JSON.stringify` still renders.
 */
function inlineArg(value: unknown): string {
  type Step = { text: string } | { value: unknown; depth: number };
  const out: string[] = [];
  const steps: Step[] = [{ value, depth: 0 }];
  while (steps.length) {
    const step = steps.pop()!;
    if ('text' in step) {
      out.push(step.text);
      continue;
    }
    const { value: v, depth } = step;
    if (v === null || typeof v !== 'object') {
      out.push(JSON.stringify(v) ?? String(v));
      continue;
    }
    if (depth >= MAX_ARG_DEPTH) {
      out.push(Array.isArray(v) ? '[…]' : '{…}');
      continue;
    }
    const list = Array.isArray(v);
    const entries: Array<[string, unknown]> = list
      ? (v as unknown[]).map((item, i) => [String(i), item])
      : Object.entries(v as Record<string, unknown>).filter(([, x]) => x !== undefined && typeof x !== 'function');
    // Reading order, then pushed last-to-first below so the stack pops it in
    // that same order: open, each key and value, close.
    const next: Step[] = [{ text: list ? '[' : '{' }];
    entries.forEach(([k, x], i) => {
      next.push({ text: `${i ? ',' : ''}${list ? '' : `${JSON.stringify(k)}:`}` });
      next.push({ value: x, depth: depth + 1 });
    });
    next.push({ text: list ? ']' : '}' });
    for (let i = next.length - 1; i >= 0; i--) steps.push(next[i]);
  }
  return out.join('');
}

/** A connector call's arguments as entries. GAIA's own risk note rides along in the args for the relay to speak; it is not sent to the server, so it is never an entry. */
function mcpArgEntries(args: Record<string, unknown>): Array<{ key: string; value: unknown }> {
  return Object.entries(args)
    .filter(([key, value]) => value !== undefined && key !== '_risk_note')
    .map(([key, value]) => ({ key, value }));
}

/** A connector call's arguments on one line, e.g. `harbour: Whitby`. */
function mcpArgsLine(args: Record<string, unknown>): string {
  return mcpArgEntries(args)
    .map(({ key, value }) => `${key}: ${typeof value === 'string' ? value : inlineArg(value)}`)
    .join(' · ');
}

/** A connector call split for the card to mark up: its tool in words, and each argument the server gets. */
export function mcpCallParts(n: GaiaNotification): { head: string; args: Array<{ key: string; value: unknown }> } {
  const call = mcpCall(n);
  return {
    head: call?.tool ? mcpToolWords(call.tool) : '',
    args: mcpArgEntries(n.toolArgs ?? {}),
  };
}

/** A connector call in one line: its tool, then the arguments sent, e.g. `tide height · harbour: Whitby`. */
export function mcpCallLine(n: GaiaNotification): string {
  const call = mcpCall(n);
  return [
    call?.tool ? mcpToolWords(call.tool) : '',
    mcpArgsLine(n.toolArgs ?? {}),
  ].filter(Boolean).join(' · ');
}

/** Tools whose relayed summary is the exact text being approved (`EXACT_TEXT_ARG` in call_risk.py). The flagship runs them from its send-email skill, so they also arrive namespaced. */
const EXACT_MAIL_TOOLS = ['send_now', 'send_draft', 'reply_to_message', 'forward_message', 'discard_draft', 'update_draft'];
export const EXACT_SUMMARY_TOOLS = new Set([...EXACT_MAIL_TOOLS, ...EXACT_MAIL_TOOLS.map((tool) => `send-email/${tool}`)]);

/**
 * A relayed command prompt with no args: `command[\n…]\nin <folder>[\n(extras)]\n<risk note>`
 * (`render_command_summary` in sse_translation.py). The command keeps its own lines.
 */
export function splitCommandSummary(summary: string): { command: string; folder: string; extras: string; note: string } | null {
  const lines = summary.split('\n');
  if (lines.length < 2) return null;
  // No note when the call carries no risk worth naming: the folder is then last.
  const hasNote = !lines[lines.length - 1].startsWith('in ');
  const note = hasNote ? lines[lines.length - 1].trim() : '';
  const body = hasNote ? lines.slice(0, -1) : lines;
  let at = -1;
  for (let i = body.length - 1; i > 0; i--) {
    if (body[i].startsWith('in ')) { at = i; break; }
  }
  if (at < 0) return { command: body.join('\n'), folder: '', extras: '', note };
  return {
    command: body.slice(0, at).join('\n'),
    folder: body[at].slice(3).trim(),
    extras: body.slice(at + 1).join(' ').trim(),
    note,
  };
}

/** Longest command a button shows whole; a longer one keeps both ends around a visible "…". */
export const SCOPE_COMMAND_CHARS = 64;

/**
 * "running this exact command", for a grant of exactly the multi-line command the card shows, which
 * one button can't show readably. Null when the grant is anything else, so the words never cover more.
 */
export function exactCommandRef(n: GaiaNotification): MessageRef | null {
  if (!n.alwaysScope?.startsWith(BASH_EXACT_SCOPE)) return null;
  const granted = n.alwaysScope.slice(BASH_EXACT_SCOPE.length).trim();
  const arg = n.toolArgs?.command;
  const shown = typeof arg === 'string' ? arg : splitCommandSummary(n.summary ?? '')?.command ?? '';
  if (!granted || granted !== shown.trim()) return null;
  return /[\r\n]/.test(granted) ? ref('prompt.always.exactCommand') : null;
}

/** A grant's folder by its name alone, for a button; the full path stays in its tooltip. */
export function shortScope(scope: string): string {
  // A command (gaiacpp quotes it in backticks) is never shortened by its paths: `cp /a/x /b/y`
  // would read `cp y`, and `mkdir /a && rm -rf /b` would read `mkdir b`. It is shown as written,
  // or cut where the cut shows.
  if (scope.includes('`')) {
    if (scope.length <= SCOPE_COMMAND_CHARS) return scope;
    return `${scope.slice(0, SCOPE_COMMAND_CHARS - 20)} … ${scope.slice(-16)}`;
  }
  // A translated scope wraps its path in direction isolates (U+2068 ... U+2069).
  return scope.replace(/(\s\u2068?)((?:[A-Za-z]:)?[\\/][^\u2069]*)(\u2069?)$/, (_, lead: string, path: string, close: string) => {
    const name = path.split(/[\\/]/).filter(Boolean).pop();
    return `${lead}${name ?? path}${close}`;
  });
}

/** Lines of code a prompt shows before "Show all". */
export const PROMPT_CODE_PREVIEW_LINES = 12;

/** `45` -> "45s", `600` -> "10:00". */
export function formatCountdown(seconds: number): string {
  if (seconds < 60) return `${seconds}s`;
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}:${String(secs).padStart(2, '0')}`;
}

