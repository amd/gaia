// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { ArrowUpRight, ChevronDown, ChevronLeft, ChevronRight, FileClock, FolderOpen } from 'lucide-react';
import { dateLocale, useT } from '../i18n/useT';
import { openFileInApp, openFileOrFolder } from '../services/api';
import { getOutputs } from '../services/sessionPanelApi';
import type { TurnChanges } from '../types/changes';
import { visibleName } from '../utils/calendarApproval.core';
import { foldText } from '../utils/chatSearch';
import { requestErrorParam } from '../utils/requestErrors';
import { fileKey, sameFile } from '../utils/windowsPaths';
import { WorkPrint } from './WorkPrint';
import { duplicateFolders, filePrint, folderOf } from './workModel';
import './SavedFiles.css';

// Text has its own document pane. Pictures and sound have their own players.
const OFFICE = /\.(?:pdf|docx|xlsx|pptx|odt|ods|odp|rtf|csv|tsv)$/i;

interface Sheet { path: string; observed: boolean }

/** The change list is shared with Undo. Directory observations stay local to
 * this answer, never promoted to a confirmed write or a permanent Creation. */
function sheets(files: readonly string[], turn?: TurnChanges | null): Sheet[] {
    const rows = new Map<string, Sheet>();
    const add = (path: string, observed = false) => {
        if (!OFFICE.test(path)) return;
        const key = fileKey(turn?.aliases?.[path] ?? path);
        if (!rows.has(key)) rows.set(key, { path, observed });
    };
    for (const path of files) add(path);
    if (turn?.finished_at) {
        const deleted = new Set<string>();
        for (const file of turn.files) {
            if (file.change === 'deleted') deleted.add(fileKey(file.path));
            else if (file.tool === 'bash_execute' || file.tool === 'run_command' || file.tool === 'run_shell_command') add(file.path);
        }
        for (const work of turn.untracked) {
            if (work.kind !== 'shell') continue;
            for (const path of work.paths ?? []) {
                if (!deleted.has(fileKey(path))) add(path, true);
            }
        }
    }
    return [...rows.values()];
}

interface SheetProps extends Sheet {
    session: string;
    folder?: string;
    groupNote?: string;
    selected: boolean;
    select: (path: string) => void;
}

function SavedFile({ session, path, observed, folder = folderOf(path), groupNote, selected, select }: SheetProps) {
    const t = useT();
    const note = useId();
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [replacement, setReplacement] = useState<string>();
    const primary = useRef<HTMLButtonElement>(null);
    const label = visibleName(path);
    const name = label.split(/[\\/]/).pop()!;
    const illustration = filePrint({ filename: name, filepath: path });

    async function open(button: HTMLButtonElement, action: 'open' | 'folder' | 'confirm') {
        if (busy) return;
        select(path);
        if (action === 'confirm' && document.activeElement === button) primary.current?.focus();
        setBusy(true);
        setError('');
        const reveal = action === 'folder';
        try {
            // A summary survives Undo and external edits. Check the current file
            // only on a deliberate action, never as the user scrolls a thread.
            const outputs = await getOutputs(session);
            if (!button.isConnected) return;
            const item = outputs.session_id === session
                ? outputs.items.find(row => row.path && (sameFile(row.path, path)
                    || row.aliases?.some(alias => sameFile(alias, path)))) : undefined;
            const check = item && (observed || item.observed_only)
                ? JSON.stringify([item.id, item.created_at, item.path]) : undefined;
            setReplacement(undefined);
            if (!item?.path || item.state !== 'present' || item.change === 'deleted') {
                setError(t(item?.state === 'undone' ? 'work.undone' : 'work.gone'));
            } else if (reveal ? !item.revealable : !item.openable) {
                setError(t('work.unavailable'));
            } else if (reveal) {
                await openFileOrFolder(item.path, true, session);
            } else if (check && (action !== 'confirm' || check !== replacement)) {
                // A double-click on the original cannot confirm a replacement.
                setReplacement(check);
            } else {
                await openFileInApp(item.path, session);
            }
        } catch (err) {
            setReplacement(undefined);
            setError(t('sp.couldntOpen', { name, error: requestErrorParam(err) }));
        } finally {
            setBusy(false);
        }
    }
    const confirming = selected && replacement;
    const message = busy ? t('work.state.checking') : error || ((confirming || (observed && !groupNote)) && t('out.observed'));
    return <div className="saved-sheet">
        <div className="saved-sheet-actions">
            <button type="button" className="saved-sheet-open" title={label} ref={primary}
                aria-label={t('work.openFile') + ' · ' + label} aria-disabled={busy} aria-describedby={message ? note : groupNote}
                onClick={e => void open(e.currentTarget, 'open')}>
                <span className="saved-sheet-print" data-kind={illustration} aria-hidden="true">
                    <WorkPrint name={illustration} title={name} />
                </span>
                <span className="saved-sheet-name">
                    <bdi>{name}</bdi>
                    {folder && <small dir="auto">{folder}</small>}
                </span>
                <span className="saved-sheet-verb">{t('sp.open')}<ArrowUpRight size={15} /></span>
            </button>
            <button type="button" className="saved-sheet-folder" title={t('work.folder')}
                aria-label={t('work.folder') + ' · ' + label} aria-disabled={busy} aria-describedby={groupNote}
                onClick={e => void open(e.currentTarget, 'folder')}>
                <FolderOpen size={17} />
            </button>
        </div>
        {message && <small dir="auto" role="status" id={note}>{message}</small>}
        {confirming && <button type="button" className="saved-sheet-confirm" aria-disabled={busy}
            aria-describedby={note} onClick={e => void open(e.currentTarget, 'confirm')}>
            {t('work.openFile')} <ArrowUpRight size={14} aria-hidden="true" />
        </button>}
    </div>;
}

/** Keep the top sheet still. Only mount one page of a large export. */
const PAGE = 8;

function SheetPages({ rows, show, reset }: {
    rows: Sheet[]; show: (page: Sheet[]) => ReactNode; reset: () => void;
}) {
    const t = useT();
    const [query, setQuery] = useState('');
    const [offset, setOffset] = useState(0);
    const filter = query.trim();
    const filtered = useMemo(() => {
        if (!filter) return rows;
        const terms = foldText(filter).split(/\s+/);
        return rows.filter(row => {
            const path = foldText(row.path);
            return terms.every(term => path.includes(term));
        });
    }, [rows, filter]);
    const start = Math.max(0, Math.min(offset, Math.floor((filtered.length - 1) / PAGE) * PAGE));
    const page = filtered.slice(start, start + PAGE);
    const go = (value: number) => { reset(); setOffset(value); };
    const n = (value: number) => value.toLocaleString(dateLocale(t));
    // Without a filter the first file is still in view above this list.
    const lead = filter ? 0 : 1;
    return <>
        <div className="saved-file-search">
            <input type="search" dir="auto" aria-label={t('work.findAnotherFile')} placeholder={t('work.findAnotherFile')}
                value={query} onChange={e => { setQuery(e.target.value); go(0); }} />
            <div className="saved-file-pages">
                {filtered.length <= PAGE ? (
                    <span role="status">{t.plural('work.fileCount', filtered.length, { n: n(filtered.length) })}</span>
                ) : <>
                    <button type="button" aria-label={t('work.prev')} title={t('work.prev')} aria-disabled={!start}
                        onClick={() => { if (start) go(start - PAGE); }}><ChevronLeft size={16} /></button>
                    <span role="status" dir="ltr">{n(lead + start + 1)}–{n(lead + start + page.length)} / {n(lead + filtered.length)}</span>
                    <button type="button" aria-label={t('work.next')} title={t('work.next')}
                        aria-disabled={start + PAGE >= filtered.length}
                        onClick={() => { if (start + PAGE < filtered.length) go(start + PAGE); }}><ChevronRight size={16} /></button>
                </>}
            </div>
        </div>
        {show(page)}
    </>;
}

/** One footprint per answer. The first file and the order stay put when opened. */
export function SavedFiles({ session, files, turn }: {
    session: string; files: readonly string[]; turn?: TurnChanges | null;
}) {
    const t = useT();
    const [expanded, setExpanded] = useState(false);
    const [selected, select] = useState<string>();
    const groupNote = useId();
    const more = useRef<HTMLButtonElement>(null);
    const paths = useMemo(() => sheets(files, turn?.session_id === session ? turn : null), [files, session, turn]);
    const folders = useMemo(() => paths.length > 1 ? duplicateFolders(paths.map(({ path }) => ({
        id: path, filepath: path, filename: path.split(/[\\/]/).pop()!,
    }))) : null, [paths]);
    const rest = useMemo(() => paths.slice(1), [paths]);
    if (!paths.length) return null;
    const first = paths[0];
    // Observations always follow confirmed files. Give the group one note,
    // then repeat it locally only when confirming one particular file.
    const boundary = paths.findIndex(row => row.observed);
    const grouped = boundary >= 0 && paths.length - boundary > 1;
    const header = grouped && <small className="saved-group-note" id={groupNote}>
        <FileClock size={16} aria-hidden="true" />{t('out.observedMany')}
    </small>;
    const sheet = (row: Sheet) => <SavedFile key={row.path} session={session} {...row}
        folder={folders?.get(row.path)} groupNote={grouped && row.observed ? groupNote : undefined}
        selected={selected === row.path} select={select} />;
    const show = (page: Sheet[]) => {
        const observed = !first.observed && grouped ? page.find(row => row.observed) : undefined;
        return page.map(row => row === observed
            ? <Fragment key={row.path}>{header}{sheet(row)}</Fragment> : sheet(row));
    };
    return <div className="saved-files" data-stack={rest.length > 0 && !expanded} onKeyDown={event => {
        if (expanded && event.key === 'Escape') {
            event.stopPropagation();
            select(undefined);
            setExpanded(false);
            more.current?.focus();
        }
    }}>
        {first.observed && header}
        {sheet(first)}
        {rest.length > 0 && <button type="button" ref={more} className="saved-sheet-count"
            aria-expanded={expanded} onClick={() => { select(undefined); setExpanded(!expanded); }}>
            {t.plural('work.fileCount', paths.length, { n: paths.length.toLocaleString(dateLocale(t)) })}
            <ChevronDown size={14} />
        </button>}
        {expanded && (rest.length > PAGE
            ? <SheetPages rows={rest} show={show} reset={() => select(undefined)} /> : show(rest))}
    </div>;
}
