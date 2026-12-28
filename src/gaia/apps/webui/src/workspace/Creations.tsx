// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName, visibleText } from '../utils/calendarApproval.core';
import { useEffect, useMemo, useState } from 'react';
import { ArrowUpRight, ChevronDown, FileText, FolderOpen, FolderPlus, History, Search } from 'lucide-react';
import { useT } from '../i18n/useT';
import type { Translate } from '../i18n/translator';
import type { FileDiff } from '../types/changes';
import { DiffCard } from '../components/render/DiffCard';
import '../components/render/render.css';
import * as api from '../services/api';
import { historyLookup } from './historyLookup';
import { nextCreationResults } from '../stores/workStore';
import type { WorkCreation, WorkLink } from '../types/api.gen';
import { useDesk } from './deskContext';
import { WorkList, when, workHit } from './WorkParts';
import { chatRevision, folderOf, topic, type Sources } from './workModel';
import { WorkPrint } from './WorkPrint';

interface Scope { id: string; wholeChats: string[]; exchanges: WorkLink[] }
const filename = (path: string) => path.split(/[\\/]/).pop() || path;
const recorded = (time: string) => time.includes('T') ? time : time.replace(' ', 'T') + 'Z';

export function groupCreations(items: WorkCreation[], index: Sources, scope?: Scope) {
    const byPath = new Map<string, WorkCreation[]>();
    const chats = new Set(scope?.wholeChats);
    const turns = new Set(scope?.exchanges.map((l) => l.id + ':' + l.message_id));
    for (const item of items) {
        if (!index.chats.has(item.session_id)) continue;
        if (scope && !chats.has(item.session_id) && !turns.has(item.session_id + ':' + item.message_id)) continue;
        const list = byPath.get(item.key) ?? [];
        list.push(item);
        byPath.set(item.key, list);
    }
    return [...byPath.values()];
}

/** One recorded change at a time. Keep the size and line limits separate
 * so an edit containing thousands of blank lines cannot flood the list. */
export function recordedDiff(file: FileDiff | undefined, t: Translate) {
    if (!file) return { unified: '', note: t('work.noDiff') };
    const sizes = { before: file.before_size, after: file.after_size };
    const badge = t(`changes.${file.change}`);
    if (file.too_large || file.binary) return {
        badge, unified: '', note: t(file.too_large ? 'changes.tooLarge' : 'changes.binary', sizes),
    };
    const excerpt = file.unified.slice(0, 16000).split('\n', 180).join('\n');
    const partial = file.truncated || excerpt.length < file.unified.length;
    return { badge, unified: excerpt, note: partial ? t('changes.truncated') : !excerpt ? t('work.noDiff') : undefined };
}

type Lookup = ReturnType<typeof historyLookup>;

function CreationDetails({ entries, lookup }: { entries: WorkCreation[]; lookup: Lookup }) {
    const { index, openChat, navigate } = useDesk();
    const t = useT();
    const latest = entries[0];
    const { path, session_id } = latest;
    const revision = chatRevision(index, session_id);
    const [output, setOutput] = useState<Awaited<ReturnType<Lookup['output']>>>();
    const [fileError, setFileError] = useState('');
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const [preview, setPreview] = useState<string>();
    const [diff, setDiff] = useState<{ id: number; revision: string; data: ReturnType<typeof recordedDiff> }>();
    const run = async (action: () => Promise<unknown>) => {
        setError('');
        setBusy(true);
        try { await action(); }
        catch (err) { setError(err instanceof Error ? err.message : t('work.unavailable')); }
        finally { setBusy(false); }
    };
    useEffect(() => {
        // Opening an archived change doesn't depend on the current file
        // existing. Keep the history buttons usable during the disk check.
        let stopped = false;
        setOutput(undefined);
        setFileError('');
        lookup.output(latest, revision).then(
            current => { if (!stopped) setOutput(current); },
            err => { if (!stopped) setFileError(err instanceof Error && err.message ? err.message : t('work.unavailable')); },
        );
        return () => { stopped = true; };
    }, [latest, lookup, revision, t]);
    const showFile = () => run(async () => {
        const file = await api.previewFile(path, 35, session_id);
        const text = file.is_text ? file.preview_lines.join('\n') : '';
        const partial = text.length > 12000 || (file.is_text && file.total_lines != null && file.total_lines > file.preview_lines.length);
        setPreview(file.is_text ? visibleText(text.slice(0, 12000), true) + (partial ? '\n…' : '') || t('work.blank')
            : [file.size_display, file.extension, t('work.noPreview')].join(' · '));
    });
    const compare = (entry: WorkCreation) => run(async () => {
        setDiff(undefined);
        const version = chatRevision(index, entry.session_id);
        const turnId = await lookup.turn(entry, version);
        const files = turnId ? (await api.getTurnDiff(entry.session_id, turnId)).files : [];
        const file = files.find(f => f.path === entry.path);
        setDiff({ id: entry.message_id, revision: version, data: recordedDiff(file, t) });
    });
    const live = output && output.state === 'present' && output.change !== 'deleted';
    return <div className="work-file-detail">
        <p className="work-path" dir="ltr">{visibleName(path)}</p>
        {fileError && <p role="alert" className="work-hint">{fileError}</p>}
        {error && <p role="alert" className="work-hint">{error}</p>}
        {output === undefined && !fileError && <p role="status">{t('work.state.checking')}</p>}
        {busy && <p role="status">{t('work.loading')}</p>}
        {output !== undefined && !live && <p role="status">{t(output?.state === 'undone' ? 'work.undone' : 'work.gone')}</p>}
        {live && <div className="work-actions">
            {output.revealable && <button type="button" className="work-secondary" disabled={busy} aria-expanded={!!preview}
                onClick={() => preview ? setPreview(undefined) : void showFile()}>
                <Search size={14} />{t(preview ? 'fileBrowser.closePreview' : 'work.preview')}
            </button>}
            {output.openable && <button type="button" className="work-secondary" disabled={busy}
                onClick={() => void run(() => api.openFileInApp(path, session_id))}>
                <ArrowUpRight size={14} />{t('work.openFile')}
            </button>}
            {output.revealable && <button type="button" className="work-secondary" disabled={busy}
                onClick={() => void run(() => api.openFileOrFolder(path, true, session_id))}>
                <FolderOpen size={14} />{t('work.folder')}
            </button>}
        </div>}
        {preview && <pre className="work-preview" dir="auto">{preview}</pre>}
        <h3>{t('work.history')}</h3>
        <small>{t('work.historyHelp')}</small>
        <WorkList items={entries} page={10}>
            {(item) => {
                const link = { kind: 'chat', id: item.session_id, message_id: item.message_id } as const;
                const shown = diff?.id === item.message_id && diff.revision === chatRevision(index, item.session_id);
                return <section key={item.message_id}>
                    <div className="work-row work-record">
                        <button className="work-main" onClick={() => openChat(link)} title={t('work.openSource')}>
                            <History size={15} />
                            <span className="work-row-text">
                                <bdi>{index.chats.get(item.session_id)?.title}</bdi>
                                <small>{when(recorded(item.created_at), t)} · {t('work.openSource')}</small>
                            </span>
                        </button>
                        <button className="work-secondary" disabled={busy} aria-expanded={shown}
                            onClick={() => shown ? setDiff(undefined) : void compare(item)}>
                            {t(shown ? 'work.hideChanges' : 'work.diff')}
                        </button>
                        <button title={t('work.saveExchange')} aria-label={t('work.saveExchange')} className="btn-icon"
                            onClick={() => navigate({ view: 'choose', link })}><FolderPlus size={16} /></button>
                    </div>
                    {shown && <div className="work-comparison" role="region" aria-label={t('work.diff')}>
                        <DiffCard data={diff.data} />
                    </div>}
                </section>;
            }}
        </WorkList>
    </div>;
}

export function Creations({ scope }: { scope?: Scope }) {
    const { query } = useDesk();
    const text = scope ? '' : query;
    return <CreationList key={scope?.id ?? text} scope={scope} query={text} />;
}

function CreationList({ scope, query }: { scope?: Scope; query: string }) {
    const t = useT();
    const results = useCreationResults(query, scope);
    return <div>
        {!scope && <div className="work-row work-section"><h2>{t('work.tab.creations')}</h2></div>}
        <p className="work-hint">{t('work.creationsHelp')}</p>
        <CreationRows results={results} scope={scope} query={query} />
    </div>;
}

/** Consumers are keyed by query and project so a new search starts with a clean cursor. */
export function useCreationResults(query: string, scope?: Scope) {
    const { index } = useDesk();
    const [items, setItems] = useState<WorkCreation[]>([]);
    const [cursor, setCursor] = useState<number | null>(null);
    const [next, setNext] = useState<number | null>(null);
    const [error, setError] = useState(false);
    const [bad, setBad] = useState(0);
    const [phase, setPhase] = useState<'first' | 'earlier' | null>('first');
    const [attempt, retry] = useState(0);
    const project = scope?.id ?? null;
    useEffect(() => {
        const controller = new AbortController();
        setPhase('first');
        setError(false);
        const timer = window.setTimeout(() => {
            const earlier = () => setPhase('earlier');
            nextCreationResults(cursor, controller.signal, query, project, earlier).then((page) => {
                if (controller.signal.aborted) return;
                setItems((rows) => cursor ? [...rows, ...page.items] : page.items);
                setNext(page.before);
                setBad((n) => (cursor ? n : 0) + page.unreadable);
            }).catch(() => { if (!controller.signal.aborted) setError(true); })
                .finally(() => { if (!controller.signal.aborted) setPhase(null); });
        }, query && !cursor ? 200 : 0);
        return () => { window.clearTimeout(timer); controller.abort(); };
    }, [cursor, attempt, project, query]);

    const lookup = useMemo(() => historyLookup(items), [items]);
    const rows = useMemo(() => groupCreations(items, index, scope), [items, index, scope]);
    return {
        rows, lookup, loading: phase !== null, earlier: phase === 'earlier', error, bad, next,
        more: () => setCursor(next), reload: () => retry(attempt + 1),
    };
}

export function CreationRows({ results, scope, query, compact }: {
    results: ReturnType<typeof useCreationResults>; scope?: Scope; query: string; compact?: boolean;
}) {
    const { index } = useDesk();
    const t = useT();
    const [open, setOpen] = useState<string>();
    const { rows, lookup, loading, error, bad, next, more, reload } = results;
    return <>
        {bad > 0 && <p role="alert">{t('work.partial')}</p>}
        {(rows.length > 0 || (!error && !loading)) && <WorkList items={rows} page={compact ? 4 : 36} key={scope ? 'project' : query}
            empty={next ? t('work.noRecent') : query && !scope ? undefined : t('work.noCreations')}>
            {(entries) => {
                const { key, path, created_at } = entries[0];
                const expanded = open === key;
                return <article className="work-file" key={key}>
                    <button type="button" className="work-main" aria-expanded={expanded}
                        onClick={() => setOpen(expanded ? undefined : key)}>
                        <span className="work-mini-print">
                            {topic(filename(path)) === 'conversation' ? <FileText size={22} /> : <WorkPrint name={topic(filename(path))} title={filename(path)} />}
                        </span>
                        <span className="work-row-text"><bdi>{workHit(visibleName(filename(path)), query)}</bdi>
                            <small><bdi>{workHit(folderOf(path), query)}</bdi> · {when(recorded(created_at), t)}</small>
                        </span>
                        {entries.length > 1 && <span className="work-caption"><History size={14} /> {entries.length}</span>}
                        <ChevronDown size={16} />
                    </button>
                    {expanded && <CreationDetails key={chatRevision(index, entries[0].session_id) + ':' + entries[0].message_id}
                        entries={entries} lookup={lookup} />}
                </article>;
            }}
        </WorkList>}
        {loading ? <p role="status">{results.earlier ? t('work.searchEarlier') : t('work.loading')}</p> : error ? (
            <div className="work-status" role="alert">
                <span>{t('work.problem.load')}</span>
                <button className="work-secondary" onClick={reload}>{t('work.reload')}</button>
            </div>
        ) : next && <button type="button" className="work-secondary work-more" onClick={more}>{t('work.older')}</button>}
    </>;
}
