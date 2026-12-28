// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId, useMemo, useRef, useState } from 'react';
import { ArrowUpRight, ChevronDown, FolderOpen } from 'lucide-react';
import { dateLocale, useT } from '../i18n/useT';
import { openFileInApp, openFileOrFolder } from '../services/api';
import { getOutputs } from '../services/sessionPanelApi';
import { visibleName } from '../utils/calendarApproval.core';
import { requestErrorParam } from '../utils/requestErrors';
import { sameFile } from '../utils/windowsPaths';
import { WorkPrint } from './WorkPrint';
import { duplicateFolders, filePrint, folderOf } from './workModel';
import './SavedFiles.css';

// Text has its own document pane. Pictures and sound have their own players.
const OFFICE = /\.(?:pdf|docx|xlsx|pptx|odt|ods|odp|rtf|csv|tsv)$/i;

function SavedFile({ session, path, folder = folderOf(path) }: { session: string; path: string; folder?: string }) {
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
                ? outputs.items.find(row => row.path && sameFile(row.path, path)) : undefined;
            const observed = item?.observed_only ? JSON.stringify([item.id, item.created_at]) : undefined;
            setReplacement(undefined);
            if (!item?.path || item.state !== 'present' || item.change === 'deleted') {
                setError(t(item?.state === 'undone' ? 'work.undone' : 'work.gone'));
            } else if (reveal ? !item.revealable : !item.openable) {
                setError(t('work.unavailable'));
            } else if (reveal) {
                await openFileOrFolder(item.path, true, session);
            } else if (observed && (action !== 'confirm' || observed !== replacement)) {
                // A double-click on the original cannot confirm a replacement.
                setReplacement(observed);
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
    const message = busy ? t('work.state.checking') : error || (replacement && t('out.observed'));
    return <div className="saved-sheet">
        <div className="saved-sheet-actions">
            <button type="button" className="saved-sheet-open" title={label} ref={primary}
                aria-label={t('work.openFile') + ' · ' + label} aria-disabled={busy} aria-describedby={message ? note : undefined}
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
                aria-label={t('work.folder') + ' · ' + label} aria-disabled={busy}
                onClick={e => void open(e.currentTarget, 'folder')}>
                <FolderOpen size={17} />
            </button>
        </div>
        {message && <small dir="auto" role="status" id={note}>{message}</small>}
        {replacement && <button type="button" className="saved-sheet-confirm" aria-disabled={busy}
            aria-describedby={note} onClick={e => void open(e.currentTarget, 'confirm')}>
            {t('work.openFile')} <ArrowUpRight size={14} aria-hidden="true" />
        </button>}
    </div>;
}

/** One footprint per answer. The first file and the order stay put when opened. */
export function SavedFiles({ session, files }: { session: string; files: readonly string[] }) {
    const t = useT();
    const [expanded, setExpanded] = useState(false);
    const more = useRef<HTMLButtonElement>(null);
    const paths = useMemo(() => files.filter(path => OFFICE.test(path)), [files]);
    const folders = useMemo(() => paths.length > 1 ? duplicateFolders(paths.map(path => ({
        id: path, filepath: path, filename: path.split(/[\\/]/).pop()!,
    }))) : null, [paths]);
    if (!paths.length) return null;
    const [first, ...rest] = paths;
    return <div className="saved-files" data-stack={rest.length > 0 && !expanded} onKeyDown={event => {
        if (expanded && event.key === 'Escape') {
            event.stopPropagation();
            setExpanded(false);
            more.current?.focus();
        }
    }}>
        <SavedFile key={first} session={session} path={first} folder={folders?.get(first)} />
        {rest.length > 0 && <button type="button" ref={more} className="saved-sheet-count"
            aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            {t.plural('work.fileCount', paths.length, { n: paths.length.toLocaleString(dateLocale(t)) })}
            <ChevronDown size={14} />
        </button>}
        {expanded && rest.map(path => <SavedFile key={path} session={session} path={path} folder={folders?.get(path)} />)}
    </div>;
}
