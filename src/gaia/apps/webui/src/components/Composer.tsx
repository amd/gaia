// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { ArrowUp, AudioLines, FileAudio, FileText, FileVideo, Plus, Square, X } from 'lucide-react';
import type { UseAttachments } from '../hooks/useAttachments';
import { useDictation } from '../hooks/useDictation';
import { ElementChips, useElementChipsBlock } from './browser-pane/ElementChip';
import { useT } from '../i18n/useT';
import { middleTruncate } from '../utils/format';
import { isVideoFile } from '../utils/mediaFiles';
import { isEditLastKey } from '../utils/editLast';
import { MAX_MESSAGE_CHARS } from '../utils/messageLimits';
import { useSkillCommands } from '../hooks/useSkillCommands';
import { SKILL_MENU_ID, SkillCommandMenu, skillOptionId } from './SkillCommandMenu';
import { SkillTip, useCloseOnScroll, type TipAnchor } from './SkillMention';
import { useInstalledSkills } from '../utils/installedSkills';
import { findSkillCommand, namesASkill } from '../utils/skillCommand';
import type { Attachment } from '../types';
import { DictationNotice, MicButton } from './voice/MicButton';
import { LevelMeter } from './voice/LevelMeter';
import { AnimatedRows, Presence } from './motion';
import './Composer.css';

function attachmentIcon(attachment: Attachment) {
    if (!attachment.isMedia) return FileText;
    return isVideoFile(attachment.name) ? FileVideo : FileAudio;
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
    /** GAIA is waiting on a question, and Enter sends the text as its answer. */
    answering?: boolean;
    /** Blocks typing and sending, with the reason shown as the placeholder. */
    disabledReason?: string | null;
    attachments: UseAttachments;
    placeholder?: string;
    autoFocus?: boolean;
    inputRef?: RefObject<HTMLTextAreaElement | null>;
    /** Small inline controls on the left of the bottom row (permission mode). */
    leftControls?: ReactNode;
    /** Small inline controls before the send button (model). */
    rightControls?: ReactNode;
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
    value, onChange, onSubmit, onStop, streaming = false, stopping = false, queueWhileStreaming = false, answering = false, disabledReason, attachments,
    placeholder, autoFocus, inputRef, leftControls, rightControls, onEditLast, onVoice,
}: ComposerProps) {
    const t = useT();
    const ownRef = useRef<HTMLTextAreaElement | null>(null);
    const textareaRef = inputRef ?? ownRef;
    const fileRef = useRef<HTMLInputElement>(null);
    const [largePaste, setLargePaste] = useState<LargePaste | null>(null);
    const disabled = !!disabledReason;
    const hasContent = value.trim().length > 0 || attachments.hasUploaded;
    // What is sent: the text plus a link for each attached file.
    const sentLength = attachments.compose(value.trim()).length;
    const tooLong = sentLength > MAX_MESSAGE_CHARS;
    const chipsBlock = useElementChipsBlock(streaming);
    // A refused file would silently vanish on send, so it must be removed first.
    const refused = attachments.attachments.filter((a) => a.error);
    const refusedNames = refused.map((a) => a.name).join(', ');
    const canSend = !disabled && (!streaming || queueWhileStreaming) && !attachments.uploading && hasContent && !tooLong && !refusedNames && !chipsBlock;
    const offerPaste = largePaste !== null
        && value.slice(largePaste.start, largePaste.start + largePaste.text.length) === largePaste.text;

    const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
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

    const shownPlaceholder = disabledReason || placeholder || t('composer.placeholder');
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

    // The skill that runs on send, marked in the text like Claude Code marks it.
    const skills = useInstalledSkills(namesASkill(value));
    const command = useMemo(() => (skills ? findSkillCommand(value, skills) : null), [value, skills]);
    const commandSkill = command ? skills?.get(command.name) : undefined;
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
        attachments.addFiles(Array.from(e.dataTransfer.files));
    }, [attachments]);

    return (
        <div
            className={`composer${disabled ? ' composer-disabled' : ''}${recording ? ' is-recording' : ''}`}
            onDrop={handleDrop}
            onDragOver={(e) => { if (e.dataTransfer?.types?.includes('Files')) e.preventDefault(); }}
        >
            <ElementChips />
            <AnimatedRows
                as="ul"
                rowAs="li"
                kind="fade"
                className="composer-attachments"
                containerProps={{ 'aria-label': t('composer.attached') }}
                items={attachments.attachments}
                getKey={(a) => a.id}
                rowClassName={(a) => `composer-attachment${a.error ? ' has-error' : ''}${a.isMedia ? ' is-media' : ''}${a.isImage && a.url ? ' is-image' : ''}`}
                render={(a) => {
                    const Icon = attachmentIcon(a);
                    return (
                        <>
                            {a.isImage && a.url
                                ? <img src={a.url} alt="" title={a.name} className="composer-attachment-thumb" />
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
                            {a.error && <span className="composer-attachment-state" role="alert" title={a.error}>{a.error}</span>}
                            <button
                                type="button"
                                className="composer-icon-btn"
                                onClick={() => attachments.remove(a.id)}
                                aria-label={t('composer.remove', { name: a.name })}
                            >
                                <X size={12} />
                            </button>
                        </>
                    );
                }}
            />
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
            <Presence show={!!refusedNames && hasContent} kind="height">
                <p className="composer-limit-error" role="alert">{t.plural('composer.removeRefused', refused.length, { names: refusedNames })}</p>
            </Presence>
            <div className="composer-row">
                <div className="composer-row-left">
                    <button
                        type="button"
                        className="composer-icon-btn"
                        onClick={() => fileRef.current?.click()}
                        disabled={disabled}
                        aria-label={t('composer.attach')}
                        title={t('composer.attach')}
                    >
                        <Plus size={16} />
                    </button>
                    <input
                        ref={fileRef}
                        type="file"
                        multiple
                        hidden
                        onChange={(e) => {
                            if (e.target.files) attachments.addFiles(Array.from(e.target.files));
                            e.target.value = '';
                        }}
                    />
                    <MicButton dictation={dictation} onStart={startDictation} disabled={disabled} />
                    {recording && (
                        <span className="composer-rec">
                            <LevelMeter level={dictation.level} className="composer-rec-wave" />
                            <bdi dir="ltr" className="composer-rec-time">{elapsed}</bdi>
                        </span>
                    )}
                    {!recording && leftControls}
                </div>
                <div className="composer-row-right">
                    {rightControls}
                    {streaming && queueWhileStreaming && hasContent && (
                        <button
                            type="button"
                            className="composer-send"
                            onClick={onSubmit}
                            disabled={!canSend}
                            aria-label={answering ? t('composer.sendAnswer') : t('composer.queue')}
                            title={answering ? t('composer.sendAnswerTitle') : (chipsBlock ?? t('composer.queueTitle'))}
                        >
                            <ArrowUp size={16} />
                        </button>
                    )}
                    {streaming ? (
                        <button
                            type="button"
                            className="composer-send is-stop"
                            onClick={onStop}
                            disabled={stopping}
                            aria-label={t('composer.stop')}
                            title={stopping ? t('composer.stopping') : t.hint(t('composer.stop'), 'Esc')}
                        >
                            <Square size={12} fill="currentColor" />
                        </button>
                    ) : showVoice ? (
                        <button
                            type="button"
                            className="composer-send is-voice"
                            onClick={onVoice}
                            disabled={disabled}
                            aria-label={t('voice.open')}
                            title={t('voice.open')}
                        >
                            <AudioLines size={16} />
                        </button>
                    ) : (
                        <button
                            type="button"
                            className="composer-send"
                            onClick={onSubmit}
                            disabled={!canSend || recording}
                            aria-label={t('composer.send')}
                            title={chipsBlock ?? t.hint(t('composer.send'), 'Enter')}
                        >
                            <ArrowUp size={16} />
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
}
