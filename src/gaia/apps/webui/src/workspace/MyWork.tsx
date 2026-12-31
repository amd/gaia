// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Archive, ArrowLeft, BookOpen, ListChecks, Eye, Files, MessagesSquare, Lightbulb, Search, X } from 'lucide-react';
import { InfoBubble } from '../components/InfoBubble';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import { useT } from '../i18n/useT';
import { useMemoryStatus } from '../hooks/useMemoryStatus';
import { useChatStore } from '../stores/chatStore';
import { useScheduleStore } from '../stores/scheduleStore';
import { onLeaveWork, useWorkStore, type WorkRequest, type WorkTab } from '../stores/workStore';
import { DeskContext, useDesk, type DeskActions, type ListPlace, type Page } from './deskContext';
import { useActivity, useSources, useWorkTime } from './useWork';
import { isChat, searchableProject, watchState } from './workModel';
import { ChooseProject, ProjectBook, ProjectEditor, Projects } from './Projects';
import { WatchEditor, Watching } from './Watching';
import { Tasks } from './Tasks';
import { UnsavedTasks } from './QuickTask';
import { canShow, useQuickLine } from './quickLine';
import { TaskEditor } from './TaskEditor';
import { WorkChats } from './WorkChats';
import { Titled } from './WorkParts';
import { Creations } from './Creations';
import { WorkSearch } from './WorkSearch';
import { Brief } from './Brief';
import './MyWork.css';

const tabs = [
    ['projects', BookOpen], ['tasks', ListChecks], ['creations', Files], ['chats', MessagesSquare], ['watching', Eye], ['archive', Archive],
] as const;

function firstPage(request: WorkRequest | null): Page {
    if (request?.file) return { view: 'brief', file: request.file };
    if (request?.project) return { view: 'project', id: request.project };
    if (request?.group) return { view: 'edit', group: request.group };
    if (request?.add) return { view: 'choose', link: request.add };
    if (request?.watch) return { view: 'watch', source: request.watch };
    if (request?.preferences) return { view: 'options' };
    return { view: 'list', tab: request?.tab ?? 'projects' };
}

function Preferences() {
    const { desk, learn, save, saving, notice } = useDesk();
    const t = useT();
    return (
        <section className="work-sheet">
            <Titled help={t('work.explain')}>{t('work.options')}</Titled>
            {(['personal', 'examples', 'hidden'] as const).map((mode) => (
                <label className="work-choice" key={mode}>
                    <input type="radio" name="ideas" checked={desk.mode === mode} disabled={saving}
                        onChange={() => void save((d) => ({ ...d, mode }))} />
                    <span>{t(`work.mode.${mode}`)}
                        {mode === 'personal' && !learn && <small>{t('work.noMemory')}</small>}
                    </span>
                </label>
            ))}
            <div className="work-actions"><button type="button" className="work-secondary" disabled={saving || !desk.choices.length && !desk.dismissed.length}
                onClick={async () => {
                    if (await save((d) => ({ ...d, choices: [], dismissed: [] }))) notice(t('work.resetDone'));
                }}>{t('work.reset')}</button>
                <InfoBubble label={t('settings.model.howItWorks')}>{t('work.resetHelp')}</InfoBubble></div>
        </section>
    );
}

function content(page: Page) {
    switch (page.view) {
        case 'project': return <ProjectBook id={page.id} />;
        case 'task': return <TaskEditor page={page} />;
        case 'edit': return <ProjectEditor page={page} />;
        case 'choose': return <ChooseProject link={page.link} />;
        case 'watch': return <WatchEditor source={page.source} shelve={page.shelve} />;
        case 'options': return <Preferences />;
        case 'brief': return <Brief page={page} />;
        case 'list':
            switch (page.tab) {
                case 'archive': return <Projects archived />;
                case 'projects': return <Projects />;
                case 'tasks': return <Tasks />;
                case 'chats': return <WorkChats />;
                case 'creations': return <Creations />;
                case 'watching': return <Watching />;
            }
    }
}

const FIELD = ':is(input, textarea, select)';

export function MyWork({ onOpen, onPrepare, onDraft }: {
    onOpen: (id: string) => void;
    onPrepare: (text: string, docs: string[], project?: string) => boolean;
    /** Go back to the unsent new chat. */
    onDraft?: () => void;
}) {
    const t = useT();
    const { desk, request, saving, loading, problem, library, load, startFresh, save, close, held, reveal } = useWorkStore();
    const ready = useWorkStore((s) => s.sessionsReady);
    const [trail, setTrail] = useState<Page[]>(() => [firstPage(request)]);
    const page = trail[trail.length - 1];
    const previous = trail[trail.length - 2];
    // Each screen can have a different return point. Do not keep hidden
    // lists, DOM nodes or search excerpts alive while reading a detail.
    const [places] = useState(() => new WeakMap<Page, ListPlace>());
    const [returnTo, setReturnTo] = useState<ListPlace | undefined>(() =>
        request?.project && request.task ? { id: 'task:' + request.task, action: 'edit-task' } : undefined);
    const finishReturn = useCallback(() => setReturnTo(undefined), []);
    const index = useSources();
    const active = useActivity();
    const now = useWorkTime(desk);
    const dialog = useRef<HTMLDivElement>(null);
    const body = useRef<HTMLDivElement>(null);
    const search = useRef<HTMLInputElement>(null);
    const [text, setText] = useState('');
    const [everywhere, setEverywhere] = useState(() => !request?.tab || request.tab === 'projects');
    const across = page.view === 'list' && everywhere && !!text.trim();
    const searchLabel = page.view === 'list' && !everywhere
        ? t.bare('work.searchIn', { area: t.bare(`work.tab.${page.tab}`) }) : t.bare('work.search');
    const [status, setStatus] = useState('');
    const [editing, setEditing] = useState(false);
    const [confirm, setConfirm] = useState<{ go: () => void } | null>(null);
    const { memory: setting, checking: checkingMemory, retry: retryMemory } = useMemoryStatus();
    const memory = checkingMemory ? null : setting;
    // Wait on first open only. A later check can hide a proposal without
    // unmounting a project form and dropping the user's unsaved changes.
    const checked = useRef<Page | null>(null);
    const privateChat = useChatStore((s) => s.draftPrivate || !!s.sessions.find((c) => c.id === s.currentSessionId)?.private);
    // Where Back goes: the list, or the project this page was opened from.
    const book = previous?.view === 'project' ? index.projects.get(previous.id) : undefined;
    const from = previous?.view === 'list' ? t.bare('work.title') : book && canShow(book, index) ? book.name : undefined;
    const changed = useMemo(() => desk?.watches.some((w) => {
        const state = watchState(w, index, now);
        return state === 'changed' || state === 'due';
    }), [desk, index, now]);
    useEffect(() => {
        if (!useWorkStore.getState().desk) void load();
    }, [load]);
    useEffect(() => {
        if (desk && ready && index.library === 'ready') {
            useQuickLine.setState({ known: desk.projects.filter(p => searchableProject(p, index)).map(p => p.id) });
        }
    }, [desk, ready, index]);
    // Where the person was typing when asked about unsaved edits.
    const place = useRef<HTMLElement | null>(null);
    const field = useRef<HTMLElement | null>(null);
    const kept = useRef(false);
    const keep = () => { kept.current = true; setConfirm(null); };
    const ask = (go: () => void) => {
        if (!editing) return go();
        const at = document.activeElement as HTMLElement | null;
        if (!confirm) place.current = at && at !== body.current && body.current?.contains(at) ? at : field.current;
        setConfirm({ go });
    };
    useLayoutEffect(() => {
        const back = kept.current;
        kept.current = false;
        if (!back || document.activeElement !== document.body) return;
        const usable = [place.current, field.current].find(el => el?.isConnected && el.matches(':enabled'))
            ?? body.current?.querySelector<HTMLElement>(`form ${FIELD}:enabled`);
        usable?.focus({ preventScroll: true });
    }, [confirm]);
    const guard = (go: () => void) => { if (!saving) ask(go); };
    const leaving = useRef(ask);
    leaving.current = ask;
    useEffect(() => onLeaveWork(go => leaving.current(go)), []);
    const navigate = useCallback((next: Page, replace = false) => {
        setEditing(false);
        setConfirm(null);
        setStatus('');
        if (next.view === 'list') {
            setText('');
            setEverywhere(next.tab === 'projects');
        }
        setTrail((old) => {
            if (next.view === 'list') return [next];
            const path = replace ? old.slice(0, -1) : old;
            if (next.view === 'project') {
                const existing = path.findIndex((p) => p.view === 'project' && p.id === next.id);
                if (existing !== -1) return path.slice(0, existing + 1);
            }
            return [...path, next];
        });
    }, []);
    const back = () => {
        setConfirm(null);
        setEditing(false);
        setStatus('');
        if (trail.length === 1) close();
        else {
            setReturnTo(places.get(previous));
            places.delete(previous);
            setTrail(trail.slice(0, -1));
        }
    };
    const exit = () => confirm ? keep() : guard(back);
    useFocusTrap(dialog, true);
    // Completing the last follow-up removes the shortcut that opened us.
    // Leave the cursor in the draft if that control is no longer present.
    useDialogFocus(dialog, true, () => search.current, () =>
        document.querySelector<HTMLElement>('.composer-input:not(:disabled)') ??
        document.querySelector<HTMLElement>('.sb-nav-item[data-destination="my-work"]'));
    useEscapeToClose(true, exit);
    // When returning to search, the matches can arrive after the screen.
    // Any new interaction takes precedence over the pending return.
    const returningToResults = !!returnTo?.creation || (page.view === 'list' && (across || page.tab === 'chats') &&
        returnTo?.id.startsWith('chat:'));
    // Ownership can hide an earlier project, file or watch while checking,
    // changing the page even for a row with no files of its own.
    const waitForLibrary = page.view === 'list' && !!text.trim() && !returningToResults && index.library === 'checking';
    useLayoutEffect(() => {
        if (!returnTo) return;
        if (!returningToResults && !waitForLibrary) return finishReturn();
        window.addEventListener('blur', finishReturn);
        return () => window.removeEventListener('blur', finishReturn);
    }, [returnTo, returningToResults, waitForLibrary, finishReturn]);
    const first = useRef(true);
    const turned = useRef(0);
    useLayoutEffect(() => {
        turned.current = performance.now();
        if (first.current) { first.current = false; return; }
        // The list restores a matching button during this commit. A deleted
        // or now-private result leaves focus in the ordinary search box.
        if (returnTo && body.current?.querySelector('.work-bookmark:focus-within')) return;
        body.current?.scrollTo?.({ top: 0 });
        // Tasks open ready to write one down.
        const line = page.view === 'list' && page.tab === 'tasks' && !returnTo
            ? body.current?.querySelector<HTMLElement>('.work-quick input') : null;
        const focus = line ?? search.current ?? body.current?.querySelector<HTMLElement>('[data-focus]') ?? body.current;
        focus?.focus({ preventScroll: true });
    }, [page]);
    const openChat: DeskActions['openChat'] = (link) => {
        const store = useChatStore.getState();
        if ((held || (!store.currentSessionId && store.draftDocumentIds.length)) && link.id !== store.currentSessionId) return setStatus(t('work.holdFiles'));
        if (!store.sessions.some((s) => s.id === link.id && isChat(s))) return setStatus(t('work.unavailable'));
        reveal(link.message_id ? link : null);
        close();
        onOpen(link.id);
    };
    const prepare: DeskActions['prepare'] = (prompt, docs, project) => {
        if (held) return setStatus(t('work.holdFiles'));
        if (onPrepare(prompt, docs, project)) close();
        else setStatus(t('work.occupied'));
    };
    const schedule: DeskActions['schedule'] = (prompt, name) => {
        const schedules = useScheduleStore.getState();
        if (prompt && !schedules.draft) schedules.setDraft({ prompt, when: '', name: name ?? '' });
        close();
        useChatStore.getState().setShowSchedules(true);
    };
    const actions: DeskActions | null = desk && {
        desk, index, active, now, query: text.trim(), save, saving, navigate,
        returnTo: waitForLibrary ? undefined : returnTo, returnFilter: returnTo?.filter,
        finishReturn, remember: place => places.set(page, place),
        dirty: setEditing, cancel: exit, finish: back, openChat, prepare, schedule, notice: setStatus, learn: ready && memory === 'on' && !privateChat,
    };
    const proposal = page.view === 'edit' && !!page.group;
    if (proposal && actions?.learn) checked.current = page;
    const gateGroup = proposal && !actions?.learn;
    const checking = memory === null || (!ready && memory === 'on' && !privateChat);
    const select = (tab: WorkTab) => {
        setEverywhere(false);
        setStatus('');
        setTrail([{ view: 'list', tab }]);
    };
    return (
        <div ref={dialog} className="modal-overlay work-overlay" role="dialog" aria-modal="true"
            aria-label={t('work.title')} onClick={(e) => { if (e.target === e.currentTarget) guard(close); }}>
            <div className="modal-panel work-panel" onClickCapture={() => places.delete(page)}
                onPointerDownCapture={returnTo && finishReturn} onKeyDownCapture={returnTo && finishReturn}
                onWheelCapture={returnTo && finishReturn}
                onFocusCapture={returnTo && (e => { if (e.target !== search.current && e.target !== body.current) finishReturn(); })}>
                <header className="work-head" data-inside={page.view !== 'list' || undefined}>
                    {page.view !== 'list' && (from
                        ? <button className="work-way" aria-label={t.bare('settings.backTo', { section: from })} onClick={exit}>
                            <ArrowLeft size={18} /><bdi>{from}</bdi>
                        </button>
                        : <button className="btn-icon" aria-label={t('work.back')} onClick={exit}><ArrowLeft size={18} /></button>)}
                    <h1 className={from ? 'visually-hidden' : undefined}>{t('work.title')}</h1>
                    {page.view === 'list' && <label className="work-search">
                        <Search size={16} />
                        <input ref={search} aria-label={searchLabel} placeholder={searchLabel}
                            type="search" maxLength={240} value={text}
                            onKeyDown={(e) => {
                                // The first Escape empties the search. The next one closes the window.
                                if (e.key === 'Escape' && text && !confirm && !e.nativeEvent.isComposing) {
                                    e.preventDefault();
                                    setText('');
                                    return;
                                }
                                if (!across || e.key !== 'ArrowDown' || e.nativeEvent.isComposing) return;
                                const firstHit = body.current?.querySelector<HTMLButtonElement>('.work-found button.work-main:enabled');
                                if (firstHit) {
                                    e.preventDefault();
                                    firstHit.focus();
                                }
                            }}
                            onChange={(e) => {
                                if (returnTo) finishReturn();
                                setText(e.target.value);
                                body.current?.scrollTo?.({ top: 0 });
                            }} />
                    </label>}
                    {page.view !== 'options' && <button className="btn-icon" onClick={() => guard(() => navigate({ view: 'options' }))}
                        aria-label={t('work.options')} title={t('work.options')}><Lightbulb size={17} /></button>}
                    <button className="btn-icon" aria-label={t('work.close')} onClick={() => guard(close)}><X size={18} /></button>
                </header>
                {page.view === 'list' && <nav className="work-tabs" aria-label={t('work.title')}>
                    {text.trim() && <button type="button" aria-current={across ? 'page' : undefined}
                        onClick={() => { setEverywhere(true); body.current?.scrollTo?.({ top: 0 }); }}>
                        <Search size={16} />
                        {t.bare('work.filter.all')}
                    </button>}
                    {tabs.map(([tab, Icon]) => <button type="button" key={tab} aria-current={!across && page.tab === tab ? 'page' : undefined}
                        onClick={() => select(tab)}>
                        <span className="work-tab-icon"><Icon size={16} />
                            {tab === 'watching' && changed && <span className="work-dot" role="img" aria-label={t('work.reason.changed')} />}
                        </span>{t.bare(`work.tab.${tab}`)}
                    </button>)}
                </nav>}
                {library === 'failed' && <div role="alert" className="work-status">
                    <span>{t('work.libraryFailed')}</span>
                    <button type="button" className="work-secondary"
                        onClick={() => window.dispatchEvent(new Event('gaia:check-work-files'))}>{t('agentNotice.retry')}</button>
                </div>}
                {problem && <div role="alert" className="work-status">
                    <span>{t(`work.problem.${problem}`)}</span>
                    <button type="button" className="work-secondary" onClick={() => void load()} disabled={loading}>{t('work.reload')}</button>
                    {problem === 'unreadable' && <button type="button" className="work-secondary" onClick={() => void startFresh()} disabled={loading}>{t('work.startFresh')}</button>}
                </div>}
                {actions && <UnsavedTasks desk={actions.desk} index={actions.index} project={page.view === 'project' ? page.id : page.view === 'task' ? page.project : undefined} onSettled={() => requestAnimationFrame(() => {
                    if (document.activeElement !== document.body) return;
                    (body.current?.querySelector<HTMLElement>('.work-quick input') ?? body.current)?.focus({ preventScroll: true });
                })} />}
                {status && <div role="status" className="work-status">
                    <span>{status}</span>
                    {status === t('work.occupied') && <button type="button" className="work-secondary" onClick={() => guard(() => {
                        close();
                        if (useChatStore.getState().currentSessionId) onDraft?.();
                    })}>{t('work.openDraft')}</button>}
                    <button className="btn-icon-sm" onClick={() => setStatus('')} aria-label={t('work.dismiss')}><X size={15} /></button>
                </div>}
                {confirm && <div className="work-status" role="alert">
                    <span>{t('work.unsaved')}</span>
                    <button type="button" className="work-secondary" onClick={keep}>{t('work.keepEditing')}</button>
                    <button type="button" className="work-secondary" onClick={() => {
                        setEditing(false);
                        setConfirm(null);
                        confirm.go();
                    }}>{t('work.discard')}</button>
                </div>}
                <div className="work-body" ref={body} tabIndex={-1} onFocusCapture={e => { if (e.target.matches(FIELD)) field.current = e.target; }}>
                    {gateGroup && checking && <p role="status">{t('work.loading')}</p>}
                    {gateGroup && !checking && <div className="work-status" role="alert">
                        <span>{t(memory === 'unknown' ? 'work.memoryFailed' : 'work.noMemory')}</span>
                        <button type="button" className="work-secondary" onClick={retryMemory}>{t('agentNotice.retry')}</button>
                    </div>}
                    {(!gateGroup || checked.current === page) && (actions ? <DeskContext.Provider value={actions}>
                        <div className="work-page" key={page.view === 'list' ? page.tab : page.view}
                            // The second press of a double-click on the last page is not meant for this one.
                            onClickCapture={e => { if (e.detail > 1 && performance.now() - turned.current < 600) { e.preventDefault(); e.stopPropagation(); } }}
                            inert={page.view === 'project' && saving || undefined} aria-busy={saving}>
                            {page.view === 'list' && actions.query && !ready
                                ? <p className="work-hint" role="status">{t('work.chatRefresh')}</p>
                                : across ? <WorkSearch key={actions.query} /> : content(page)}
                        </div>
                    </DeskContext.Provider> : loading && <p role="status">{t('work.loading')}</p>)}
                </div>
            </div>
        </div>
    );
}
