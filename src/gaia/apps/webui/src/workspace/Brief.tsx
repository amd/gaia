// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName } from '../utils/calendarApproval.core';
import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpRight, Check, Plus } from 'lucide-react';
import { useT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';
import { useWorkStore } from '../stores/workStore';
import type { WorkLink } from '../types/api.gen';
import { useDesk, type Page } from './deskContext';
import { useCollectedAnswers } from './Exchanges';
import { SourceInfo, WorkList } from './WorkParts';
import { WorkPrint } from './WorkPrint';
import { filePrint, linkKey, readyFile, titleOf, tone, topic } from './workModel';

const EMPTY: WorkLink[] = [];

/** Every byte of a handoff is visible before the user puts it into a new chat. */
export function Brief({ page }: { page: Extract<Page, { view: 'brief' }> }) {
    const t = useT();
    const { index, cancel, prepare, dirty } = useDesk();
    const project = page.project ? index.projects.get(page.project) : null;
    const file = page.file ? index.docs.get(page.file) : null;
    const draftPrivate = useChatStore((s) => s.draftPrivate);
    const [text, setText] = useState(() => project
        ? [t.bare('work.contextPrompt', { name: project.name }), project.next_step].filter(Boolean).join('\n\n')
        : t.bare('work.filePrompt'));
    const [docs, setDocs] = useState<string[]>(() => page.file ? [page.file] : []);
    const [keep, setKeep] = useState(true);
    const question = useRef<HTMLTextAreaElement>(null);
    const appended = useRef(false);
    useLayoutEffect(() => {
        const box = question.current;
        if (!appended.current || !box) return;
        appended.current = false;
        box.focus({ preventScroll: true });
        box.setSelectionRange(text.length, text.length);
        box.scrollTop = box.scrollHeight;
        box.scrollIntoView?.({ block: 'nearest' });
    }, [text]);
    const links = project?.links ?? EMPTY;
    const choices = useMemo(() => links.filter((l) => l.kind === 'document'), [links]);
    const { excerpts, error, retry } = useCollectedAnswers(links);
    const checking = useWorkStore(s => s.library !== 'ready');
    const invalid = docs.some((id) => {
        const doc = index.docs.get(id);
        return !doc || !readyFile(doc);
    });
    const include = (value: string, label: string, source?: string) => {
        const position = text.indexOf(value);
        const included = position !== -1;
        const insert = () => {
            if (included) {
                const box = question.current;
                // Focus scrolls to a caret but can leave a range offscreen.
                // First reveal the beginning, then extend the selection.
                if (!box) return;
                box.setSelectionRange(position, position);
                box.focus();
                box.setSelectionRange(position, position + value.length);
                box.scrollIntoView?.({ block: 'nearest' });
                return;
            }
            dirty(true);
            appended.current = true;
            setText((current) => [current.trimEnd(), value].filter(Boolean).join('\n\n'));
        };
        return <button type="button" className={'work-clip ' + (source ? 'work-answer' : 'work-secondary')}
            data-included={included || undefined} onClick={insert}>
            <small>{included ? <Check size={15} /> : <Plus size={15} />}
                {included ? t('work.showInQuestion') : label}</small>
            {source && <bdi className="work-clip-source">{source}</bdi>}
            <bdi className="work-clip-text" dir="auto">{value}</bdi>
        </button>;
    };
    // A refresh may remove the source while the user is mid-sentence.
    // Never drop the text or detach a selected file behind their back.
    if (!project && !page.file) return <p role="alert">{t('work.unavailable')}</p>;
    const hasSources = !!(project?.notes || choices.length || excerpts.size || error);
    const picture = project ? topic(project.name) : file && docs.length ? filePrint(file) : null;
    const title = project?.name || (file && docs.length ? visibleName(file.filename)
        : docs.length ? t('work.missingAttachment') : t('work.noFile'));
    return <section className="work-sheet work-brief" data-tone={tone(project?.id ?? page.file ?? '')}
        data-sources={hasSources || undefined}>
        <header className="work-brief-title">
            {picture && <span className="work-mini-print"><WorkPrint name={picture} title={project?.name ?? file?.filename} /></span>}
            <div>
                <span className="work-caption">{t('work.suggestContext')}</span>
                <h2><bdi>{title}</bdi></h2>
                {file && docs.length > 0 && <small><bdi>{visibleName(file.filepath)}</bdi></small>}
            </div>
        </header>
        <div className="work-compose">
            <div className="work-letter">
                <textarea ref={question} data-focus rows={hasSources ? 10 : 6}
                    aria-label={t('work.suggestContext')} dir="auto" value={text}
                    onChange={(e) => { dirty(true); setText(e.target.value); }} />
                <p className="work-hint">{t('work.chooseContext')}</p>
            </div>
            {hasSources && <div className="work-clips">
                {project?.notes && include(project.notes, t.bare('work.contextNotes'))}
                {!!choices.length && <WorkList items={choices} page={5}>
                    {(link) => {
                        const doc = index.docs.get(link.id);
                        const selected = docs.includes(link.id);
                        return <label key={link.id} className="work-choice">
                            <input type="checkbox" checked={selected} disabled={!selected && (!doc || !readyFile(doc) || checking)}
                                onChange={() => {
                                    dirty(true);
                                    setDocs(selected ? docs.filter((id) => id !== link.id) : [...docs, link.id]);
                                }} />
                            <SourceInfo link={link} />
                        </label>;
                    }}
                </WorkList>}
                {error && <button type="button" className="work-secondary" onClick={retry}>{t('work.reload')}</button>}
                {!!excerpts.size && <WorkList items={links.filter((l) => excerpts.get(linkKey(l)))} page={4}>
                    {(l) => <div key={linkKey(l)}>
                        {include(excerpts.get(linkKey(l))!, t.bare('work.includeExcerpt'),
                            titleOf(l, index) || t.bare('work.unavailable'))}
                    </div>}
                </WorkList>}
            </div>}
        </div>
        {project && !project.archived && !draftPrivate && <label className="work-choice">
            <input type="checkbox" checked={keep} onChange={() => setKeep(!keep)} />
            {t('work.collectChat')}
        </label>}
        {invalid && <div role="alert" className="work-status">
            <span>{t('work.unavailable')}</span>
            {page.file && <button type="button" className="work-secondary"
                onClick={() => { dirty(true); setDocs([]); }}>{t('work.continueWithout')}</button>}
        </div>}
        <div className="work-actions">
            <button type="button" className="work-primary" disabled={invalid || (!!docs.length && checking) || !text.trim()}
                onClick={() => prepare(text, docs, keep && !draftPrivate && !project?.archived ? project?.id : undefined)}>
                {t('work.toComposer')}<ArrowUpRight size={15} />
            </button>
            <button type="button" className="work-secondary" onClick={cancel}>{t('work.cancel')}</button>
        </div>
    </section>;
}
