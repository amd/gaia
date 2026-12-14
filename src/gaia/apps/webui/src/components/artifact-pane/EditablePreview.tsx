// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The document as the reader sees it, editable where it stands: selecting a
 * heading, paragraph, list or table turns that one block into its Markdown
 * source, and the rest of the page stays rendered. The same blocks carry the
 * marks for where GAIA is working and what it just changed.
 */

import { forwardRef, useDeferredValue, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react';
import { RenderedContent } from '../MessageBubble';
import { splitBlocks, splitsCleanly, type SourceBlock } from '../../utils/markdownBlocks';
import { useT } from '../../i18n/useT';
import type { DocumentKind } from '../../types/artifact';

export function Body({ kind, text: latest, streaming }: { kind: DocumentKind; text: string; streaming: boolean }) {
    // A draft arrives whole several times a second; rendering may lag a beat behind it.
    const deferred = useDeferredValue(latest);
    const text = streaming ? deferred : latest;
    // A page's source is never rendered here; HtmlPreview renders pages in their sandbox.
    if (kind !== 'markdown') return <pre className="dp-plain" dir="auto">{text}{streaming && <span className="cursor" />}</pre>;
    return <RenderedContent content={text} showCursor={streaming} isStreaming={streaming} file />;
}

/** What GAIA is doing with this document right now. */
export interface Working {
    kind: 'reading' | 'editing';
    /** The text GAIA is about to replace, when its tool names it. */
    find?: string;
}

export interface Caret {
    start: number;
    end: number;
}

export interface EditablePreviewHandle {
    /** Where the caret is in the whole document, or null when nothing is being edited. */
    caret: () => Caret | null;
    /** Keep editing at *caret* after the text changed underneath. */
    placeCaret: (caret: Caret) => void;
}

interface EditablePreviewProps {
    kind: DocumentKind;
    text: string;
    name: string;
    editable: boolean;
    onChange: (text: string) => void;
    /** The user left the block they were editing. */
    onDone: () => void;
    /** Blocks GAIA or another writer just changed, by their text. */
    changed: ReadonlySet<string>;
    working: Working | null;
}

/** The part of the source being edited: `[start, end)`. */
interface Editing {
    start: number;
    end: number;
}

const firstLine = (text: string) => text.split('\n').find((line) => line.trim() !== '')?.trim() ?? '';

function BlockEditor({ value, label, selection, onChange, onDone, editorRef }: {
    value: string;
    label: string;
    selection: Caret | null;
    onChange: (value: string) => void;
    onDone: () => void;
    editorRef: React.RefObject<HTMLTextAreaElement | null>;
}) {
    // As tall as its text, so the page does not jump when a block opens.
    useLayoutEffect(() => {
        const el = editorRef.current;
        if (!el) return;
        el.style.height = 'auto';
        el.style.height = `${el.scrollHeight}px`;
    }, [value, editorRef]);
    useLayoutEffect(() => {
        const el = editorRef.current;
        if (!el) return;
        el.focus({ preventScroll: true });
        const at = selection ?? { start: el.value.length, end: el.value.length };
        el.setSelectionRange(at.start, at.end);
        // Only when a block opens or a merge moved the caret, never on each keystroke.
    }, [selection, editorRef]);
    const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
        if (e.key === 'Escape') {
            e.stopPropagation();
            onDone();
        }
    };
    return (
        <textarea
            ref={editorRef}
            className="dp-block-editor"
            dir="auto"
            rows={1}
            spellCheck={false}
            value={value}
            aria-label={label}
            data-claims-escape=""
            onChange={(e) => onChange(e.target.value)}
            onBlur={onDone}
            onKeyDown={onKeyDown}
        />
    );
}

export const EditablePreview = forwardRef<EditablePreviewHandle, EditablePreviewProps>(function EditablePreview(
    { kind, text, name, editable, onChange, onDone, changed, working }, ref,
) {
    const t = useT();
    const [editing, setEditing] = useState<Editing | null>(null);
    const [selection, setSelection] = useState<Caret | null>(null);
    const editorRef = useRef<HTMLTextAreaElement>(null);
    const whole = kind === 'markdown' && !splitsCleanly(text);
    const range = editable && !whole && editing && editing.end <= text.length ? editing : null;
    /** The text of the open block as the user last saw it. */
    const openText = useRef<string | null>(null);
    if (range && openText.current === null) openText.current = text.slice(range.start, range.end);

    // Another writer changed the file around the open block: follow the block, or close it if it is gone.
    useLayoutEffect(() => {
        if (!editing || openText.current === null) return;
        if (editing.end <= text.length && text.slice(editing.start, editing.end) === openText.current) return;
        const el = editorRef.current;
        const at = el ? { start: el.selectionStart, end: el.selectionEnd } : null;
        const moved = splitBlocks(text).find((b) => b.text === openText.current);
        if (!moved) {
            openText.current = null;
            setEditing(null);
            return;
        }
        setEditing({ start: moved.start, end: moved.end });
        setSelection(at);
    }, [text, editing]);

    const blocks = useMemo<SourceBlock[]>(() => {
        if (kind === 'text') return text === '' ? [] : [{ text, start: 0, end: text.length }];
        if (!range) return splitBlocks(text);
        const after = splitBlocks(text.slice(range.end)).map((b) => ({ ...b, start: b.start + range.end, end: b.end + range.end }));
        return [...splitBlocks(text.slice(0, range.start)), { text: text.slice(range.start, range.end), start: range.start, end: range.end }, ...after];
    }, [kind, text, range]);

    useImperativeHandle(ref, () => ({
        caret: () => {
            const el = editorRef.current;
            return range && el ? { start: range.start + el.selectionStart, end: range.start + el.selectionEnd } : null;
        },
        placeCaret: (caret) => {
            const home = (kind === 'text' ? [{ text, start: 0, end: text.length }] : splitBlocks(text)).find((b) => caret.start >= b.start && caret.start <= b.end);
            if (!home) {
                openText.current = null;
                setEditing(null);
                return;
            }
            openText.current = home.text;
            setEditing({ start: home.start, end: home.end });
            setSelection({ start: caret.start - home.start, end: Math.min(caret.end, home.end) - home.start });
        },
    }), [kind, range, text]);

    const done = () => {
        openText.current = null;
        setEditing(null);
        setSelection(null);
        onDone();
    };
    const open = (block: Editing) => {
        openText.current = text.slice(block.start, block.end);
        setSelection(null);
        setEditing(block);
    };
    const onBlockClick = (e: MouseEvent<HTMLDivElement>, block: SourceBlock) => {
        // Following a link, pressing a button in the block, or selecting text to copy is not a request to edit.
        if ((e.target as Element).closest('a, button, summary, input') || window.getSelection()?.toString()) return;
        open(block);
    };
    const onEdit = (value: string) => {
        if (!range) return;
        // New text at the end of the document starts as a paragraph of its own.
        const lead = range.start === range.end && range.start === text.length && text.trim() !== '' && value !== '' ? (text.endsWith('\n\n') ? '' : text.endsWith('\n') ? '\n' : '\n\n') : '';
        openText.current = value;
        setEditing({ start: range.start + lead.length, end: range.start + lead.length + value.length });
        setSelection(null);
        onChange(text.slice(0, range.start) + lead + value + text.slice(range.end));
    };

    if (whole) return <div className="dp-page" dir="auto"><Body kind={kind} text={text} streaming={false} /></div>;

    const target = working?.kind === 'editing' && working.find ? firstLine(working.find) : '';
    return (
        // The page follows the app's direction; each block follows its own text.
        <div className={`dp-page${editable ? ' is-editable' : ''}`}>
            {blocks.map((block) => {
                if (range && block.start === range.start && block.end === range.end) {
                    return (
                        <BlockEditor
                            key="editing"
                            value={block.text}
                            label={t('docPane.blockEditor', { name })}
                            selection={selection}
                            onChange={onEdit}
                            onDone={done}
                            editorRef={editorRef}
                        />
                    );
                }
                const atWork = target !== '' && block.text.includes(target);
                return (
                    <div
                        key={`${block.start}:${block.text.length}`}
                        className={`dp-block${changed.has(block.text) ? ' is-changed' : ''}${atWork ? ' is-working' : ''}`}
                        tabIndex={editable ? 0 : undefined}
                        title={editable ? t('docPane.blockHint') : undefined}
                        onClick={editable ? (e) => onBlockClick(e, block) : undefined}
                        onKeyDown={editable ? (e) => {
                            if (e.key === 'Enter' && e.target === e.currentTarget) {
                                e.preventDefault();
                                open(block);
                            }
                        } : undefined}
                    >
                        {atWork && <span className="dp-block-tag">{t('docPane.status.editing')}</span>}
                        <div dir="auto"><Body kind={kind} text={block.text} streaming={false} /></div>
                    </div>
                );
            })}
            {range && range.start === range.end && range.start === text.length && !blocks.some((b) => b.start === range.start && b.end === range.end) && (
                <BlockEditor key="editing" value="" label={t('docPane.blockEditor', { name })} selection={selection} onChange={onEdit} onDone={done} editorRef={editorRef} />
            )}
            {editable && !range && (
                <button type="button" className="dp-add" onClick={() => open({ start: text.length, end: text.length })}>
                    {t('docPane.addText')}
                </button>
            )}
        </div>
    );
});
