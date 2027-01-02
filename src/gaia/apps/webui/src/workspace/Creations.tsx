// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName, visibleText } from '../utils/calendarApproval.core';
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { scrollBehavior } from '../utils/motion';
import { sameFile } from '../utils/windowsPaths';
import { ArrowUpRight, ChevronDown, FileClock, FileText, Folder, FolderOpen, FolderPlus, History, Search } from 'lucide-react';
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
import { Blank } from './ProjectStart';
import { FileStack, WorkList, matchTerms, when, workHit } from './WorkParts';
import { chatRevision, duplicateFolders, fileGroup, filePrint, folderOf, type Sources } from './workModel';
import { WorkPrint } from './WorkPrint';
import { creationLines, CreationSeries } from './CreationSeries';

interface Scope { id: string; wholeChats: string[]; exchanges: WorkLink[] }
const filename = (path: string) => path.split(/[\\/]/).pop() || path;
const recorded = (time: string) => time.includes('T') ? time : time.replace(' ', 'T') + 'Z';
const revisionId = (item: WorkCreation) => 'revision:' + item.session_id + ':' + item.message_id;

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

/** Distinguish the files that are actually visible, after grouping revisions
 * and filtering by project and chat. A relative path can recur across chats. */
export function creationLabels(rows: WorkCreation[][], index: Sources, query: string) {
    const files = rows.map(([item]) => ({ id: item.key, filename: filename(item.path), filepath: item.path }));
    const folders = duplicateFolders(files);
    const group = fileGroup(files, folders);
    const matches = matchTerms(query);
    const repeated = new Set<string>();
    const seen = new Set<string>();
    const labels = files.map(({ id, filename: name, filepath }, i) => {
        const folder = folders.get(id) ?? folderOf(filepath);
        const signature = (folder + '/' + name).toLowerCase();
        if (seen.has(signature)) repeated.add(signature);
        seen.add(signature);
        // A search can match an ancestor above the usual short folder.
        const path = matches(folder, name) || !matches(filepath) ? folder
            : visibleName(filepath.slice(0, -name.length).split(/[\\/]/).filter(Boolean).join(' / '));
        const chat = rows[i][0].session_id;
        return { signature, path, chat, titleHit: !matches(filepath) };
    });
    const names = labels.map(({ signature, path, chat, titleHit }) => {
        if (!repeated.has(signature) && !titleHit && path) return path;
        const title = index.chats.get(chat)?.title;
        const tag = index.repeatedTitles.has(chat) ? '#' + chat.slice(-6) : '';
        return [title && visibleName(title), tag, path].filter(Boolean).join(' · ');
    });
    if (!group) return { group, folders: names };
    // Keep Board / Q3 with the deck, leaving the department on each row.
    const parts = names.map(name => name.split(' / '));
    const shared: string[] = [];
    while (parts.every(p => p.length > 1 && p[p.length - 1] === parts[0][parts[0].length - 1])) {
        shared.unshift(parts[0][parts[0].length - 1]);
        for (const p of parts) p.pop();
    }
    const stamp = rows[0][0].created_at;
    return {
        group: { ...group, shared: shared.join(' / ') }, folders: parts.map(p => p.join(' / ')),
        commonTime: rows.every(([entry]) => entry.created_at === stamp) ? stamp : undefined,
    };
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

function CreationDetails({ entries, lookup, pages }: { entries: WorkCreation[]; lookup: Lookup; pages: number }) {
    const { index, openChat, navigate, remember } = useDesk();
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
    const target = output?.target ?? path;
    const showFile = () => run(async () => {
        const file = await api.previewFile(target, 35, session_id);
        const text = file.is_text ? file.preview_lines.join('\n') : '';
        const partial = text.length > 12000 || (file.is_text && file.total_lines != null && file.total_lines > file.preview_lines.length);
        setPreview(file.is_text ? visibleText(text.slice(0, 12000), true) + (partial ? '\n…' : '') || t('work.blank')
            : [file.size_display, file.extension, t('work.noPreview')].join(' · '));
    });
    const compare = (entry: WorkCreation) => run(async () => {
        setDiff(undefined);
        const version = chatRevision(index, entry.session_id);
        const turn = await lookup.turn(entry, version);
        const file = turn && (await api.getTurnDiff(entry.session_id, turn.id)).files
            .find(f => sameFile(f.path, turn.path));
        setDiff({ id: entry.message_id, revision: version, data: recordedDiff(file, t) });
    });
    const live = output && output.state === 'present' && output.change !== 'deleted';
    const notice = useId();
    const observed = live && output.observed_only ? notice : undefined;
    const shownPath = visibleName(path);
    const name = filename(shownPath);
    return <div className="work-file-detail">
        <p className="work-path" dir="ltr">{shownPath.slice(0, -name.length)}<span>{name}</span></p>
        {fileError && <p role="alert" className="work-hint">{fileError}</p>}
        {error && <p role="alert" className="work-hint">{error}</p>}
        {output === undefined && !fileError && <p role="status">{t('work.state.checking')}</p>}
        {busy && <p role="status">{t('work.loading')}</p>}
        {output !== undefined && !live && <p role="status">{t(output?.state === 'undone' ? 'work.undone' : 'work.gone')}</p>}
        {observed && <p id={observed} role="status" className="work-file-note">
            <FileClock size={16} aria-hidden="true" />
            <span>{t('out.observed')}</span>
        </p>}
        {live && <div className="work-actions">
            {output.revealable && <button type="button" className="work-secondary" disabled={busy} aria-expanded={!!preview}
                aria-describedby={observed}
                onClick={() => preview ? setPreview(undefined) : void showFile()}>
                <Search size={14} />{t(preview ? 'fileBrowser.closePreview' : 'work.preview')}
            </button>}
            {output.openable && <button type="button" className="work-secondary" disabled={busy}
                aria-describedby={observed}
                onClick={() => void run(() => api.openFileInApp(target, session_id))}>
                <ArrowUpRight size={14} />{t('work.openFile')}
            </button>}
            {output.revealable && <button type="button" className="work-secondary" disabled={busy}
                onClick={() => void run(() => api.openFileOrFolder(target, true, session_id))}>
                <FolderOpen size={14} />{t('work.folder')}
            </button>}
        </div>}
        {preview && <pre className="work-preview" dir="auto">{preview}</pre>}
        <h3>{t('work.history')}</h3>
        <small>{t('work.historyHelp')}</small>
        <WorkList items={entries} page={10} rowId={revisionId}>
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
                            data-work-action="save" onClick={() => {
                                remember({ id: revisionId(item), action: 'save',
                                    creation: { key: item.key, messageId: item.message_id, pages } });
                                navigate({ view: 'choose', link });
                            }}><FolderPlus size={16} /></button>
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
        {results.rows.length > 0 && <p className="work-hint">{t('work.creationsHelp')}</p>}
        <div className={results.stack ? 'work-found' : undefined}>
            {results.stack}
            <div><CreationRows results={results} scope={scope} query={query} /></div>
        </div>
    </div>;
}

/** Consumers are keyed by query and project so a new search starts with a clean cursor. */
export function useCreationResults(query: string, scope?: Scope) {
    const { index, returnTo, finishReturn } = useDesk();
    const t = useT();
    const [items, setItems] = useState<WorkCreation[]>([]);
    const [pages, setPages] = useState(0);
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
                setPages(n => n + 1);
                setBad((n) => (cursor ? n : 0) + page.unreadable);
            }).catch(() => { if (!controller.signal.aborted) setError(true); })
                .finally(() => { if (!controller.signal.aborted) setPhase(null); });
        }, query && !cursor ? 200 : 0);
        return () => { window.clearTimeout(timer); controller.abort(); };
    }, [cursor, attempt, project, query]);

    const lookup = useMemo(() => historyLookup(items), [items]);
    const rows = useMemo(() => groupCreations(items, index, scope), [items, index, scope]);
    const { folders, group, commonTime } = useMemo(() => creationLabels(rows, index, query), [rows, index, query]);
    // Recheck the saved revision. The cursor is exclusive and descends by
    // message ID. Allow one extra page for work added in another window.
    const restore = returnTo?.creation;
    const row = restore ? rows.findIndex(entries => entries[0].key === restore.key &&
        entries.some(item => revisionId(item) === returnTo.id)) : -1;
    const earlier = !!restore && row < 0 && !error && next !== null &&
        next > restore.messageId && pages <= restore.pages;
    useLayoutEffect(() => {
        if (!restore || phase) return;
        if (earlier) {
            setPhase('earlier');
            setCursor(next);
        } else finishReturn();
    }, [restore, earlier, phase, next, finishReturn]);
    return {
        pages, folders, row, commonTime, restoring: !!restore && (!!phase || earlier),
        stack: group && <FileStack group={group} count={next || bad ? undefined : rows.length}
            date={commonTime && when(recorded(commonTime), t, true)} />,
        rows, lookup, loading: phase !== null, earlier: phase === 'earlier', error, bad, next,
        more: () => setCursor(next), reload: () => retry(attempt + 1),
    };
}

export function CreationRows({ results, scope, query, compact }: {
    results: ReturnType<typeof useCreationResults>; scope?: Scope; query: string; compact?: boolean;
}) {
    const { index } = useDesk();
    const t = useT();
    const [open, setOpen] = useState<string | { series: string }>();
    const opener = useRef<HTMLButtonElement>(null);
    const { rows, lookup, loading, error, bad, next, more, reload, folders, row, pages, stack, restoring } = results;
    const returned = row < 0 ? undefined : rows[row][0].key;
    const fold = !query && !compact && !stack;
    const lines = useMemo(() => creationLines(rows, fold), [rows, fold]);
    const initial = row < 0 ? 0 : lines.findIndex(({ start, series }) =>
        row >= start && row < start + (series?.files.length ?? 1));
    const active = returned ?? open;
    useLayoutEffect(() => { if (returned) setOpen(returned); }, [returned]);
    useLayoutEffect(() => {
        // Reveal the first record when the fold opens near the bottom.
        // Back has its own, more precise target inside the file history.
        const button = opener.current;
        opener.current = null;
        if (open && button) {
            const strip = button.closest('.work-numbers');
            if (strip && strip.scrollWidth > strip.clientWidth) {
                button.scrollIntoView({ block: 'start', inline: 'center', behavior: 'instant' });
            } else {
                const file = button.closest('.work-file');
                const body = button.closest('.work-body');
                const fits = file && body && file.clientHeight <= body.clientHeight;
                (fits ? file : button).scrollIntoView?.({ block: 'nearest', behavior: scrollBehavior() });
            }
        }
    }, [open]);
    return <>
        {bad > 0 && <p role="alert">{t('work.partial')}</p>}
        {!restoring && (rows.length > 0 || (!error && !loading)) && <WorkList items={lines} initialRow={initial}
            page={compact ? stack ? 8 : 4 : 36} key={scope ? 'project' : query}
            empty={next ? t('work.noRecent') : query && !scope ? undefined : scope ? t('work.noCreations') : <Blank print="product" start>{t('work.noCreations')}</Blank>}>
            {({ start: i, series }) => {
                const entries = rows[i];
                const { key, path, created_at } = entries[0];
                const expanded = active === key;
                const name = visibleName(filename(path));
                const print = filePrint({ filename: name, filepath: path });
                const date = !results.commonTime && when(recorded(created_at), t, true);
                if (series) {
                    const selected = series.files.find(f => f.key === active);
                    const unfolded = !!selected || (typeof active === 'object' && active.series === key);
                    return <article className="work-file" key={key}>
                        <CreationSeries series={series} path={path} folder={folders[i]} date={date}
                            expanded={unfolded} selected={selected?.key}
                            toggle={event => {
                                opener.current = event.currentTarget;
                                setOpen(unfolded ? undefined : { series: key });
                            }}
                            pick={(id, button) => {
                                opener.current = button;
                                setOpen(selected?.key === id ? { series: key } : id);
                            }} />
                        {selected && <CreationDetails key={selected.key + ':' + chatRevision(index, entries[0].session_id)}
                            entries={rows[selected.row]} lookup={lookup} pages={pages} />}
                    </article>;
                }
                return <article className="work-file" key={key}>
                    <button type="button" className="work-main" aria-expanded={expanded} title={visibleName(path)}
                        onClick={event => {
                            opener.current = event.currentTarget;
                            setOpen(expanded ? undefined : key);
                        }}>
                        {stack ? <>
                            <Folder className="work-folder-icon" size={17} />
                            <span className="work-folder-name">
                                <span className="visually-hidden">{name} </span>
                                <bdi>{workHit(folders[i], query)}</bdi>
                                {date && <small>{date}</small>}
                            </span>
                            {date && <small>{date}</small>}
                        </> : <>
                            <span className="work-mini-print">
                                {print === 'conversation' ? <FileText size={22} /> : <WorkPrint name={print} title={name} />}
                            </span>
                            <span className="work-row-text"><bdi>{workHit(name, query)}</bdi>
                                <small><bdi>{workHit(folders[i], query)}</bdi> · {date}</small>
                            </span>
                        </>}
                        {entries.length > 1 && <span className="work-caption" role="img" aria-label={t('work.history') + ' · ' + entries.length}>
                            <History size={14} /> {entries.length}
                        </span>}
                        <ChevronDown size={16} />
                    </button>
                    {expanded && <CreationDetails key={chatRevision(index, entries[0].session_id) + ':' + entries[0].message_id}
                        entries={entries} lookup={lookup} pages={pages} />}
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
