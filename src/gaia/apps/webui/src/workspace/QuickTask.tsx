// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { MoreHorizontal, Plus, X } from 'lucide-react';
import { useT } from '../i18n/useT';
import { useWorkStore } from '../stores/workStore';
import type { WorkProject, WorkTask } from '../types/api.gen';
import { useDesk, type DeskActions } from './deskContext';
import { addTask, blankLine, canShow, days, forget, isHidden, useQuickLine, writeLine, type Line, type Unsaved } from './quickLine';
import { homeProject, localDay, newTask } from './taskModel';
import { sourceKey } from './workModel';

const HOME = '';

/** Write a task down without leaving the list. The box empties at once so
 * the next thought can follow, and a task that wasn't saved is kept. */
export function QuickTask({ project, projects, onAdded }: {
    project?: WorkProject;
    projects: WorkProject[];
    onAdded: (task: WorkTask, madeHome: boolean) => void;
}) {
    const t = useT();
    const { desk, index, navigate } = useDesk();
    const ready = useWorkStore(s => s.sessionsReady);
    const known = useQuickLine(s => s.known);
    const { title, day, picked } = useQuickLine(s => s.lines[project?.id ?? HOME]) ?? blankLine;
    const patch = (change: Partial<Line>) => writeLine(project?.id ?? HOME, change);
    const home = t.bare('work.task.inbox');
    // `ready` and `known` decide what canShow answers.
    const places = useMemo(() => desk.projects.filter(p => !p.archived && canShow(p, index)),
        [desk.projects, index, ready, known]); // eslint-disable-line react-hooks/exhaustive-deps
    const inbox = homeProject(places, home);
    const usual = useMemo(() => {
        const allowed = new Set(places.map(p => p.id));
        const last = (desk.tasks ?? []).filter(task => allowed.has(task.project_id))
            .reduce<WorkTask | undefined>((a, b) => a && a.created_at >= b.created_at ? a : b, undefined);
        return last?.project_id ?? (places.length === 1 ? places[0].id : inbox?.id ?? HOME);
    }, [desk.tasks, places, inbox]);
    const input = useRef<HTMLInputElement>(null);
    // Once My tasks exists, a choice made before it did means the real one.
    const chosen = picked === HOME ? inbox?.id ?? HOME : picked;
    const place = project?.id ?? (chosen !== undefined && (chosen === HOME || places.some(p => p.id === chosen)) ? chosen : usual);
    // A project the check hasn't cleared yet may be the right one, so any guess could misfile it.
    const waiting = !project && !places.some(p => p.id === chosen) && (!ready || index.library === 'checking')
        && desk.projects.some(p => !p.archived && !places.includes(p) && !p.links.some(link => index.restricted.has(sourceKey(link))));
    const plan = () => day === 'someday' ? null : localDay(Date.now(), day === 'tomorrow' ? 1 : 0);
    const add = async (event: FormEvent) => {
        event.preventDefault();
        const text = title.trim();
        input.current?.focus();
        if (!text || waiting) return;
        patch({ title: '' });
        const task = newTask(text, place || crypto.randomUUID(), plan());
        if (await addTask(task, home, index)) onAdded(task, place === HOME);
    };
    const label = t.bare('work.task.quick');
    return <form className="work-quick" onSubmit={e => void add(e)}>
        <Plus size={17} aria-hidden="true" />
        <input ref={input} dir={title ? 'auto' : undefined} maxLength={240} value={title} placeholder={label} aria-label={label}
            autoComplete="off" enterKeyHint="done" onChange={e => patch({ title: e.target.value })} />
        <span className="work-quick-options">
            <select aria-label={t.bare('work.task.when')} value={day} data-set={day !== 'someday' || undefined}
                onChange={e => patch({ day: e.target.value as Line['day'] })}>
                {days.map(key => <option key={key} value={key}>{t.bare(`work.task.${key}`)}</option>)}
            </select>
            {!project && (places.length > 1 || (places.length === 1 && !inbox)) &&
                <select aria-label={t.bare('work.kind.project')} value={place} onChange={e => patch({ picked: e.target.value })}>
                    {places.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                    {!inbox && <option value={HOME}>{home}</option>}
                </select>}
            {projects.length > 0 && <button type="button" className="btn-icon" aria-label={t('work.task.detailed')} title={t('work.task.detailed')}
                onClick={() => {
                    patch({ title: '' });
                    navigate({ view: 'task', project: project?.id, draft: { title: title.trim(), plan: plan() ?? '', project: waiting ? '' : place } });
                }}>
                <MoreHorizontal size={17} />
            </button>}
        </span>
        <button type="submit" className="work-primary" disabled={!title.trim() || waiting}>{t('work.task.submit')}</button>
    </form>;
}

/** Most saves are done before anyone could read this. */
const SLOW_MS = 600;
function Saving({ titles }: { titles: string[] }) {
    const t = useT();
    const [slow, setSlow] = useState(false);
    const busy = titles.length > 0;
    useEffect(() => {
        if (!busy) return;
        const timer = window.setTimeout(() => setSlow(true), SLOW_MS);
        return () => { window.clearTimeout(timer); setSlow(false); };
    }, [busy]);
    return busy && slow ? <div role="status" className="work-status"><span>{t('work.task.saving', { title: titles.join(' · ') })}</span></div> : null;
}

/** Shown on every My work page: the save can fail after its list has closed. */
export function UnsavedTasks({ desk, index, project, onSettled }: Pick<DeskActions, 'desk' | 'index'> & {
    project?: string; onSettled: () => void;
}) {
    const t = useT();
    const unsaved = useQuickLine(s => s.unsaved);
    const saving = useQuickLine(s => s.saving);
    // A lost reply can still have reached the disk. A reload shows that.
    const landed = (item: Unsaved) => !!item.task && !!desk.tasks?.some(task => task.id === item.id);
    useEffect(() => unsaved.filter(landed).forEach(item => forget(item.id)));
    const missing = unsaved.filter(item => !landed(item));
    const homeOf = (item: Unsaved) => desk.projects.find(p => p.id === item.project_id);
    const named = (item: Unsaved) => {
        const home = homeOf(item);
        return home ? home.id === project || canShow(home, index) : !item.hidden;
    };
    // Remember this while the project is here to ask. It can be deleted before the message is read.
    useEffect(() => {
        const late = unsaved.filter(item => !item.hidden && isHidden(item.project_id, index)).map(item => item.id);
        if (late.length) useQuickLine.setState(s => ({ unsaved: s.unsaved.map(item => late.includes(item.id) ? { ...item, hidden: true } : item) }));
    }, [unsaved, index, desk]);
    const canRetry = (item: Unsaved) => !!item.task && (!item.hidden || homeOf(item)?.archived === false);
    const message = (item: Unsaved) => {
        if (!homeOf(item) && !canRetry(item)) return t('work.task.projectGone');
        if (!named(item)) return t('work.task.hiddenNotSaved');
        const gone = item.edit && !desk.tasks?.some(task => task.id === item.id);
        return t(gone ? 'work.task.gone' : item.task ? 'work.task.notAdded' : 'work.task.notSaved', { title: item.title });
    };
    const again = async (item: Unsaved) => {
        onSettled();
        if (await addTask(item.task!, item.home!, index, item.hidden)) onSettled();
    };
    return <><Saving titles={saving.filter(named).map(item => item.title)} />{missing.map(item => <div key={item.id} role="alert" className="work-status">
        <span>{message(item)}</span>
        <span className="work-actions">
            {canRetry(item) && <button type="button" className="work-secondary" onClick={() => void again(item)}>{t('agentNotice.retry')}</button>}
            <button type="button" className="btn-icon-sm" aria-label={t('work.dismiss')}
                onClick={() => { forget(item.id); onSettled(); }}><X size={15} /></button>
        </span>
    </div>)}</>;
}
