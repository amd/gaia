// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A unified diff drawn with old and new line numbers and its hunk breaks.
 * Code is always left-to-right, whatever the interface language. When
 * `onComment` is given, each line takes a note the reviewer can send back to
 * GAIA.
 */

import { useEffect, useRef, useState } from 'react';
import { MessageSquarePlus, Undo2, X } from 'lucide-react';
import { visibleName } from '../CalendarApproval';
import { useT } from '../../i18n/useT';

export type DiffLineKind = 'context' | 'added' | 'removed' | 'hunk' | 'note';

export interface DiffLine {
    kind: DiffLineKind;
    /** The line as the diff has it, with its leading `+`, `-` or space. */
    raw: string;
    /** The line's own text, without that mark. */
    text: string;
    oldNo: number | null;
    newNo: number | null;
    /** For a hunk line: which hunk of the file it opens, from 0. */
    hunk?: number;
}

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@ ?(.*)$/;

/** The changed lines of *unified*, numbered; file headers are dropped. */
export function parseUnified(unified: string, keepFirstHunk = false): DiffLine[] {
    // A CRLF file's diff lines end in \r; drawn as-is it shows as a stray glyph.
    const raw = unified.replace(/\n$/, '').split('\n').map((l) => l.replace(/\r$/, ''));
    const first = raw.findIndex((l) => l.startsWith('@@'));
    if (first === -1) {
        // Not a hunked diff: show it as it came, unnumbered.
        return unified ? raw.map((text) => ({ kind: kindOf(text), raw: text, text, oldNo: null, newNo: null })) : [];
    }
    const lines: DiffLine[] = [];
    let oldNo = 0;
    let newNo = 0;
    // Between a later file's `diff --git` line and its first hunk there are only headers.
    let inHeader = false;
    let hunkNo = -1;
    raw.slice(first).forEach((text, i) => {
        if (text.startsWith('diff --git ')) {
            inHeader = true;
            return;
        }
        const hunk = HUNK.exec(text);
        if (inHeader && !hunk) return;
        inHeader = false;
        if (hunk) {
            oldNo = Number(hunk[1]);
            newNo = Number(hunk[2]);
            // Nothing is skipped above a diff that starts at the file's first line.
            const atTop = i === 0 && oldNo <= 1 && newNo <= 1;
            hunkNo += 1;
            if (!atTop || keepFirstHunk) lines.push({ kind: 'hunk', raw: text, text: hunk[3], oldNo: null, newNo: null, hunk: hunkNo });
        } else if (text.startsWith('@@')) {
            if (i > 0) lines.push({ kind: 'hunk', raw: text, text: '', oldNo: null, newNo: null });
        } else if (text.startsWith('+')) {
            lines.push({ kind: 'added', raw: text, text: text.slice(1), oldNo: null, newNo: newNo++ });
        } else if (text.startsWith('-')) {
            lines.push({ kind: 'removed', raw: text, text: text.slice(1), oldNo: oldNo++, newNo: null });
        } else if (text.charCodeAt(0) === 92) {
            // "\ No newline at end of file"
            lines.push({ kind: 'note', raw: text, text: text.slice(2), oldNo: null, newNo: null });
        } else {
            lines.push({ kind: 'context', raw: text, text: text.slice(1), oldNo: oldNo++, newNo: newNo++ });
        }
    });
    return lines;
}

function kindOf(text: string): DiffLineKind {
    if (text.startsWith('+')) return 'added';
    if (text.startsWith('-')) return 'removed';
    return 'context';
}

/** Where a comment sits: the new file's line, or the old one for a removed line. */
export function lineKey(line: DiffLine): string {
    return line.newNo != null ? `n${line.newNo}` : `o${line.oldNo}`;
}

const LINE_CLASS: Record<DiffLineKind, string> = {
    added: 'render-diff__line render-diff__line--added',
    removed: 'render-diff__line render-diff__line--removed',
    context: 'render-diff__line',
    note: 'render-diff__line render-diff__line--note',
    hunk: 'render-diff__line render-diff__line--hunk',
};

interface DiffLinesProps {
    unified: string;
    /** Notes by `lineKey`; set with `onComment` to make lines commentable. */
    comments?: Record<string, string>;
    onComment?: (line: DiffLine, text: string | null) => void;
    /** The comment being written and not saved yet, as it changes; null once there is none. */
    onDraft?: (draft: { line: DiffLine; text: string } | null) => void;
    /** Set to offer "Discard these lines" on each hunk; resolves once they are gone. */
    onDiscardHunk?: (hunk: number) => Promise<void>;
    /** Reads the diff again, offered when a discard was refused because the file moved on. */
    onReload?: () => Promise<void>;
    /** Why discarding is not possible right now, shown on the disabled control. */
    discardBlocked?: string;
}

export function DiffLines({ unified, comments, onComment, onDraft, onDiscardHunk, onReload, discardBlocked }: DiffLinesProps) {
    const t = useT();
    const [editing, setEditing] = useState<string | null>(null);
    const [draft, setDraft] = useState('');
    const lines = parseUnified(unified, !!onDiscardHunk);
    const [confirming, setConfirming] = useState<number | null>(null);
    const [discarding, setDiscarding] = useState(false);
    const [discardError, setDiscardError] = useState<string | null>(null);
    // The rows are about to be drawn anew: a comment being written is kept, not lost with its box.
    const keepDraft = () => {
        const line = editing ? lines.find((l) => l.kind !== 'hunk' && lineKey(l) === editing) : undefined;
        if (line && draft.trim()) onComment?.(line, draft.trim());
        endEdit();
    };
    const endEdit = () => {
        setEditing(null);
        onDraft?.(null);
    };
    // Folded away or switched off screen mid-comment: what was typed stays as a comment.
    const leave = useRef<() => void>(() => {});
    leave.current = () => { if (editing) keepDraft(); };
    useEffect(() => () => leave.current(), []);
    /** The hunk whose confirm was just turned down; its button takes the focus back. */
    const turnedDown = useRef<number | null>(null);
    const reload = async () => {
        keepDraft();
        setDiscarding(true);
        await onReload?.();
        setDiscarding(false);
        setDiscardError(null);
        setConfirming(null);
    };
    const discard = async (hunk: number) => {
        keepDraft();
        setDiscarding(true);
        setDiscardError(null);
        try {
            await onDiscardHunk?.(hunk);
            setConfirming(null);
        } catch (err) {
            setDiscardError(err instanceof Error ? err.message : String(err));
        } finally {
            setDiscarding(false);
        }
    };
    const numbered = lines.some((l) => l.oldNo != null || l.newNo != null);

    const open = (line: DiffLine) => {
        const key = lineKey(line);
        if (editing === key) return;
        // Another line's half-written comment is kept, not dropped for this one.
        if (editing) keepDraft();
        setDraft(comments?.[key] ?? '');
        setEditing(key);
    };
    const save = (line: DiffLine) => {
        onComment?.(line, draft.trim() || null);
        endEdit();
    };

    return (
        <div className={`diff-lines${numbered ? '' : ' is-plain'}${onComment && numbered ? ' is-commentable' : ''}`} dir="ltr">
            {lines.map((line, i) => {
                if (line.kind === 'hunk') {
                    return (
                        <div key={i} className="diff-row is-hunk">
                            <span className="diff-no" aria-hidden="true" />
                            <span className="diff-no" aria-hidden="true" />
                            <span className="diff-code">
                                <span className={LINE_CLASS.hunk}>⋯</span>
                                {line.text && <span className="diff-hunk-where">{visibleName(line.text)}</span>}
                            </span>
                            {onDiscardHunk && line.hunk != null && confirming !== line.hunk && (
                                <button
                                    type="button"
                                    className="diff-discard-btn"
                                    autoFocus={turnedDown.current === line.hunk}
                                    disabled={!!discardBlocked}
                                    title={discardBlocked ?? t('git.hunk.discard')}
                                    onClick={() => { setDiscardError(null); setConfirming(line.hunk as number); }}
                                >
                                    <Undo2 size={12} aria-hidden="true" /> {t('git.hunk.discard')}
                                </button>
                            )}
                            {onDiscardHunk && line.hunk != null && confirming === line.hunk && (
                                <span className="diff-discard-confirm" role="alert" dir="auto">
                                    {discardError ?? t('git.hunk.confirm')}
                                    {discardError && onReload
                                        ? <button type="button" className="sp-action" disabled={discarding} onClick={() => void reload()}>{t('git.pr.refresh')}</button>
                                        : <button type="button" className="sp-action is-danger" disabled={discarding} onClick={() => void discard(line.hunk as number)}>{t('git.hunk.run')}</button>}
                                    <button type="button" className="sp-action" autoFocus disabled={discarding} onClick={() => { turnedDown.current = line.hunk as number; setConfirming(null); }}>{t('git.hunk.keep')}</button>
                                </span>
                            )}
                        </div>
                    );
                }
                const numberedLine = line.oldNo != null || line.newNo != null;
                const commentable = !!onComment && numberedLine;
                const key = commentable ? lineKey(line) : null;
                const note = key ? comments?.[key] : undefined;
                const where = line.newNo ?? line.oldNo ?? 0;
                return (
                    <div key={i} className="diff-line-group">
                        <div className={`diff-row is-${line.kind}${note ? ' has-note' : ''}`}>
                            <span className="diff-no" aria-hidden="true">{line.oldNo ?? ''}</span>
                            <span className="diff-no" aria-hidden="true">{line.newNo ?? ''}</span>
                            <span className="diff-code"><span className={LINE_CLASS[line.kind]}>{visibleName(line.raw)}</span></span>
                            {commentable && (
                                <button
                                    type="button"
                                    className="diff-comment-btn"
                                    onClick={() => open(line)}
                                    aria-label={t('diff.commentOn', { line: where })}
                                    title={t('diff.comment')}
                                >
                                    <MessageSquarePlus size={13} aria-hidden="true" />
                                </button>
                            )}
                        </div>
                        {key && editing === key && (
                            <div className="diff-note is-editing" dir="auto">
                                <textarea
                                    autoFocus
                                    rows={2}
                                    value={draft}
                                    placeholder={t('diff.commentPlaceholder')}
                                    aria-label={t('diff.commentOn', { line: where })}
                                    onChange={(e) => { setDraft(e.target.value); onDraft?.({ line, text: e.target.value }); }}
                                    onKeyDown={(e) => {
                                        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(line); }
                                        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); endEdit(); }
                                    }}
                                />
                                <span className="diff-note-actions">
                                    <button type="button" className="sp-action" onClick={() => save(line)}>{t('diff.commentSave')}</button>
                                    <button type="button" className="sp-action" onClick={endEdit}>{t('sp.cancel')}</button>
                                </span>
                            </div>
                        )}
                        {key && note && editing !== key && (
                            <div className="diff-note" dir="auto">
                                <button type="button" className="diff-note-text" onClick={() => open(line)} title={t('diff.commentEdit')}>{note}</button>
                                <button
                                    type="button"
                                    className="btn-icon-sm"
                                    onClick={() => onComment?.(line, null)}
                                    aria-label={t('diff.commentRemove')}
                                    title={t('diff.commentRemove')}
                                >
                                    <X size={12} aria-hidden="true" />
                                </button>
                            </div>
                        )}
                    </div>
                );
            })}
        </div>
    );
}
