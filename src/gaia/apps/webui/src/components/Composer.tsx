// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { ArrowUp, AudioLines, BookOpen, FileArchive, FileAudio, FileCode, FileSpreadsheet, FileText, FileVideo, Globe, Loader2, Paperclip, Presentation, RotateCw, Square, X } from 'lucide-react';
import type { UseAttachments } from '../hooks/useAttachments';
import { useDictation } from '../hooks/useDictation';
import { ElementChips, useElementChipsBlock } from './browser-pane/ElementChip';
import { useT } from '../i18n/useT';
import { middleTruncate } from '../utils/format';
import { isVideoFile } from '../utils/mediaFiles';
import { isEditLastKey } from '../utils/editLast';
import { MAX_MESSAGE_CHARS } from '../utils/messageLimits';
import { AddMenu, type AddItem } from './AddMenu';
import { useSmoothGrow } from '../hooks/useSmoothGrow';
import { useSkillCommands } from '../hooks/useSkillCommands';
import { SKILL_MENU_ID, SkillCommandMenu, skillOptionId } from './SkillCommandMenu';
import { SkillTip, useCloseOnScroll, type TipAnchor } from './SkillMention';
import { useInstalledSkills } from '../utils/installedSkills';
import { findSkillCommand, namesASkill } from '../utils/skillCommand';
import { expandDesktopCommands, hasGaiaBrowserCommand, mergeWithBuiltinCommands } from '../utils/builtinCommands';
import { browserPaneApi } from '../stores/browserPaneStore';
import type { Attachment } from '../types';
import { DictationNotice, MicButton } from './voice/MicButton';
import { LevelMeter } from './voice/LevelMeter';
import { Presence, Swap } from './motion';
import './Composer.css';

function attachmentIcon(attachment: Attachment) {
    if (attachment.isMedia) return isVideoFile(attachment.name) ? FileVideo : FileAudio;
    const name = attachment.name;
    if (/\.(pptx?|odp|key)$/i.test(name)) return Presentation;
    if (/\.(xlsx?|ods|csv|tsv)$/i.test(name)) return FileSpreadsheet;
    if (/\.html?$/i.test(name)) return Globe;
    if (/\.(zip|tar|gz|7z)$/i.test(name)) return FileArchive;
    if (/\.(py|tsx?|jsx?|cpp|rs|go|css|sql|sh|json|yaml|yml)$/i.test(name)) return FileCode;
    return FileText;
}

interface ComposerProps {
    value: string;
    onChange: (value: string) => void;
    onSubmit: () => void;
    onStop?: () => void;
    streaming?: boolean;
    /** Stop was pressed and the run is winding down. */
    stopping?: boolean;
    /** While streaming, Enter still submits: the message is queued for the next turn. */
    queueWhileStreaming?: boolean;
    /** The text queue cannot carry selected elements or use a hidden browser tab. */
    waitingMessages?: boolean;
    /** GAIA is waiting on a question, and Enter sends the text as its answer. */
    answering?: boolean;
    /** Blocks typing and sending, with the reason shown as the placeholder. */
    disabledReason?: string | null;
    /** GAIA is starting: typing and sending work (the message waits), and only the plus menu and voice mode are off. */
    starting?: boolean;
    /** The first send owns the files until a chat opens. Text follow-ups may still queue. */
    creatingChat?: boolean;
    attachments: UseAttachments;
    placeholder?: string;
    autoFocus?: boolean;
    inputRef?: RefObject<HTMLTextAreaElement | null>;
    /** A send is waiting on a check, so the message hasn't left the box yet. */
    preparing?: boolean;
    /** More rows for the plus menu, after its files and skills: what the screen can add, then what it can switch. */
    addItems?: AddItem[];
    addSwitches?: AddItem[];
    /** What is on for this message or chat, beside the plus. */
    chips?: ReactNode;
    /** How GAIA answers, under the box: permission, model, size, context, cost. */
    status?: ReactNode;
    /** A box in the middle of the page: `around` holds what moves with it as it grows. */
    centredIn?: RefObject<HTMLElement | null>;
    /** Up-arrow in an empty box: open the last sent message for editing. */
    onEditLast?: () => void;
    /** Opens voice mode; the send button becomes the voice button while the box is empty. */
    onVoice?: () => void;
}

const MAX_INPUT_HEIGHT = 240;
/** `field-sizing: content` (Composer.css) grows the box; measuring by hand forces a layout of the whole page per key. */
const sizesItself = () => typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('field-sizing', 'content');
const LARGE_PASTE_LINES = 30;

interface LargePaste {
    text: string;
    start: number;
    lines: number;
}

export { MAX_MESSAGE_CHARS };

export function Composer({
    value, onChange, onSubmit, onStop, streaming = false, stopping = false, queueWhileStreaming = false, waitingMessages = false, answering = false, disabledReason, starting = false, creatingChat = false, attachments,
    placeholder, autoFocus, inputRef, preparing = false, addItems, addSwitches, chips, status, centredIn, onEditLast, onVoice,
}: ComposerProps) {
    const t = useT();
    const ownRef = useRef<HTMLTextAreaElement | null>(null);
    const textareaRef = inputRef ?? ownRef;
    // A restored textarea starts at character zero in Chromium. Let the first
    // keystroke continue the draft without moving the caret as it is edited.
    useLayoutEffect(() => {
        const box = textareaRef.current;
        if (box?.value) box.setSelectionRange(box.value.length, box.value.length);
    }, [textareaRef]);
    const fileRef = useRef<HTMLInputElement>(null);
    const boxRef = useRef<HTMLDivElement>(null);
    useSmoothGrow(boxRef, centredIn ? 0.5 : 1, centredIn);
    const [largePaste, setLargePaste] = useState<LargePaste | null>(null);
    const disabled = !!disabledReason;
    const [dropReady, setDropReady] = useState(false);
    const [deferredFile, setDeferredFile] = useState(false);
    useLayoutEffect(() => { if (!creatingChat) setDeferredFile(false); }, [creatingChat]);
    const [expandedBatch, setExpandedBatch] = useState<Set<string>>(() => new Set());
    const batchSize = attachments.attachments.length;
    // One or two errors fit on the shelf. Beyond that, give the reason once
    // and keep the full list one click away, even for a small selection.
    const refused = attachments.attachments.filter((a) => a.error);
    const retryCount = refused.filter((a) => a.retryable).length;
    const manyErrors = refused.length > 2;
    const largeBatch = batchSize > 4 || manyErrors;
    const batchOpen = !largeBatch || attachments.attachments.some((a) => expandedBatch.has(a.id));
    const hasContent = value.trim().length > 0 || (!creatingChat && attachments.hasUploaded);
    // What is sent: the text plus a link for each attached file.
    const typed = value.trim();
    const sentText = typed.includes('/') && browserPaneApi() ? expandDesktopCommands(typed) : typed;
    const sentLength = (creatingChat ? sentText : attachments.compose(sentText)).length;
    const tooLong = sentLength > MAX_MESSAGE_CHARS;
    const selectionBlock = useElementChipsBlock(streaming || starting || waitingMessages);
    const pageWaiting = !answering && (streaming || creatingChat || waitingMessages)
        && browserPaneApi() && hasGaiaBrowserCommand(sentText);
    const chipsBlock = selectionBlock ?? (pageWaiting ? t('browserPane.block.streaming') : null);
    // A refused file would silently vanish on send, so it must be removed first.
    const showSummary = manyErrors && !batchOpen;
    // Put failures first on the shelf without changing the order sent to GAIA.
    const visibleFiles = !batchOpen ? refused : largeBatch && refused.length
        ? [...refused, ...attachments.attachments.filter((a) => !a.error)] : attachments.attachments;
    const { similar } = attachments;
    const canSend = !disabled && !preparing && (!streaming || queueWhileStreaming) && !attachments.uploading && hasContent && !tooLong && !refused.length && !similar.length && !chipsBlock;
    const offerPaste = !creatingChat && largePaste !== null
        && value.slice(largePaste.start, largePaste.start + largePaste.text.length) === largePaste.text;

    const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
        if (creatingChat && e.clipboardData.files?.length) {
            e.preventDefault();
            setDeferredFile(true);
            return;
        }
        if (attachments.handlePaste(e)) { setLargePaste(null); return; }
        // The textarea normalizes pasted Windows line endings to LF.
        const text = e.clipboardData.getData('text/plain').replace(/\r\n?/g, '\n');
        const lines = text ? text.split('\n').length : 0;
        // Let the browser paste normally; the user can choose to turn it into a file.
        setLargePaste(lines >= LARGE_PASTE_LINES
            ? { text, start: e.currentTarget.selectionStart, lines }
            : null);
    };

    const attachPaste = () => {
        if (!largePaste || !offerPaste) return;
        const { text, start, lines } = largePaste;
        attachments.addFiles([new File([text], `pasted-text-${lines}-lines.txt`, { type: 'text/plain' })]);
        let before = value.slice(0, start);
        let after = value.slice(start + text.length);
        // Drop the line break that set the paste apart, so no blank line is left behind.
        if (after.startsWith('\n') && (before === '' || before.endsWith('\n'))) after = after.slice(1);
        else if (after === '' && before.endsWith('\n')) before = before.slice(0, -1);
        onChange(before + after);
        setLargePaste(null);
        textareaRef.current?.focus();
    };

    const shownPlaceholder = disabledReason || (starting && t('composer.startingPlaceholder')) || (creatingChat && t('composer.queueNext')) || placeholder || t('composer.placeholder');
    // The caret, or null while a range is selected: the `/` menu follows the word it is in.
    const [caret, setCaret] = useState<number | null>(null);
    const readCaret = useCallback((el: HTMLTextAreaElement) => {
        setCaret(el.selectionStart === el.selectionEnd ? el.selectionStart : null);
    }, []);
    const skillMenu = useSkillCommands(disabled ? '' : value, caret);
    const placeCaret = useRef<number | null>(null);
    const pickSkill = useCallback((name: string) => {
        const word = skillMenu.word;
        if (!word) return;
        const rest = value.slice(word.end);
        placeCaret.current = word.start + name.length + 2;
        onChange(`${value.slice(0, word.start)}/${name} ${rest.startsWith(' ') ? rest.slice(1) : rest}`);
        textareaRef.current?.focus();
    }, [onChange, textareaRef, value, skillMenu.word]);

    const openSkills = useCallback(() => {
        const at = textareaRef.current?.selectionStart ?? value.length;
        const slash = at === 0 || /\s/.test(value[at - 1]) ? '/' : ' /';
        placeCaret.current = at + slash.length;
        onChange(value.slice(0, at) + slash + value.slice(at));
    }, [onChange, textareaRef, value]);
    const focusBox = useCallback(() => textareaRef.current?.focus(), [textareaRef]);

    // The skill or built-in command that runs on send, marked in the text.
    const hasSlash = namesASkill(value);
    const skills = useInstalledSkills(hasSlash);
    const allCommands = useMemo(
        () => (hasSlash ? mergeWithBuiltinCommands(skills, !!browserPaneApi(), (key) => t(key)) : null),
        [hasSlash, skills, t],
    );
    const command = useMemo(() => (allCommands ? findSkillCommand(value, allCommands) : null), [value, allCommands]);
    const commandSkill = command ? allCommands?.get(command.name) : undefined;
    const mirrorRef = useRef<HTMLDivElement>(null);
    const [tipAt, setTipAt] = useState<TipAnchor | null>(null);
    const hideTip = useCallback(() => setTipAt(null), []);
    useCloseOnScroll(tipAt !== null, hideTip);
    const hoverWord = useCallback((e: React.MouseEvent<HTMLTextAreaElement>) => {
        const word = mirrorRef.current?.querySelector('.skill-word');
        const hit = word ? Array.from(word.getClientRects()).find((r) =>
            e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom) : undefined;
        setTipAt((was) => {
            if (!hit) return null;
            return was && was.left === hit.left && was.top === hit.top ? was : { left: hit.left, right: hit.right, top: hit.top, bottom: hit.bottom };
        });
    }, []);

    // Dictation: the words go in where the cursor was when it started.
    const cursorRef = useRef<[number, number] | null>(null);
    const valueRef = useRef(value);
    valueRef.current = value;
    const dictation = useDictation((heard) => {
        const current = valueRef.current;
        const [from, to] = cursorRef.current ?? [current.length, current.length];
        const before = current.slice(0, from);
        const after = current.slice(to);
        const lead = before && !/\s$/.test(before) ? ' ' : '';
        const trail = after && !/^\s/.test(after) ? ' ' : '';
        const caret = before.length + lead.length + heard.length;
        onChange(`${before}${lead}${heard}${trail}${after}`);
        requestAnimationFrame(() => {
            const el = textareaRef.current;
            if (!el) return;
            el.focus();
            el.setSelectionRange(caret, caret);
        });
    });
    const recording = dictation.state !== 'idle';
    // Where the cursor last was in the box; clicking the mic moves focus off it.
    const caretRef = useRef<[number, number] | null>(null);
    const rememberCaret = (e: React.SyntheticEvent<HTMLTextAreaElement>) => {
        caretRef.current = [e.currentTarget.selectionStart, e.currentTarget.selectionEnd];
    };
    const startDictation = useCallback(() => {
        const end = value.length;
        const [from, to] = caretRef.current ?? [end, end];
        cursorRef.current = [Math.min(from, end), Math.min(to, end)];
        dictation.start();
    }, [dictation, value.length]);

    // Enter or Esc stops dictation; Enter does not send.
    const stopDictation = dictation.stop;
    useEffect(() => {
        if (!recording) return;
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== 'Enter' && e.key !== 'Escape') return;
            e.preventDefault();
            e.stopPropagation();
            stopDictation();
        };
        window.addEventListener('keydown', onKey, true);
        return () => window.removeEventListener('keydown', onKey, true);
    }, [recording, stopDictation]);
    const showVoice = !!onVoice && !streaming && !hasContent && !recording;
    const elapsed = `${Math.floor(dictation.elapsed / 60)}:${String(dictation.elapsed % 60).padStart(2, '0')}`;

    // Grow with the text, up to a cap; shrink back when it is cleared.
    // Chrome counts the placeholder in scrollHeight, and a narrow first layout
    // wraps it, so re-measure on placeholder and width changes too.
    useLayoutEffect(() => {
        const el = textareaRef.current;
        if (!el || sizesItself()) return;
        const fit = () => {
            el.style.height = 'auto';
            el.style.height = `${Math.min(el.scrollHeight, MAX_INPUT_HEIGHT)}px`;
        };
        fit();
        if (typeof ResizeObserver === 'undefined') return;
        let width = el.clientWidth;
        const observer = new ResizeObserver(() => {
            if (el.clientWidth === width) return;
            width = el.clientWidth;
            fit();
        });
        observer.observe(el);
        return () => observer.disconnect();
    }, [value, shownPlaceholder, textareaRef]);

    // The caret after any change to the text; after a pick, just past the name and its space.
    useLayoutEffect(() => {
        const el = textareaRef.current;
        if (!el) return;
        const at = placeCaret.current;
        if (at !== null) el.setSelectionRange(at, at);
        placeCaret.current = null;
        readCaret(el);
    }, [value, textareaRef, readCaret]);

    // The marked copy behind the text scrolls with it.
    useLayoutEffect(() => {
        const el = textareaRef.current;
        if (el && mirrorRef.current) mirrorRef.current.scrollTop = el.scrollTop;
    });

    const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        if (skillMenu.open && !e.nativeEvent.isComposing) {
            const { matches, selected } = skillMenu;
            if (e.key === 'Escape') {
                e.preventDefault();
                skillMenu.dismiss();
                return;
            }
            if (matches.length > 0 && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
                e.preventDefault();
                const step = e.key === 'ArrowDown' ? 1 : -1;
                skillMenu.select((selected + step + matches.length) % matches.length);
                return;
            }
            // Tab or Enter fills in the name; Enter on a name typed in full sends it.
            const name = matches[selected]?.name;
            const word = skillMenu.word;
            const typedInFull = name !== undefined && word !== null
                && value.slice(word.start, word.end).toLowerCase() === `/${name}`.toLowerCase();
            if (name && (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey && !typedInFull))) {
                e.preventDefault();
                pickSkill(name);
                return;
            }
        }
        if (onEditLast && isEditLastKey(e, value)) {
            e.preventDefault();
            onEditLast();
            return;
        }
        if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (canSend) onSubmit();
        }
    }, [canSend, onSubmit, onEditLast, value, skillMenu, pickSkill]);

    const handleDrop = useCallback((e: React.DragEvent) => {
        if (!e.dataTransfer?.files?.length) return;
        e.preventDefault();
        e.stopPropagation();
        if (creatingChat) { setDeferredFile(true); return; }
        if (disabled || starting) return;
        attachments.addFiles(Array.from(e.dataTransfer.files));
    }, [attachments, disabled, starting, creatingChat]);

    const attach: AddItem = {
        key: 'files', Icon: Paperclip, label: t('composer.attach'), note: t('composer.attachNote'), leaves: true,
        onPick: () => fileRef.current?.click(),
    };
    const useSkill: AddItem = {
        key: 'skill', Icon: BookOpen, label: t('composer.useSkill'), note: t('composer.useSkillNote'), onPick: openSkills,
    };
    // One button in one place: it sends, queues, answers or stops, and its word says which.
    const queues = (creatingChat || (streaming && queueWhileStreaming)) && hasContent;
    const stopWord = stopping ? t('composer.stopping') : t('composer.stop');
    // The second click of a double-click on Send lands on what is Stop by then.
    const stop = (e: React.MouseEvent) => { if (e.detail <= 1) onStop?.(); };

    return (
        <div className="composer-stack">
        <div
            ref={boxRef}
            className={`composer${disabled ? ' composer-disabled' : ''}${recording ? ' is-recording' : ''}${dropReady ? ' is-drop-ready' : ''}`}
            onDragEnter={(e) => {
                if (!disabled && !starting && !creatingChat && e.dataTransfer?.types?.includes('Files')) setDropReady(true);
            }}
            onDragLeave={(e) => {
                if (!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget)) setDropReady(false);
            }}
            onDrop={(e) => { setDropReady(false); handleDrop(e); }}
            onDragOver={(e) => { if (e.dataTransfer?.types?.includes('Files')) e.preventDefault(); }}
        >
            <ElementChips />
            {hasContent && chipsBlock && (pageWaiting || streaming || starting || waitingMessages) && (
                <p className="composer-page-wait" role="status">{chipsBlock}</p>
            )}
            {creatingChat && deferredFile && <p className="composer-limit-error" role="status">{t('composer.waitForFiles')}</p>}
            {largeBatch && (
                <button type="button" className="composer-batch" aria-expanded={batchOpen}
                    onClick={() => setExpandedBatch(new Set(batchOpen ? [] : attachments.attachments.map((a) => a.id)))}>
                    <Paperclip size={14} aria-hidden="true" />
                    {t.plural('chg.files', batchSize)}
                    {attachments.uploading ? (
                        <span>{t('composer.uploading')} <bdi dir="ltr">{attachments.attachments.filter((a) => !a.uploading).length} / {batchSize}</bdi></span>
                    ) : refused.length ? (
                        <span>{t.plural('docGroup.ready', batchSize - refused.length)}</span>
                    ) : (
                        <span dir="auto">{middleTruncate(attachments.attachments[0].name)}</span>
                    )}
                </button>
            )}
            {manyErrors && (
                <p className={batchOpen ? 'composer-batch-announcement' : 'composer-limit-error composer-batch-error'} role="alert">
                    {refused.every((a) => a.error === refused[0].error) ? refused[0].error :
                        batchOpen ? t('composer.uploadFailed') : t('composer.checkFailures')}
                </p>
            )}
            {!showSummary && visibleFiles.length > 0 && (
                <ul className="composer-attachments" aria-label={t('composer.attached')}>
                    {visibleFiles.map((a) => {
                        const Icon = attachmentIcon(a);
                        return (
                        <li key={a.id} title={a.isImage && a.url ? a.name : undefined} className={`composer-attachment${a.error ? ' has-error' : ''}${a.isMedia ? ' is-media' : ''}${a.isImage && a.url && !a.error ? ' is-image' : ''}`}>
                            {a.isImage && a.url
                                ? <img src={a.url} alt="" className="composer-attachment-thumb" />
                                : <Icon size={14} aria-hidden="true" />}
                            <span className="composer-attachment-name" title={a.name} dir="ltr">{middleTruncate(a.name)}</span>
                            {a.uploading && (
                                <span className="composer-attachment-state">
                                    {a.progress === undefined
                                        ? t('composer.uploading')
                                        : t('composer.uploadingPercent', { percent: a.progress })}
                                </span>
                            )}
                            {a.uploaded && a.isMedia && <span className="composer-attachment-state">{t('composer.mediaReady')}</span>}
                            {a.error && <span className="composer-attachment-state" role={manyErrors ? undefined : 'alert'} title={a.error}>{a.error}</span>}
                            <button
                                type="button"
                                className="composer-icon-btn"
                                disabled={creatingChat}
                                title={creatingChat ? t('composer.sending') : undefined}
                                onClick={() => { attachments.remove(a.id); focusBox(); }}
                                aria-label={t('composer.remove', { name: a.name })}
                            >
                                <X size={12} />
                            </button>
                        </li>
                        );
                    })}
                </ul>
            )}
            {(largeBatch || retryCount > 0) && refused.length > 0 && (
                <div className="composer-recovery">
                    {retryCount > 0 && (
                        <button type="button" className="composer-retry link-btn" disabled={disabled || starting}
                            onClick={() => { attachments.retryFailed(); focusBox(); }}>
                            <RotateCw size={13} aria-hidden="true" />
                            {refused.length === 1 ? t('newChat.tryAgain') : t('composer.retryUploads', { n: retryCount })}
                        </button>
                    )}
                    <button type="button" className="composer-remove-failed link-btn" onClick={(e) => {
                        // A double click on Retry can land here after the buttons move.
                        if (e.detail > 1) return;
                        attachments.remove(refused.map((a) => a.id));
                        focusBox();
                    }}>{retryCount === 1 && refused.length === 1 ? t('queue.remove') : t('composer.removeFailed', { n: refused.length })}</button>
                </div>
            )}
            {similar.length > 0 && (
                <div className="composer-paste-offer composer-similar">
                    <span role="status">{t('composer.similar', { n: similar.length })}</span>
                    <span className="composer-similar-names">{similar.map((file, i) => (
                        <bdi key={i} dir="ltr" title={file.name}>{middleTruncate(file.name)}</bdi>
                    ))}</span>
                    <button type="button" onClick={() => { attachments.resolveSimilar(true); focusBox(); }}>{t('composer.include')}</button>
                    <button type="button" onClick={() => { attachments.resolveSimilar(false); focusBox(); }}>{t('composer.skip')}</button>
                </div>
            )}
            {offerPaste && (
                <div className="composer-paste-offer">
                    <span>{t('composer.pasteLines', { n: largePaste.lines })}</span>
                    <button type="button" onClick={attachPaste}>{t('composer.pasteAttach')}</button>
                    <button type="button" onClick={() => setLargePaste(null)}>{t('composer.pasteKeep')}</button>
                </div>
            )}
            <SkillCommandMenu menu={skillMenu} onPick={pickSkill} />
            {recording && (
                <div className="composer-livebox" dir="auto" aria-live="polite" aria-label={t('dictation.live')}>
                    {value && <span>{value} </span>}
                    {dictation.committed && <span>{dictation.committed} </span>}
                    <span className="composer-livebox-partial">{dictation.partial}</span>
                    <span className="composer-livebox-cursor" aria-hidden="true" />
                </div>
            )}
            <div className="composer-field">
                {command && !recording && (
                    <div ref={mirrorRef} className="composer-mirror" aria-hidden="true" dir="auto">
                        {value.slice(0, command.start)}
                        <span className="skill-word">{value.slice(command.start, command.end)}</span>
                        {value.slice(command.end)}
                        {/* A last empty line still takes a line, as in the text box. */}
                        {value.endsWith('\n') ? ' ' : null}
                    </div>
                )}
                <textarea
                    ref={textareaRef}
                    hidden={recording}
                    className={`composer-input${command ? ' has-skill-word' : ''}`}
                    value={value}
                    onChange={(e) => onChange(e.target.value)}
                    onSelect={(e) => { readCaret(e.currentTarget); rememberCaret(e); }}
                    onScroll={(e) => { if (mirrorRef.current) mirrorRef.current.scrollTop = e.currentTarget.scrollTop; }}
                    onMouseMove={command ? hoverWord : undefined}
                    onMouseLeave={hideTip}
                    onKeyDown={handleKeyDown}
                    onPaste={handlePaste}
                    placeholder={shownPlaceholder}
                    rows={1}
                    disabled={disabled}
                    autoFocus={autoFocus}
                    aria-label={t('composer.message')}
                    aria-autocomplete="list"
                    aria-expanded={skillMenu.open && skillMenu.matches.length > 0}
                    aria-controls={skillMenu.open && skillMenu.matches.length > 0 ? SKILL_MENU_ID : undefined}
                    aria-activedescendant={skillMenu.open && skillMenu.matches.length > 0 ? skillOptionId(skillMenu.selected) : undefined}
                    dir={value ? 'auto' : undefined}
                />
            </div>
            {tipAt && commandSkill && command && (
                <SkillTip anchor={tipAt} name={commandSkill.name} description={commandSkill.description} />
            )}
            <DictationNotice dictation={dictation} />
            <Presence show={tooLong} kind="height">
                <p className="composer-limit-error" role="alert">
                    {t('composer.tooLong', { sent: sentLength.toLocaleString(), max: MAX_MESSAGE_CHARS.toLocaleString() })}
                    {' '}{t('composer.tooLongHint')}
                </p>
            </Presence>
            <Presence show={!largeBatch && !retryCount && refused.length > 0 && hasContent} kind="height">
                <p className="composer-limit-error" role="alert">{t.plural('composer.removeRefused', refused.length, { names: refused.map((a) => middleTruncate(a.name)).join(', ') })}</p>
            </Presence>
            <div className="composer-row">
                <div className="composer-row-left">
                    <AddMenu groups={[[attach, ...(addItems ?? []), useSkill], addSwitches ?? []]} disabled={disabled || starting || creatingChat} disabledReason={disabledReason ?? t(creatingChat ? 'composer.waitForFiles' : 'composer.starting')} onPicked={focusBox} />
                    <input
                        ref={fileRef}
                        type="file"
                        multiple
                        hidden
                        aria-label={t('composer.attach')}
                        onChange={(e) => {
                            if (creatingChat) setDeferredFile(true);
                            else if (e.target.files) attachments.addFiles(Array.from(e.target.files));
                            e.target.value = '';
                            focusBox();
                        }}
                    />
                    {!recording && chips}
                </div>
                <div className="composer-row-right">
                    {/* The mic is its own button, beside the action word, never folded into it. */}
                    {recording && (
                        <span className="composer-rec">
                            <LevelMeter level={dictation.level} className="composer-rec-wave" />
                            <bdi dir="ltr" className="composer-rec-time">{elapsed}</bdi>
                        </span>
                    )}
                    <MicButton dictation={dictation} onStart={startDictation} disabled={disabled} />
                    {queues && streaming && (
                        <button
                            type="button"
                            className="composer-stop-too"
                            onClick={stop}
                            disabled={stopping}
                            aria-label={t('composer.stop')}
                            title={stopping ? t('composer.stopping') : t.hint(t('composer.stop'), 'Esc')}
                        >
                            <Square size={10} fill="currentColor" aria-hidden="true" />
                            <span>{stopWord}</span>
                        </button>
                    )}
                    {/* Same key in every state: the button stays put, and keeps its focus. Voice and the action word cross-fade as the box fills or empties. */}
                    <Swap keyed={showVoice ? 'voice' : 'action'}>
                    {queues ? (
                        <button
                            key="main"
                            type="button"
                            className="composer-send"
                            onClick={onSubmit}
                            disabled={!canSend}
                            aria-label={answering ? t('composer.sendAnswer') : t('composer.queue')}
                            title={answering ? t('composer.sendAnswerTitle') : (chipsBlock ?? t('composer.queueTitle'))}
                        >
                            <ArrowUp size={16} aria-hidden="true" />
                            <span className="composer-send-word">{answering ? t('composer.answerWord') : t('composer.queueWord')}</span>
                        </button>
                    ) : streaming ? (
                        <button
                            key="main"
                            type="button"
                            className="composer-send is-stop"
                            onClick={stop}
                            disabled={stopping}
                            aria-label={t('composer.stop')}
                            title={stopping ? t('composer.stopping') : t.hint(t('composer.stop'), 'Esc')}
                        >
                            <Square size={11} fill="currentColor" aria-hidden="true" />
                            <span className="composer-send-word">{stopWord}</span>
                        </button>
                    ) : showVoice ? (
                        <button
                            type="button"
                            className="composer-send is-voice"
                            onClick={onVoice}
                            disabled={disabled || starting}
                            aria-label={t('voice.open')}
                            title={starting ? t('composer.starting') : t('voice.open')}
                        >
                            <AudioLines size={16} />
                        </button>
                    ) : (
                        <button
                            key="main"
                            type="button"
                            className="composer-send"
                            onClick={onSubmit}
                            disabled={!canSend || recording}
                            aria-busy={preparing || creatingChat || undefined}
                            aria-label={t('composer.send')}
                            title={chipsBlock ?? t.hint(t('composer.send'), 'Enter')}
                        >
                            {preparing ? <Loader2 size={15} className="spin" aria-hidden="true" /> : <ArrowUp size={16} aria-hidden="true" />}
                            <span className="composer-send-word">{preparing || creatingChat ? t('composer.sending') : t('composer.send')}</span>
                        </button>
                    )}
                    </Swap>
                </div>
            </div>
        </div>
        {status && <div className="composer-status">{status}</div>}
        </div>
    );
}
