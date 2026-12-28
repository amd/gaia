// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName } from '../utils/calendarApproval.core';
import { useMemo, useState } from 'react';
import { ArrowUpRight, FileText } from 'lucide-react';
import { useT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';
import type { WorkLink } from '../types/api.gen';
import { useDesk, type Page } from './deskContext';
import { useCollectedAnswers } from './Exchanges';
import { SourceInfo, WorkList } from './WorkParts';
import { linkKey, readyFile } from './workModel';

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
    const links = project?.links ?? EMPTY;
    const choices = useMemo(() => links.filter((l) => l.kind === 'document'), [links]);
    const { excerpts, error, retry } = useCollectedAnswers(links);
    const invalid = docs.some((id) => {
        const doc = index.docs.get(id);
        return !doc || !readyFile(doc);
    });
    const add = (value: string) => {
        dirty(true);
        setText((current) => [current.trimEnd(), value].filter(Boolean).join('\n\n'));
    };
    if (!project && !file) return <p role="alert">{t('work.unavailable')}</p>;
    return <section className="work-sheet work-brief">
        <span className="work-caption">{t('work.suggestContext')}</span>
        <h2><bdi>{project?.name || (file && visibleName(file.filename))}</bdi></h2>
        {file && <small><bdi>{visibleName(file.filepath)}</bdi></small>}
        <p className="work-hint">{t('work.chooseContext')}</p>
        <textarea data-focus rows={6} aria-label={t('work.suggestContext')} dir="auto" value={text}
            onChange={(e) => { dirty(true); setText(e.target.value); }} />
        {project?.notes && <button className="work-secondary" type="button"
            disabled={text.includes(project.notes)} onClick={() => add(project.notes)}>
            <FileText size={15} />{t('work.contextNotes')}
        </button>}
        {!!choices.length && <WorkList items={choices} page={5}>
            {(link) => {
                const doc = index.docs.get(link.id);
                const selected = docs.includes(link.id);
                return <label key={link.id} className="work-choice">
                    <input type="checkbox" checked={selected} disabled={!selected && (!doc || !readyFile(doc))}
                        onChange={() => {
                            dirty(true);
                            setDocs(selected ? docs.filter((id) => id !== link.id) : [...docs, link.id]);
                        }} />
                    <SourceInfo link={link} />
                </label>;
            }}
        </WorkList>}
        {error && <button className="work-secondary" onClick={retry}>{t('work.reload')}</button>}
        {!!excerpts.size && <WorkList items={links.filter((l) => excerpts.get(linkKey(l)))} page={4}>
            {(l) => {
                const content = excerpts.get(linkKey(l))!;
                return <button key={linkKey(l)} type="button" className="work-answer" disabled={text.includes(content)}
                    onClick={() => add(content)}>
                    <small>+ {t('work.includeExcerpt')}</small><bdi>{content}</bdi>
                </button>;
            }}
        </WorkList>}
        {project && !project.archived && !draftPrivate && <label className="work-choice">
            <input type="checkbox" checked={keep} onChange={() => setKeep(!keep)} />
            {t('work.collectChat')}
        </label>}
        {invalid && <p role="alert">{t('work.unavailable')}</p>}
        <div className="work-actions">
            <button type="button" className="work-primary" disabled={invalid || !text.trim()}
                onClick={() => prepare(text, docs, keep && !draftPrivate && !project?.archived ? project?.id : undefined)}>
                {t('work.toComposer')}<ArrowUpRight size={15} />
            </button>
            <button type="button" className="work-secondary" onClick={cancel}>{t('work.cancel')}</button>
        </div>
    </section>;
}
