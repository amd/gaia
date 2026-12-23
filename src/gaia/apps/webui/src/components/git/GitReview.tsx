// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Review a repository's changes: uncommitted work, or the whole branch against
 * its base. A file list jumps to each file, diffs load as they open, and a
 * note left on any line is sent back to GAIA as one message.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronRight, Loader2, MessageSquare, MessageSquarePlus, Send, X } from 'lucide-react';
import * as gitApi from '../../services/gitApi';
import { requestErrorText } from '../../utils/requestErrors';
import { expectShape } from '../../utils/responseShape';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useT } from '../../i18n/useT';
import { refreshGit } from '../../stores/gitStore';
import { visibleName } from '../CalendarApproval';
import { RadioGroup } from '../RadioGroup';
import { DiffLines, lineKey, parseUnified, type DiffLine } from '../render/DiffLines';
import { askGaia, CHANGE_NAME, DiffStat, FileGlyph, PathLabel, useSingleFlight } from './gitShared';
import type { DiffScope, GitFile, GitFileDiff, GitRepoStatus } from '../../types/git';

/** Nothing hovers on a touch screen, so its lines show their comment button. */
const TOUCH = window.matchMedia?.('(hover: none)') ?? { matches: false };

/** Files opened without being asked for; the rest open on a click. */
const AUTO_OPEN = 8;

interface Note { path: string; line: DiffLine; text: string }

type FileNotes = Record<string, Note>;

/** The notes once hunk *gone* is back as committed: later ones shift with their lines, its own go with it. */
export function notesAfterDiscard(notes: FileNotes, unified: string, gone: number): FileNotes {
    const hunkOf = new Map<string, number>();
    let at = -1;
    let shift = 0;
    for (const line of parseUnified(unified, true)) {
        if (line.kind === 'hunk') {
            at = line.hunk ?? at;
            continue;
        }
        hunkOf.set(lineKey(line), at);
        if (at === gone) shift += line.kind === 'added' ? 1 : line.kind === 'removed' ? -1 : 0;
    }
    const kept: FileNotes = {};
    for (const [key, note] of Object.entries(notes)) {
        const hunk = hunkOf.get(key) ?? -1;
        if (hunk === gone) continue;
        const line = hunk > gone && note.line.newNo != null ? { ...note.line, newNo: note.line.newNo - shift } : note.line;
        kept[lineKey(line)] = { ...note, line };
    }
    return kept;
}

/** The notes on a file read again: each on its own line where that still exists, else on the nearest one, its code still quoted. */
export function notesOnNewDiff(notes: FileNotes, unified: string): FileNotes {
    const lines = parseUnified(unified, true).filter((l) => l.oldNo != null || l.newNo != null);
    const no = (l: DiffLine) => l.newNo ?? l.oldNo ?? 0;
    const moved: FileNotes = {};
    for (const [key, note] of Object.entries(notes)) {
        const nearest = (from: DiffLine[]) => from
            .filter((l) => !moved[lineKey(l)])
            .sort((a, b) => Math.abs(no(a) - no(note.line)) - Math.abs(no(b) - no(note.line)))[0];
        const to = nearest(lines.filter((l) => l.kind === note.line.kind && l.text === note.line.text)) ?? nearest(lines);
        if (to) moved[lineKey(to)] = { ...note, line: { ...to, text: note.line.text } };
        else moved[key] = note;
    }
    return moved;
}

type Loaded = { diff: GitFileDiff } | { error: string } | 'loading';

/** The review as one message GAIA can act on: each note with its file, line and code, under the changes it is about. */
export function reviewMessage(repo: GitRepoStatus, byScope: Partial<Record<DiffScope, Note[]>>): string {
    const what: Record<DiffScope, string> = { working: 'my uncommitted changes', branch: `the changes on branch ${repo.branch}` };
    const parts = (['working', 'branch'] as const).filter((scope) => byScope[scope]?.length);
    let n = 0;
    const list = (scope: DiffScope) => (byScope[scope] ?? []).map((note) => {
        const where = note.line.newNo != null ? `line ${note.line.newNo}` : `removed line ${note.line.oldNo}`;
        return `${++n}. \`${note.path}\` ${where}\n   > ${note.line.text.trim() || '(blank line)'}\n   ${note.text.replace(/\n/g, '\n   ')}`;
    }).join('\n\n');
    const body = parts.length === 1 ? list(parts[0]) : parts.map((scope) => `On ${what[scope]}:\n\n${list(scope)}`).join('\n\n');
    return `I reviewed ${parts.map((scope) => what[scope]).join(' and ')} in ${repo.name}. Please address these comments:\n\n${body}`;
}

interface GitReviewProps {
    sessionId: string;
    repo: GitRepoStatus;
    /** GAIA is replying; a review can be read but not sent yet. */
    busy: boolean;
    initialPath?: string;
    initialScope?: DiffScope;
    onClose: () => void;
}

export function GitReview({ sessionId, repo, busy, initialPath, initialScope = 'working', onClose }: GitReviewProps) {
    const t = useT();
    const [scope, setScope] = useState<DiffScope>(initialScope);
    const [files, setFiles] = useState<GitFile[] | null>(scope === 'working' ? repo.files : null);
    const [more, setMore] = useState(repo.more);
    const [listError, setListError] = useState<string | null>(null);
    const [open, setOpen] = useState<Record<string, boolean>>({});
    const [loaded, setLoaded] = useState<Record<string, Loaded>>({});
    const [notes, setNotes] = useState<Record<string, FileNotes>>({});
    /** Comments still being typed, by file: counted and sent like saved ones, so none is lost. */
    const [drafts, setDrafts] = useState<Record<string, Note>>({});
    const shownScope = useRef(scope);
    shownScope.current = scope;
    const dialogRef = useRef<HTMLDivElement>(null);
    const bodyRef = useRef<HTMLDivElement>(null);
    const closeRef = useRef<() => void>(onClose);
    useEscapeToClose(true, () => closeRef.current());
    useFocusTrap(dialogRef, true);
    useDialogFocus(dialogRef, true);

    const loadFile = useCallback((file: GitFile, forScope: DiffScope) => {
        const key = `${forScope}\n${file.path}`;
        setLoaded((s) => (s[key] ? s : { ...s, [key]: 'loading' }));
        Promise.resolve()
            .then(() => gitApi.getGitFileDiff(sessionId, repo.root, forScope, file.path, file.old_path))
            .then((res) => {
                const diff = expectShape(res, (r) => typeof r.unified === 'string', 'file diff');
                setLoaded((s) => ({ ...s, [key]: { diff } }));
            })
            .catch((err) => setLoaded((s) => ({ ...s, [key]: { error: requestErrorText(err) } })));
    }, [repo.root, sessionId]);

    /** Read one uncommitted file again: its lines, counts and notes change together. */
    const rereadFile = async (file: GitFile, move: (notes: FileNotes, unified: string | null) => FileNotes) => {
        const key = `working\n${file.path}`;
        let diff: GitFileDiff | null = null;
        let next: Loaded;
        try {
            diff = expectShape(await gitApi.getGitFileDiff(sessionId, repo.root, 'working', file.path, file.old_path), (r) => typeof r.unified === 'string', 'file diff');
            next = { diff };
        } catch (err) {
            next = { error: requestErrorText(err) };
        }
        setLoaded((s) => ({ ...s, [key]: next }));
        setNotes((all) => (all[key] ? { ...all, [key]: move(all[key], diff?.unified ?? null) } : all));
        if (!diff || diff.binary || diff.truncated || shownScope.current !== 'working') return;
        const lines = parseUnified(diff.unified);
        const count = (kind: DiffLine['kind']) => lines.filter((l) => l.kind === kind).length;
        setFiles((list) => list?.map((f) => (f.path === file.path ? { ...f, additions: count('added'), deletions: count('removed') } : f)) ?? list);
    };

    // Read the list for this scope, then open the first few files.
    useEffect(() => {
        let live = true;
        setListError(null);
        const show = (list: GitFile[]) => {
            if (!live) return;
            setFiles(list);
            const first = list.slice(0, AUTO_OPEN);
            const asked = initialPath ? list.find((f) => f.path === initialPath) : undefined;
            const opening = asked && !first.includes(asked) ? [...first, asked] : first;
            setOpen(Object.fromEntries(opening.map((f) => [f.path, true])));
            opening.forEach((f) => loadFile(f, scope));
        };
        if (scope === 'working') {
            setMore(repo.more);
            show(repo.files);
        } else {
            setFiles(null);
            Promise.resolve()
                .then(() => gitApi.getGitDiffFiles(sessionId, repo.root, scope))
                .then((res) => {
                    const list = expectShape(res, (r) => Array.isArray(r.files), 'changed files');
                    if (live) setMore(list.more);
                    show(list.files);
                })
                .catch((err) => { if (live) { setListError(requestErrorText(err)); setFiles([]); } });
        }
        return () => { live = false; };
        // The list is read once per scope; a status refresh behind the dialog must not reset what is open.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [scope, sessionId, repo.root]);

    useEffect(() => {
        if (!initialPath || !files) return;
        bodyRef.current?.querySelector(`[data-path="${CSS.escape(initialPath)}"]`)?.scrollIntoView?.({ block: 'start' });
    }, [initialPath, files]);

    const toggle = (file: GitFile) => {
        const next = !open[file.path];
        setOpen((o) => ({ ...o, [file.path]: next }));
        if (next && !loaded[`${scope}\n${file.path}`]) loadFile(file, scope);
    };

    const jump = (file: GitFile) => {
        if (!open[file.path]) toggle(file);
        bodyRef.current?.querySelector(`[data-path="${CSS.escape(file.path)}"]`)?.scrollIntoView?.({ block: 'start' });
    };

    // A line number means something different against another base, so each scope keeps its own notes.
    const noteKey = (path: string) => `${scope}\n${path}`;
    const setNote = (filePath: string, line: DiffLine, text: string | null) => {
        const path = noteKey(filePath);
        setNotes((all) => {
            const forFile = { ...(all[path] ?? {}) };
            if (text) forFile[lineKey(line)] = { path: filePath, line, text };
            else delete forFile[lineKey(line)];
            return { ...all, [path]: forFile };
        });
    };

    const setDraft = (filePath: string, draft: { line: DiffLine; text: string } | null) => {
        const path = noteKey(filePath);
        setDrafts((all) => {
            const next = { ...all };
            if (draft?.text.trim()) next[path] = { path: filePath, line: draft.line, text: draft.text.trim() };
            else delete next[path];
            return next;
        });
    };
    const written = useMemo(() => {
        const all = { ...notes };
        for (const [path, draft] of Object.entries(drafts)) all[path] = { ...all[path], [lineKey(draft.line)]: draft };
        return all;
    }, [notes, drafts]);

    /** A file's hunks as the server splits them: each from its `@@` line to the next. */
    const hunksOf = (unified: string): string[] => {
        const lines = unified.split('\n');
        const first = lines.findIndex((l) => l.startsWith('@@'));
        if (first === -1) return [];
        const hunks: string[][] = [];
        for (const line of lines.slice(first)) {
            if (line.startsWith('@@')) hunks.push([]);
            hunks[hunks.length - 1].push(line);
        }
        return hunks.map((h) => h.join('\n'));
    };
    const discardHunk = async (file: GitFile, unified: string, hunk: number) => {
        let left: number;
        try {
            left = (await gitApi.discardHunk(sessionId, repo.root, file.path, hunk, hunksOf(unified)[hunk] ?? '')).hunks_left;
        } catch (err) {
            throw new Error(requestErrorText(err));
        }
        void refreshGit(sessionId);
        if (left === 0) {
            if (shownScope.current === 'working') setFiles((list) => list?.filter((f) => f.path !== file.path) ?? list);
            setNotes((all) => { const next = { ...all }; delete next[`working\n${file.path}`]; return next; });
            return;
        }
        await rereadFile(file, (was) => notesAfterDiscard(was, unified, hunk));
    };
    const discardable = (file: GitFile) => scope === 'working' && !file.staged && !file.submodule && (file.change === 'modified' || file.change === 'deleted');

    // Every comment is sent, the other tab's too: they exist nowhere else.
    const byScope = useMemo(() => {
        const lineOf = (note: Note) => note.line.newNo ?? note.line.oldNo ?? 0;
        const of = (which: DiffScope) => Object.entries(written)
            .filter(([at]) => at.startsWith(`${which}\n`))
            .flatMap(([, forFile]) => Object.values(forFile))
            .sort((a, b) => a.path.localeCompare(b.path) || lineOf(a) - lineOf(b));
        return { working: of('working'), branch: of('branch') };
    }, [written]);
    const unsent = byScope.working.length + byScope.branch.length;
    const [leaving, setLeaving] = useState(false);
    // Closing with comments written asks first: they exist nowhere else.
    const close = () => (unsent > 0 ? setLeaving(true) : onClose());

    const [sendError, setSendError] = useState<string | null>(null);
    const once = useSingleFlight();
    const send = () => once(async () => {
        setSendError(null);
        const res = await askGaia(sessionId, reviewMessage(repo, byScope));
        // Not sent: the comments stay here, since they exist nowhere else.
        if (!res.ok) setSendError(res.reason ?? t('git.notSent'));
        else onClose();
    });

    closeRef.current = close;

    const totals = (files ?? []).reduce((acc, f) => ({ add: acc.add + (f.additions ?? 0), del: acc.del + (f.deletions ?? 0) }), { add: 0, del: 0 });

    return createPortal(
        <div className="modal-overlay" onClick={close}>
            <div
                ref={dialogRef}
                className="modal-panel git-review"
                role="dialog"
                aria-modal="true"
                aria-label={t('git.review.title')}
                onClick={(e) => e.stopPropagation()}
            >
                <div className="modal-header git-review-header">
                    <h3>
                        {t('git.review.title')}
                        <bdi className="git-review-where" dir="ltr">{visibleName(repo.name)} · {visibleName(repo.branch)}</bdi>
                    </h3>
                    <RadioGroup className="sp-segmented" aria-label={t('git.review.scope')}>
                        <button type="button" role="radio" aria-checked={scope === 'working'} className={scope === 'working' ? 'is-selected' : ''} onClick={() => setScope('working')}>
                            {t('git.review.working')}
                        </button>
                        <button
                            type="button"
                            role="radio"
                            aria-checked={scope === 'branch'}
                            className={scope === 'branch' ? 'is-selected' : ''}
                            disabled={!repo.base || repo.initial}
                            title={repo.base ? t('git.review.branchTitle', { base: repo.base.ref }) : t('git.review.noBase')}
                            onClick={() => setScope('branch')}
                        >
                            {t('git.review.branch')}
                        </button>
                    </RadioGroup>
                    <button type="button" className="btn-icon" onClick={close} aria-label={t('git.dlg.close')}>
                        <X size={18} />
                    </button>
                </div>
                <div className="git-review-main">
                    <nav className="git-review-files" aria-label={t('git.review.files')}>
                        <p className="git-review-total">
                            {files ? t.plural('git.nFiles', files.length + more) : t('sp.checking')}
                            {files && files.length > 0 && <DiffStat additions={totals.add} deletions={totals.del} />}
                        </p>
                        <ul>
                            {(files ?? []).map((f) => {
                                const count = Object.keys(written[noteKey(f.path)] ?? {}).length;
                                return (
                                    <li key={f.path}>
                                        <button type="button" className={`git-review-file-link is-${f.change}`} onClick={() => jump(f)} title={`${visibleName(f.path)} · ${t(CHANGE_NAME[f.change])}`} aria-label={t('git.files.row', { change: t(CHANGE_NAME[f.change]), path: f.path })}>
                                            <FileGlyph path={f.path} conflicted={f.change === 'conflicted'} />
                                            <PathLabel path={f.path} />
                                            {count > 0 && <span className="git-note-count" aria-label={t.plural('git.review.nNotes', count)}><MessageSquare size={11} aria-hidden="true" />{count}</span>}
                                            <DiffStat additions={f.additions} deletions={f.deletions} />
                                        </button>
                                    </li>
                                );
                            })}
                        </ul>
                        {more > 0 && <p className="sp-meta">{t.plural('git.files.more', more)}</p>}
                    </nav>
                    <div className="git-review-body" ref={bodyRef}>
                        {listError && <p className="sp-error" role="alert" dir="auto">{listError}</p>}
                        {files && files.length === 0 && !listError && <p className="sp-meta">{t(scope === 'working' ? 'git.files.none' : 'git.review.branchEmpty')}</p>}
                        {(files ?? []).map((f) => {
                            const state = loaded[`${scope}\n${f.path}`];
                            const isOpen = !!open[f.path];
                            return (
                                <section key={f.path} className="git-review-file" data-path={f.path}>
                                    <button type="button" className="git-review-file-head" aria-expanded={isOpen} onClick={() => toggle(f)}>
                                        <ChevronRight size={13} className={`sp-chevron${isOpen ? ' is-open' : ''}`} aria-hidden="true" />
                                        <FileGlyph path={f.path} conflicted={f.change === 'conflicted'} />
                                        <bdi className="git-path" dir="ltr">
                                            {f.old_path && <>{visibleName(f.old_path)} → </>}
                                            {visibleName(f.path)}
                                        </bdi>
                                        <span className="sp-quiet">{t(CHANGE_NAME[f.change])}</span>
                                        <DiffStat additions={f.additions} deletions={f.deletions} />
                                    </button>
                                    {isOpen && (
                                        <div className="git-review-diff">
                                            {(state === 'loading' || state === undefined) && (
                                                <p className="changes-review-loading"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('sp.checking')}</p>
                                            )}
                                            {state && state !== 'loading' && 'error' in state && <p className="sp-error" role="alert" dir="auto">{state.error}</p>}
                                            {state && state !== 'loading' && 'diff' in state && (
                                                <>
                                                    {state.diff.binary && <p className="sp-meta">{t('git.review.binary')}</p>}
                                                    {!state.diff.binary && !state.diff.unified && <p className="sp-meta">{t('git.review.noText')}</p>}
                                                    {state.diff.unified && (
                                                        <DiffLines
                                                            // Drawn anew per tab: a comment belongs to the lines it was written on.
                                                            key={scope}
                                                            unified={state.diff.unified}
                                                            comments={Object.fromEntries(Object.entries(notes[noteKey(f.path)] ?? {}).map(([k, n]) => [k, n.text]))}
                                                            onComment={(line, text) => setNote(f.path, line, text)}
                                                            onDraft={(draft) => setDraft(f.path, draft)}
                                                            onDiscardHunk={discardable(f) ? (hunk) => discardHunk(f, state.diff.unified, hunk) : undefined}
                                                            onReload={() => rereadFile(f, (was, now) => (now === null ? was : notesOnNewDiff(was, now)))}
                                                            discardBlocked={busy ? t('git.busy') : undefined}
                                                        />
                                                    )}
                                                    {state.diff.truncated && <p className="sp-meta">{t('git.review.truncated')}</p>}
                                                </>
                                            )}
                                        </div>
                                    )}
                                </section>
                            );
                        })}
                    </div>
                </div>
                <div className="git-review-footer">
                    {leaving ? (
                        <span className="git-review-leave" role="alert">
                            {t.plural('git.review.discard', unsent)}
                            <button type="button" className="sp-action is-danger" onClick={onClose}>{t('git.review.discardRun')}</button>
                            <button type="button" className="sp-action" onClick={() => setLeaving(false)}>{t('git.review.keep')}</button>
                        </span>
                    ) : sendError ? (
                        <span className="sp-error" role="alert" dir="auto">{sendError}</span>
                    ) : (
                        <span className="sp-meta">
                            {unsent > 0 ? t.plural('git.review.nNotes', unsent)
                                : TOUCH.matches ? <><MessageSquarePlus size={13} role="img" aria-label={t('diff.comment')} /> {t('git.review.hintTouch')}</> : t('git.review.hint')}
                        </span>
                    )}
                    <button
                        type="button"
                        className="btn-primary"
                        disabled={unsent === 0 || busy}
                        title={busy ? t('git.busy') : undefined}
                        onClick={send}
                    >
                        <Send size={13} aria-hidden="true" /> {t('git.review.send')}
                    </button>
                </div>
            </div>
        </div>,
        document.body,
    );
}
