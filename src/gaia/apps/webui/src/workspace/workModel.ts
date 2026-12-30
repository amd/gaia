// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { chatDraftKey } from '../utils/savedDraft';
import { visibleName } from '../utils/calendarApproval.core';
/** Only metadata already listed by GAIA. No transcript reads, network calls or file access. */
import type { Document, Schedule, Session } from '../types';
import type { WorkDesk, WorkLink, WorkProject, WorkWatch } from '../types/api.gen';

export type Source = Pick<WorkWatch, 'kind' | 'id'>;
export type Print = 'product' | 'deck' | 'code' | 'invoice' | 'family' | 'ski' | 'climb' | 'travel' |
    'inbox-triage' | 'cards.try.recipe' | 'data-analysis' | 'document-brief' | 'cards.try.checklist' |
    'research-report' | 'check-in' | 'conversation' | 'ledger' | 'planner' | 'shop' | 'celebration';
export type Reason = 'input' | 'draft' | 'finished' | 'failed' | 'pinned' | 'resume' | 'file' |
    'group' | 'next' | 'task' | 'changed' | 'due' | 'repeat' | 'continueProject' | 'running';
export interface Suggestion {
    key: string;
    kind: 'chat' | 'document' | 'project' | 'watch' | 'group' | 'repeat';
    id: string;
    title: string;
    print: Print;
    reason: Reason;
    taskId?: string;
    agenda?: 'late' | 'today' | 'plan';
    deadline?: number;
    detail?: string;
    count?: number;
    weekly?: boolean;
    previous?: string[];
    at: number;
    rank: number;
}
export interface Sources {
    chats: Map<string, Session>;
    docs: Map<string, Document>;
    schedules: Map<string, Schedule>;
    projects: Map<string, WorkProject>;
    publicFiles: Set<string>;
    restricted: Set<string>;
    library: 'ready' | 'checking' | 'failed';
    /** The chat list hasn't arrived, so a missing chat may still be a private one. */
    unchecked?: boolean;
    /** The library hasn't answered yet, so an absent file isn't a deleted one. */
    filesUnread?: boolean;
    /** Public at the last check, for lists that must not empty during a routine one. */
    lastPublic?: Set<string>;
    folders: Map<string, string>;
    repeatedTitles: Set<string>;
    chatLabels: Map<string, { file: string; text: string }>;
}
export interface Activity {
    drafts: ReadonlySet<string>;
    edits?: ReadonlyMap<string, number>;
    awaiting: Readonly<Record<string, unknown>>;
    busy: ReadonlySet<string>;
}
export const sourceKey = (s: Source) => s.kind + ':' + s.id;
export const linkKey = (link: WorkLink) => sourceKey(link) + ':' + (link.message_id ?? '');
export const isChat = (s: Session) => !s.private && (!s.kind || s.kind === 'chat');
export const readyFile = (doc: Document) => !doc.indexing_status || doc.indexing_status === 'complete';
export function stamp(time: string | null) {
    if (!time) return 0;
    // SQLite records UTC without an offset. Use local time for weekday patterns.
    const utc = /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(time) ? time.replace(' ', 'T') + 'Z' : time;
    return Date.parse(utc) || 0;
}
export const DAY = 86400000;

/** An edit is evidence of a return, never of a new message or a changed project. */
export function chatActivity(chat: Session, activity: Activity, now: number) {
    const key = chatDraftKey(chat.id);
    const edit = activity.drafts.has(key) ? activity.edits?.get(key) : undefined;
    const at = stamp(chat.updated_at);
    return edit && edit > at && edit <= now ? edit : at;
}

export function workSources(sessions: Session[], documents: Document[], schedules: Schedule[], projects: WorkProject[]): Sources {
    const chats = new Map<string, Session>();
    const hidden = new Set<string>();
    const restricted = new Set<string>();
    const shared = new Set<string>();
    for (const s of sessions) {
        const visible = isChat(s);
        if (visible) chats.set(s.id, s);
        else restricted.add('chat:' + s.id);
        for (const id of s.document_ids ?? []) (visible ? shared : hidden).add(id);
    }
    const docs = new Map<string, Document>();
    const publicFiles = new Set<string>();
    for (const doc of documents) {
        docs.set(doc.id, doc);
        // A new library reply can precede the owner's chat list. Unknown
        // ownership is not evidence that this is a public document.
        if (shared.has(doc.id) || (!hidden.has(doc.id) && !(doc.sessions_using > 0))) publicFiles.add(doc.id);
    }
    for (const id of hidden) if (!shared.has(id)) restricted.add('document:' + id);
    const first = new Map<string, string>();
    const repeatedTitles = new Set<string>();
    for (const chat of chats.values()) {
        const name = chat.title.trim().toLowerCase();
        const match = first.get(name);
        if (!match) first.set(name, chat.id);
        else { repeatedTitles.add(match); repeatedTitles.add(chat.id); }
    }
    return { chats, docs, library: 'ready', publicFiles, restricted, repeatedTitles, folders: duplicateFolders(docs.values()), schedules: new Map(schedules.map((s) => [s.id, s])),
        chatLabels: chatFileLabels(chats, repeatedTitles, docs, publicFiles),
        projects: new Map(projects.map((p) => [p.id, p])) };
}

/** Something only a private chat holds. It can still be let go of, but its name, folder and note stay hidden. */
export function secret(source: Source, index: Sources): boolean {
    if (index.restricted.has(sourceKey(source))) return true;
    // Until the lists arrive, only what they last showed as public may be named.
    if (source.kind === 'chat') return !!index.unchecked && !index.chats.has(source.id);
    if (source.kind !== 'document') return false;
    return index.unchecked ? !(index.lastPublic ?? index.publicFiles).has(source.id) : !!index.filesUnread && !index.docs.has(source.id);
}

/** A complete session list includes private and automated sessions. Keep
 * those links out of every search, even when the match is a project note.
 * A deleted source still leaves the user's project name searchable. */
export function searchableProject(project: WorkProject, index: Sources) {
    if (index.unchecked && project.links.length) return false;
    return project.links.every(link => {
        if (index.restricted.has(sourceKey(link))) return false;
        return link.kind === 'chat' || (index.library === 'ready' &&
            (!index.docs.has(link.id) || index.publicFiles.has(link.id)));
    });
}

export function searchableWatch(watch: WorkWatch, index: Sources) {
    if (watch.kind === 'project') {
        const project = index.projects.get(watch.id);
        return !!project && !project.archived && searchableProject(project, index);
    }
    if (watch.kind === 'document') return index.publicFiles.has(watch.id);
    return !!titleOf(watch, index);
}

/** Scope reads to the source session. Polling other chats, schedules or
 * files should never cause a history lookup or clear an open preview. */
export function chatRevision(index: Sources, id: string): string {
    const chat = index.chats.get(id);
    return chat ? [id, chat.updated_at, chat.message_count].join('/') : '';
}

function labelParts(doc: Document) {
    const folders = doc.filepath.split(/[\\/]/).slice(0, -1);
    const parts = [visibleName(doc.filename)];
    for (let i = folders.length - 1; i >= 0 && i >= folders.length - 2; i--) {
        const part = folders[i];
        // Never climb into a profile name, drive or network host.
        if (!part || /^[a-z]:$/i.test(part) || /^(users|home)$/i.test(folders[i - 1]) ||
            (i === 2 && !folders[0] && !folders[1])) break;
        parts.push(visibleName(part));
    }
    return parts;
}

/** A single verified attachment can tell two identically named chats
 * apart. Use only its filename or a nearby folder. Count every attached
 * file, even in multi-file chats where we won't choose one on the user's
 * behalf. A shared label can't identify a conversation. */
function chatFileLabels(chats: Map<string, Session>, repeated: Set<string>, docs: Map<string, Document>, allowed: Set<string>) {
    const labels = new Map<string, { file: string; text: string }>();
    const filenames = new Map<string, string[]>();
    const groups = new Map<string, Map<string, string | null>>();
    const choices: { owner: Map<string, string | null>; id: string; file: string; parts: string[] }[] = [];
    for (const id of repeated) {
        const chat = chats.get(id)!;
        const files = chat.document_ids;
        if (!files?.length) continue;
        const title = chat.title.trim().toLowerCase();
        let owner = groups.get(title);
        if (!owner) groups.set(title, owner = new Map());
        for (const file of files) {
            const doc = docs.get(file);
            if (!doc || !allowed.has(file) || !readyFile(doc)) continue;
            let parts = filenames.get(file);
            if (!parts) {
                parts = labelParts(doc);
                filenames.set(file, parts);
            }
            for (const part of parts) {
                const key = part.trim().toLowerCase();
                owner.set(key, !owner.has(key) || owner.get(key) === id ? id : null);
            }
            if (files.length === 1) choices.push({ owner, id, file, parts });
        }
    }
    for (const { owner, id, file, parts } of choices) {
        const text = parts.find(part => part.trim() && owner.get(part.trim().toLowerCase()) === id);
        if (text) labels.set(id, { file, text });
    }
    return labels;
}

export function chatFileLabel(id: string, index: Sources) {
    const hint = index.chatLabels.get(id);
    if (hint && index.library === 'ready' && index.publicFiles.has(hint.file)) return hint.text;
}

export function chatTag(id: string, index: Sources) {
    return index.repeatedTitles.has(id) ? '#' + id.slice(-6) : undefined;
}

export function distinguish(source: Source & { message_id?: number | null }, index: Sources) {
    if (source.kind === 'document') return index.folders.get(source.id);
    // The attachment may have been added long after this one exchange.
    if (source.kind === 'chat' && source.message_id != null) return chatTag(source.id, index);
    if (source.kind === 'chat') return chatFileLabel(source.id, index) ?? chatTag(source.id, index);
    return undefined;
}

/** Deleted for good, not merely private or still being checked. */
export function sourceGone(source: Source, index: Sources): boolean {
    if (index.unchecked || index.restricted.has(sourceKey(source)) || titleOf(source, index)) return false;
    return source.kind !== 'document' || (index.library === 'ready' && !index.filesUnread);
}

/** Two projects can share a name. The next step or last change tells them apart. */
export function projectOption(p: WorkProject, all: WorkProject[], date: (at: number) => string): string {
    const name = p.name.trim().toLowerCase();
    const same = all.filter(other => other.name.trim().toLowerCase() === name);
    if (same.length < 2) return p.name;
    const step = p.next_step && same.every(other => other === p || other.next_step !== p.next_step) ? p.next_step : date(p.updated);
    return p.name + ' · ' + step;
}

export function titleOf(source: Source, index: Sources): string | undefined {
    switch (source.kind) {
        case 'chat': return index.chats.get(source.id)?.title;
        case 'document': {
            const doc = index.docs.get(source.id);
            return doc ? visibleName(doc.filename) : undefined;
        }
        case 'schedule': return index.schedules.get(source.id)?.name;
        case 'project': return index.projects.get(source.id)?.name;
    }
}

export function folderOf(path: string) {
    return visibleName(path.split(/[\\/]/).slice(0, -1).filter(Boolean).slice(-2).join(' / '));
}

function parentName(path: string) {
    const parts = path.split(/[\\/]/);
    return parts[parts.length - 2];
}

type NamedFile = Pick<Document, 'id' | 'filename' | 'filepath'>;

/** Display a common filename once when all matching folders are distinct.
 * Only visible, available results may contribute a name or illustration. */
export function fileGroup(hits: readonly NamedFile[], folders: ReadonlyMap<string, string>) {
    if (hits.length < 2 || !hits[0].filename) return null;
    const first = hits[0];
    const labels = new Set<string>();
    let parent = parentName(first.filepath);
    for (const hit of hits) {
        const folder = folders.get(hit.id);
        if (!folder || hit.filename !== first.filename || labels.has(folder)) return null;
        labels.add(folder);
        if (parent && parentName(hit.filepath) !== parent) parent = '';
    }
    // A common Invoices folder is evidence. One customer's folder alone isn't.
    return { name: visibleName(first.filename), print: parent ? filePrint(first) : topic(first.filename) };
}

/** Use the shortest parent suffix that distinguishes repeated filenames,
 * including two customers whose files are both under "Invoices". */
export function duplicateFolders(docs: Iterable<NamedFile>) {
    const names = new Map<string, NamedFile[]>();
    const labels = new Map<string, string>();
    for (const doc of docs) {
        const name = doc.filename.toLowerCase();
        const same = names.get(name);
        if (same) same.push(doc);
        else names.set(name, [doc]);
    }
    for (const group of names.values()) {
        if (group.length < 2) continue;
        let paths = group.map(doc => ({ id: doc.id, parts: doc.filepath.split(/[\\/]/).slice(0, -1).filter(Boolean) }));
        for (let n = 1; paths.length; n++) {
            const labelsHere = new Set<string>();
            const repeated = new Set<string>();
            for (const { id, parts } of paths) {
                const value = parts.slice(-n).join(' / ');
                labels.set(id, visibleName(value));
                const key = labels.get(id)!.toLowerCase();
                if (labelsHere.has(key)) repeated.add(key);
                labelsHere.add(key);
            }
            paths = paths.filter(({ id, parts }) => parts.length > n && repeated.has(labels.get(id)!.toLowerCase()));
        }
    }
    return labels;
}

/** Keep ids, counts and server timestamps. A rename or read receipt alone
 * does not mean an answer arrived. A missing source cannot signal a change. */
export function observed(source: Source, index: Sources): string | null {
    const id = source.id;
    switch (source.kind) {
        case 'chat': {
            const s = index.chats.get(id);
            return s ? [s.message_count, s.last_run_status ?? ''].join('/') : null;
        }
        case 'document': {
            if (index.library !== 'ready') return null;
            const d = index.docs.get(id);
            return d ? [d.indexed_at, d.indexing_status, d.file_size].join('/') : null;
        }
        case 'schedule': {
            const s = index.schedules.get(id);
            return s ? [s.run_count, s.last_run_at, s.error_count].join('/') : null;
        }
        case 'project': {
            const p = index.projects.get(id);
            if (!p || p.archived || pendingFiles(source, index)) return null;
            if (index.filesUnread && p.links.some(l => l.kind === 'document' && !index.docs.has(l.id))) return null;
            const seen = p.links.map((link) => observed(link, index));
            // One deleted chat must not stop the project from following the rest.
            if (seen.length && (index.unchecked || seen.every((v) => v === null))) return null;
            return JSON.stringify(seen.map((v) => v ?? ''));
        }
    }
}

export function pendingFiles(source: Source, index: Sources) {
    if (index.library === 'ready') return false;
    return source.kind === 'document' || (source.kind === 'project' &&
        index.projects.get(source.id)?.links.some(link => link.kind === 'document'));
}

/** Someone who has the answer in front of them doesn't need to be told about it. */
function alreadyRead(source: Source, index: Sources) {
    return source.kind === 'chat' && index.chats.get(source.id)?.unread === false;
}

export function watchState(watch: WorkWatch, index: Sources, now: number) {
    if (watch.paused) return 'paused';
    if (watch.kind === 'project' && index.projects.get(watch.id)?.archived) return 'missing';
    if (pendingFiles(watch, index)) return index.library === 'checking' ? 'checking' : 'unchecked';
    // A date the user chose still comes, even when the chat or file it was about is gone.
    if (watch.due !== null) {
        const found = !!titleOf(watch, index);
        if (now >= watch.due && (found || !index.unchecked)) return 'due';
        return found ? 'later' : 'missing';
    }
    if (!titleOf(watch, index)) return 'missing';
    const latest = observed(watch, index);
    if (latest === null) return 'missing';
    if (latest !== watch.seen) {
        if (watch.kind === 'project') {
            const old = previousLinks(watch);
            if (old?.length !== index.projects.get(watch.id)!.links.length) return 'missing';
            return changedLink(watch, index) ? 'changed' : 'watching';
        }
        if (!alreadyRead(watch, index)) return 'changed';
    }
    if (watch.kind === 'schedule' && index.schedules.get(watch.id)?.status !== 'active') return 'inactive';
    return 'watching';
}

/** A count is enough in the sidebar. Suppress private or unresolved links
 * here, just as on the home screen. No titles or notes outside My work. */
export function readyFollowUps(desk: WorkDesk, index: Sources, now: number) {
    let count = 0;
    for (const item of desk.watches) {
        if (index.restricted.has(sourceKey(item))) continue;
        if (item.kind === 'document' && !index.publicFiles.has(item.id) && !sourceGone(item, index)) continue;
        const project = item.kind === 'project' && index.projects.get(item.id);
        if (item.kind === 'project' && (!project || !searchableProject(project, index))) continue;
        const state = watchState(item, index, now);
        if (state === 'changed' || state === 'due') count++;
    }
    return count;
}

function previousLinks(watch: WorkWatch): string[] | undefined {
    if (watch.kind !== 'project' || watch.due !== null) return;
    try {
        const old: unknown = JSON.parse(watch.seen);
        if (Array.isArray(old) && old.every((v) => typeof v === 'string')) return old;
    } catch (err) {
        // A broken checkpoint is unavailable, never evidence for a new reply.
        if (!(err instanceof SyntaxError)) throw err;
    }
}

/** A project can link several answers from the same chat. Changes are
 * recorded per source. Link to today's conversation, not an old excerpt. */
export function projectChanges(watch: WorkWatch, index: Sources) {
    if (pendingFiles(watch, index)) return [];
    const old = previousLinks(watch);
    const links = index.projects.get(watch.id)?.links;
    if (!old || !links || old.length !== links.length) return [];
    const changes = new Map<string, { link: WorkLink; seen: string }>();
    for (const [i, link] of links.entries()) {
        if (index.restricted.has(sourceKey(link))) continue;
        const current = observed(link, index);
        if (current !== null && current !== old[i] && !alreadyRead(link, index)) {
            changes.set(sourceKey(link), { link: { ...link, message_id: null }, seen: old[i] });
        }
    }
    return [...changes.values()];
}

export function changedLinks(watch: WorkWatch, index: Sources): WorkLink[] {
    return projectChanges(watch, index).map(change => change.link);
}

export function changedLink(watch: WorkWatch, index: Sources): WorkLink | undefined {
    return changedLinks(watch, index)[0];
}

/** A folder keeps its ink as it moves through the list and opens. */
export function tone(id: string) {
    return [...id].reduce((n, c) => (n + c.charCodeAt(0)) % 3, 0);
}

export function filePrint(doc: { filename: string; filepath: string }): Print {
    const subject = topic(doc.filename);
    if (subject !== 'document-brief' && subject !== 'conversation') return subject;
    // A generic May.pdf can be an invoice when its folder says so. Don't
    // infer from arbitrary ancestors such as a user's home directory.
    const folder = parentName(doc.filepath);
    const context = folder && topic(folder);
    return context && context !== 'conversation' ? context : subject;
}

const art: Record<string, Print> = {
    spreadsheet: 'data-analysis', chart: 'data-analysis', presentation: 'deck', document: 'document-brief',
    legal: 'document-brief', writing: 'document-brief', code: 'code', bug: 'code',
    tasks: 'cards.try.checklist', work: 'product', mail: 'inbox-triage', travel: 'travel',
    money: 'invoice', family: 'family', home: 'family', food: 'cards.try.recipe',
    search: 'research-report', calendar: 'check-in',
};

export function iconPrint(icon?: string): Print {
    return icon && Object.prototype.hasOwnProperty.call(art, icon) ? art[icon] : 'conversation';
}

/** Reuse one coding preference while distinguishing the actual task.
 * Only inspect the short, already-visible title. A generic "test" or a PR
 * campaign could just as easily be about something else. */
export function engineeringPrint(name: string) {
    if (/\b(release[- ]notes?|changelog|versionshinweise|notas (?:de|da) versi[óo]n|notas (?:de|da) vers[aã]o)\b|ملاحظات الإصدار/i.test(name)) return 'release';
    if (/\b(pull[- ]requests?|merge[- ]requests?|code[- ]reviews?|pr\s*#?\d+|revisi[oó]n de c[oó]digo|revis[aã]o de c[oó]digo)\b|طلب دمج|مراجعة الكود/i.test(name) ||
        /\bPRs?\s*$/.test(name)) return 'patch';
    if (/\b((?:unit|integration|compatibility|regression|e2e|browser|software|smoke|ci)[- ]tests?|test[- ]suite|unittests?|kompatibilitätstests?|pruebas de compatibilidad|testes de compatibilidade)\b|اختبارات التوافق/i.test(name)) return 'bench';
    if (/\b(websites?|web[- ]?pages?|landing[- ]page|webseite|sitio web|site web|p[aá]gina web)\b|موقع ويب/i.test(name)) return 'website';
}

/** A neutral conversation print for unknown subjects. Never guess who a person is. */
export function topic(name: string, icon?: string): Print {
    if (/\b(climb(?:ing)?|bouldering|crags?|escalada|klettern)\b|تسلق/i.test(name)) return 'climb';
    if (/\b(ski(?:ing|s)?|snowboard(?:ing)?|alpine|hiking|esqu[ií])\b|تزلج/i.test(name)) return 'ski';
    if (/\b(invoice[s]?|expenses?|receipts?|bills?|facturas?|rechnung|faturas?|ledger)\b|فاتورة/i.test(name)) return 'invoice';
    if (/\b(slides?|deck|board (?:packet|report)|presentation|pptx?|keynote|präsentation|apresentação)\b|عرض تقديمي/i.test(name)) return 'deck';
    if (/\b(github|git|debug|compiler|repo|commit)\b|\.(tsx?|jsx?|cpp|py|html|go|rs|java|css|sql)$/i.test(name) || engineeringPrint(name)) return 'code';
    if (/\b(school|kids|family|daycare|pickup|escuela|schule|fam[ií]lia)\b|المدرسة/i.test(name)) return 'family';
    if (/\b(quarterly plan(?:ning)?|annual plan|planning (day|session)|meetings?|agenda|schedules?|appointments?|calendar|reuni[oó]n|reunião|termine?|quartalsplan)\b|اجتماع|مواعيد/i.test(name)) return 'planner';
    if (/\b(shops?|storefront|supplier[s]?|stockroom|inventory|vendors?|purchase orders?|proveedores?|tienda|fornecedores?|loja|lieferanten?|lagerbestand)\b|متجر|المورّد/i.test(name)) return 'shop';
    if (/\b(birthdays?|weddings?|anniversary|(?:opening|launch|dinner|office|surprise) party|celebration|fiesta|cumpleaños|aniversário|geburtstag|hochzeit)\b|عيد ميلاد|حفل/i.test(name)) return 'celebration';
    if (/\b(launch|roadmap|sprint|rollout|product|milestone|beta)\b/i.test(name)) return 'product';
    if (/\b(trip|travel|itinerary|flight|viaje|reise|viagem)\b/i.test(name)) return 'travel';
    if (/\b(email|inbox|mail)\b/i.test(name)) return 'inbox-triage';
    if (/\b(recipe|dinner|meal|receta|rezept)\b/i.test(name)) return 'cards.try.recipe';
    if (/\b(research|compare|investigate|investigar|recherche)\b/i.test(name)) return 'research-report';
    if (/\b(pricing|revenue|budget[s]?|finance|cash flow|earnings|presupuesto|ingresos|orçamento|umsatz|preiskalkulation)\b|الميزانية|الإيرادات/i.test(name)) return 'ledger';
    if (/\b(analysis|analytics|spreadsheet|dashboard|tables?|statistik|planilha)\b/i.test(name)) return 'data-analysis';
    if (/\b(checklist|to-do|tasks?|packing list|pendientes)\b/i.test(name)) return 'cards.try.checklist';
    if (/\.(xlsx?|csv|tsv|ods)$/i.test(name)) return 'data-analysis';
    if (/\.(pdf|md|txt|docx?|odt)$/i.test(name)) return 'document-brief';
    return iconPrint(icon);
}

/** Finishing a reminder retires only this version of the ordinary card.
 * A new turn, a freshly indexed copy or another project edit can bring it back. */
export function completedKey(source: Source, index: Sources) {
    const { id, kind } = source;
    if (kind === 'schedule') return;
    const version = kind === 'project' ? index.projects.get(id)?.updated
        : kind === 'document' ? stamp(index.docs.get(id)?.indexed_at ?? null)
        : index.chats.get(id)?.message_count;
    if (version != null) return 'done:' + sourceKey(source) + ':' + version;
}

export function withWatch(desk: WorkDesk, source: Source, value?: WorkWatch): WorkDesk {
    const rest = desk.watches.filter((w) => sourceKey(source) !== sourceKey(w));
    return { ...desk, watches: value ? [value, ...rest] : rest };
}

/** What a person can edit. Ticking a task also moves `updated`, which is no
 * reason to say the project changed. */
export function sameProject(a: WorkProject, b: WorkProject) {
    return a.name === b.name && a.notes === b.notes && a.next_step === b.next_step && a.archived === b.archived
        && JSON.stringify(a.links) === JSON.stringify(b.links);
}

/** Change part of a project as it is now, never from an older copy. */
export function editProject(desk: WorkDesk, id: string, edit: (now: WorkProject) => Partial<WorkProject>, index: Sources): WorkDesk {
    const now = desk.projects.find(p => p.id === id);
    if (!now) throw new Error('Project unavailable');
    return withProject(desk, { ...now, ...edit(now), updated: Math.max(now.updated + 1, Date.now()) }, index);
}

export function withProject(desk: WorkDesk, project: WorkProject, index: Sources): WorkDesk {
    const old = desk.projects.find((p) => p.id === project.id);
    const projects = [project, ...desk.projects.filter((p) => p.id !== project.id)];
    const target = { kind: 'project', id: project.id } as const;
    const watch = desk.watches.find((w) => sourceKey(w) === sourceKey(target));
    const next = { ...desk, projects };
    if (!watch) return next;
    const changed = JSON.stringify(old?.links) !== JSON.stringify(project.links);
    if (!changed || watch.due !== null) return next;
    // Editing the list of sources never acknowledges an unread change.
    // Carry the last reviewed version by source, even across a reorder.
    const last = previousLinks(watch);
    const seenBySource = new Map(old?.links.map((link, i) => [sourceKey(link), last?.[i]]));
    const seen = project.links.map(link => seenBySource.get(sourceKey(link)) ?? observed(link, index));
    if (seen.some(value => value === null)) {
        throw new Error('Could not establish a baseline for a new project source');
    }
    return withWatch(next, target, { ...watch, seen: JSON.stringify(seen) });
}
