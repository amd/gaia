// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName } from '../utils/calendarApproval.core';
import { memo, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import {
    ArrowUpRight, Bell, CalendarClock, Check, ChevronDown, ChevronLeft, Eye, FolderPlus, History, Lightbulb, MessageCircleQuestion,
    MessageSquareText, MoreHorizontal, PencilLine, Shield, Shuffle, Undo2, X,
} from 'lucide-react';
import { TryChips, starterChoices } from '../components/TryChips';
import { useCardOrder } from '../hooks/useCardOrder';
import { plainTranslator, useT } from '../i18n/useT';
import type { MessageKey } from '../i18n/registry';
import { dateLocale } from '../i18n/translator';
import { useChatStore } from '../stores/chatStore';
import { useWorkStore } from '../stores/workStore';
import type { StartCard } from '../types';
import type { WorkDesk } from '../types/api.gen';
import { durationMs, prefersReducedMotion } from '../utils/motion';
import { WorkPrint } from './WorkPrint';
import { chatTag, completedKey, isChat, readyFile, sourceKey, stamp, type Suggestion } from './workModel';
import { suggestions } from './suggestions';
import { useActivity, useSources, useWorkTime } from './useWork';
import './DayCards.css';

interface Props {
    cards?: StartCard[];
    onPick: (prompt: string) => void;
    onOpen: (id: string) => void;
    personal: boolean;
    checkingMemory: boolean;
    blocked: boolean;
    writing: boolean;
    disabled: boolean;
    pending: boolean;
}

type Hand = number | 'examples';

// Typing changes the draft, but the hand only needs to redraw when its inputs change.
export const DayCards = memo(function DayCards(props: Props) {
    // Hiding the window or turning Memory off discards personal sources.
    const [offset, setOffset] = useState<Hand>(0);
    const desk = useWorkStore((s) => s.desk);
    const ready = useWorkStore((s) => s.sessionsReady);
    const { onPick, cards, pending, disabled } = props;
    if (desk?.mode === 'hidden') return null;
    if (!desk || !ready || desk.mode === 'examples' || !props.personal || disabled || pending) {
        return <TryChips onPick={onPick} cards={cards} disabled={disabled} pending={pending} compact={props.writing} />;
    }
    return <PersonalCards {...props} desk={desk} offset={offset} setOffset={setOffset} />;
});

interface Card {
    id: string;
    title: string;
    topic: string;
    label: string;
    why: string;
    suggestion?: Suggestion;
    prompt?: string;
    days?: string[];
}

function illustration(s: Suggestion, i: number, ideas: Suggestion[]) {
    if (s.kind === 'group' || (s.print === 'conversation' &&
        (s.kind === 'project' || (s.kind === 'watch' && s.id.startsWith('project:'))))) return 'collection';
    if (s.print === 'invoice') {
        // Give each invoice in a hand its own picture, even after reordering.
        let previous = 0;
        for (let j = i - i % 3; j < i; j++) if (ideas[j].print === 'invoice') previous++;
        if (previous) return previous === 1 ? 'ledger' : 'statement';
    }
    return s.kind === 'repeat' ? s.id : s.print;
}

/** Hand the paper to the composer or open it into the conversation. The
 * animation never holds up navigation, sends text or touches a real file. */
function takeCard(button: HTMLElement, opening: boolean) {
    const paper = button.closest('.day-paper')?.querySelector<SVGElement>('.day-art svg');
    if (prefersReducedMotion() || !paper?.animate) return;
    const rect = paper.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return;
    const ghost = paper.cloneNode(true) as SVGElement;
    const style = getComputedStyle(paper);
    const start = { width: rect.width + 'px', height: rect.height + 'px', left: rect.left + 'px', top: rect.top + 'px' };
    ghost.classList.add('day-taken');
    Object.assign(ghost.style, start, { color: style.color, backgroundColor: style.backgroundColor });
    ghost.setAttribute('aria-hidden', 'true');
    document.body.append(ghost);
    const input = button.closest('.new-chat')?.querySelector('textarea')?.getBoundingClientRect();
    const dx = (input ? input.left + input.width / 2 : innerWidth / 2) - rect.left - rect.width / 2;
    const dy = (input ? input.bottom : rect.top - 120) - rect.top - rect.height / 2;
    const fly = ghost.animate([
        { transform: 'none', opacity: 1 },
        { transform: 'translateY(-10px) rotate(-3deg)', opacity: .96, offset: .21 },
        { transform: 'translate(' + dx + 'px, ' + dy + 'px) scale(' + (opening ? 1.26 : .32) + ')', opacity: 0 },
    ], { duration: durationMs('--duration-slow'), easing: 'cubic-bezier(.26,.03,.16,1)' });
    fly.onfinish = fly.oncancel = () => ghost.remove();
}

function PersonalCards({ desk, checkingMemory, cards = [], onPick, onOpen, blocked, writing, offset, setOffset }: Props & {
    desk: WorkDesk;
    offset: Hand;
    setOffset: (hand: Hand) => void;
}) {
    const t = useT();
    const index = useSources('cards');
    const activity = useActivity();
    const now = useWorkTime(desk);
    const open = useWorkStore((s) => s.open);
    const save = useWorkStore((s) => s.save);
    const problem = useWorkStore((s) => s.problem);
    const [fold, setFold] = useState<boolean>();
    const folded = fold ?? writing;
    const handId = useId();
    const [flip, setFlip] = useState<string>();
    const [undo, setUndo] = useState<string[]>();
    const [notice, setNotice] = useState<MessageKey>();
    const [choices] = useState(desk.choices);
    // A deliberate choice to reopen the cards lasts for the current draft.
    useEffect(() => { setFold(undefined); setFlip(undefined); }, [writing]);
    // Let the choice influence the next visit. Keep this hand steady while composing.
    // A chat or draft can change in another window between wake-ups.
    const ranked = useMemo(() => suggestions(index, { ...desk, choices }, activity, Math.max(now, Date.now())),
        [index, activity, desk, now, choices]);
    // Rechecking permission can preserve a visible hand, never introduce
    // a new title or disclose a different set of routine sources.
    const confirmed = useRef<{ ideas: Suggestion[]; titles: Map<string, string> }>({ ideas: [], titles: new Map() });
    useLayoutEffect(() => {
        if (checkingMemory) return;
        const titles = new Map<string, string>();
        for (const idea of ranked) {
            for (const id of idea.previous ?? []) {
                const chat = index.chats.get(id);
                if (chat) titles.set(id, chat.title);
            }
        }
        confirmed.current = { ideas: ranked, titles };
    }, [checkingMemory, ranked, index]);
    const ideas = checkingMemory ? confirmed.current.ideas.filter(old => ranked.some(s =>
        s.key === old.key && s.reason === old.reason && s.title === old.title && s.detail === old.detail &&
        s.previous?.length === old.previous?.length && !s.previous?.some((id, i) =>
            id !== old.previous?.[i] || index.chats.get(id)?.title !== confirmed.current.titles.get(id)))) : ranked;
    const defaults = starterChoices(cards, t);
    const more = useRef<HTMLButtonElement>(null);
    const toggle = useRef<HTMLButtonElement>(null);
    // Another window can remove a source or answer a request. Only
    // restore focus if this control was focused and nothing took its place.
    const restoreFocus = useCallback((button: HTMLButtonElement | null) => {
        if (!button) return;
        return () => {
            if (document.activeElement !== button) return;
            const back = button.closest('.day-paper')?.querySelector<HTMLButtonElement>('.day-turn');
            queueMicrotask(() => {
                if (document.activeElement !== document.body) return;
                (back?.isConnected ? back : toggle.current)?.focus({ preventScroll: true });
            });
        };
    }, []);
    const deck: Card[] = ideas.map((s, i) => ({
        id: s.kind === 'chat' && s.previous ? 'week:' + s.key : s.key,
        topic: illustration(s, i, ideas),
        days: s.kind === 'chat' ? s.previous?.map(id =>
            new Date(stamp(index.chats.get(id)?.updated_at ?? null)).toLocaleDateString(dateLocale(t), { day: 'numeric' })) : undefined,
        title: s.kind === 'repeat' ? t.bare(('work.again.' + s.id) as MessageKey) : s.title || t.bare('work.watchDue'),
        prompt: s.kind === 'repeat' ? t.bare(('work.prompt.' + s.id) as MessageKey) : undefined,
        label: s.agenda === 'late' ? t.bare('work.task.late') :
            s.agenda === 'plan' ? t.bare('work.task.onPlan') :
            s.agenda === 'today' && s.deadline !== undefined ? t.bare('work.task.dueOn', {
                when: new Date(s.deadline).toLocaleTimeString(dateLocale(t), { hour: 'numeric', minute: '2-digit' }),
            }) :
            s.reason === 'input' && activity.awaiting[s.id] === 'permission' ? t.bare('row.status.waiting') :
            s.reason === 'input' && activity.awaiting[s.id] === 'question' ? t.bare('row.status.question') :
            s.kind === 'watch' && s.count && s.count > 1 ? t('work.sourceChanges', { count: s.count }) :
            s.weekly && s.kind === 'repeat' ? t.bare('work.weekly') :
            s.reason === 'due' && new Date(s.at).toDateString() !== new Date(now).toDateString()
                ? t.bare('work.state.due') : t.bare(`work.reason.${s.reason}`),
        why: s.weekly ? t.bare(s.kind === 'chat' ? 'work.why.twoDates' : 'work.why.weekly') : t.bare(`work.why.${s.reason}`),
        suggestion: s,
    }));
    defaults.forEach((d, i) => deck.push({
        id: 'example:' + i + ':' + d.topic, topic: d.topic, title: d.title, prompt: d.prompt,
        label: t.bare('work.reason.example'), why: d.preview,
    }));
    // Let a single reminder fill the row. Examples have a hand of their
    // own so an unrelated prompt never competes with real work.
    const hands = Math.ceil(ideas.length / 3) + 1;
    const hand = offset === 'examples' ? hands - 1 : Math.min(offset, hands - 1);
    const start = Math.min(hand * 3, ideas.length);
    const size = start < ideas.length ? Math.min(3, ideas.length - start) : 3;
    const ids = deck.slice(start, start + size).map(c => c.id + ':' + (c.suggestion?.reason ?? 'example'));
    const { order, cardEvents, reset } = useCardOrder(ids);
    const shown = order.map((i) => deck[start + i]);
    // Never reopen the back of a card that left the hand. A pending Memory
    // check can briefly withhold a card without removing the source.
    const gone = !checkingMemory && flip && !shown.some(card => card.id === flip);
    useEffect(() => { if (gone) setFlip(undefined); }, [gone]);
    const reasons = shown.map((c) => c.suggestion?.reason);
    const observation = () => {
        if (shown.some(c => c.suggestion?.reason === 'input' && activity.awaiting[c.suggestion.id] === 'permission')) {
            return t('work.today.permission');
        }
        if (reasons.includes('input')) return t('work.today.input');
        // Three different reasons need one plain heading. Each card says its own.
        const kinds = new Set(reasons);
        if (kinds.size > 1 && ['due', 'changed', 'task'].some(r => kinds.has(r as typeof reasons[number]))) return t('work.today.mixed');
        if (reasons.includes('due')) return t('work.today.due');
        if (reasons.includes('changed')) return t('work.today.changed');
        if (reasons.includes('task')) return t('work.today.task');
        if (hand > 0) return t('work.anotherDeal');
        if (reasons.includes('draft')) return t(reasons.includes('finished') ? 'work.today.resultDraft' : 'work.today.draft');
        const results = reasons.filter(reason => reason === 'finished').length;
        if (results) return t(results === 1 ? 'work.today.finished' : 'work.today.results');
        if (reasons.includes('next')) return t('work.today.next');
        if (shown.some((c) => c.suggestion?.weekly)) {
            return t.compose((say, code) => say('work.today.weekly', {
                day: new Date(now).toLocaleDateString(code, { weekday: 'long' }),
            }));
        }
        if (reasons.includes('group')) return t('work.today.group');
        return t('work.ideas');
    };
    function deal(delta: number) {
        const next = (hand + delta + hands) % hands;
        setOffset(next === hands - 1 ? 'examples' : next);
        setFlip(undefined);
        setNotice(undefined);
        reset();
    }

    function pick(event: MouseEvent<HTMLButtonElement>, card: Card, previous?: string) {
        const s = card.suggestion;
        const store = useChatStore.getState();
        const chat = previous ?? (s?.kind === 'chat' ? s.id : undefined);
        if (chat) {
            if (blocked) return setNotice('work.holdFiles');
            if (!store.sessions.some((c) => c.id === chat && isChat(c))) return setNotice('work.unavailable');
            takeCard(event.currentTarget, true);
            onOpen(chat);
        } else if (s?.kind === 'project' || s?.kind === 'group') {
            takeCard(event.currentTarget, true);
            open(s.kind === 'project' ? { project: s.id, task: s.taskId } : { group: s.id });
        }
        else if (s?.kind === 'watch') {
            const watch = desk.watches.find((w) => sourceKey(w) === s.id);
            if (!watch) return setNotice('work.unavailable');
            takeCard(event.currentTarget, true);
            open({ tab: 'watching', watch });
        } else if (s?.kind === 'document') {
            if (!store.documents.some((d) => d.id === s.id && readyFile(d))) return setNotice('work.unavailable');
            takeCard(event.currentTarget, true);
            open({ file: s.id });
        } else if (card.prompt) {
            setFlip(undefined);
            takeCard(event.currentTarget, false);
            onPick(card.prompt);
        }
        setNotice(undefined);
        // A foreground click can open what was already visible. Save no
        // feedback until the Memory setting is confirmed.
        if (s && !checkingMemory) void save((d) => ({ ...d, choices: [s.print, ...d.choices].slice(0, 40) }), 'feedback');
    }

    function earlier(card: Card, ids: string[]) {
        return <div className="day-clue day-earlier">
            <bdi>{t.bare('work.fromChats')}</bdi>
            {ids.map(id => {
                const chat = index.chats.get(id);
                if (!chat) return null;
                const at = new Date(stamp(chat.updated_at));
                const locale = dateLocale(t);
                const date = at.toLocaleDateString(locale, { weekday: 'short', month: 'short', day: 'numeric' });
                return <button key={id} ref={restoreFocus} type="button" data-no-drag title={chat.title}
                    aria-label={[t.bare('work.openChat'), chat.title, date].join(' · ')}
                    onClick={event => pick(event, card, id)}>
                    <time><span>{date}</span><span>{at.toLocaleDateString(locale, { month: 'numeric', day: 'numeric' })}</span></time>
                    <bdi>{chat.title}</bdi>
                    <ArrowUpRight size={13} />
                </button>;
            })}
        </div>;
    }

    async function dismiss(s: Suggestion) {
        // A pair is one visible choice. Retire just these two versions so
        // the other date cannot immediately reappear under the same title.
        const keys = s.kind === 'chat' && s.previous
            ? s.previous.map(id => completedKey({ kind: 'chat', id }, index) ?? 'chat:' + id)
            : [s.key];
        const ok = await save((d) => ({ ...d, dismissed: [...keys, ...d.dismissed.filter(k => !keys.includes(k))].slice(0, 200) }));
        if (!ok) return;
        setFlip(undefined);
        setUndo(keys);
        setNotice(undefined);
        more.current?.focus({ preventScroll: true });
    }

    function actions(s?: Suggestion): ReactNode {
        if (!s) return null;
        const link = s.kind === 'document' || (s.kind === 'chat' && !s.previous) ? { kind: s.kind, id: s.id, message_id: null } as const : null;
        const watch = s.kind === 'watch' ? desk.watches.find((w) => sourceKey(w) === s.id) : undefined;
        return <>
            {watch && <button type="button" data-no-drag onClick={() => open({ watch })}>
                <Eye size={15} />{t('work.manageWatch')}
            </button>}
            {s.kind === 'project' && <button type="button" data-no-drag
                onClick={() => open({ watch: { kind: 'project', id: s.id } })}>
                <Eye size={15} />{t('work.watch')}
            </button>}
            {link && <>
                <button type="button" data-no-drag onClick={() => open({ watch: link })} aria-label={t('work.watch')} title={t('work.watch')}><Eye size={16} /></button>
                <button type="button" data-no-drag onClick={() => open({ add: link })} aria-label={t('work.add')} title={t('work.add')}><FolderPlus size={16} /></button>
            </>}
            {s.kind !== 'watch' && s.reason !== 'input' && (
                <button type="button" data-no-drag onClick={() => void dismiss(s)}><X size={14} />{t.bare('work.dismiss')}</button>
            )}
        </>;
    }
    if (!ideas.length && !undo) return <TryChips cards={cards} onPick={onPick} compact={writing} />;
    const alert = reasons.some(r => r === 'input' || r === 'changed' || r === 'due');
    // The sidebar may be closed. Keep a way back to a waiting chat or
    // reminder without replacing the suggestions someone is browsing.
    const first = ideas[0]?.reason;
    const recall = hand > 0 && (first === 'input' ? !reasons.includes('input') :
        !alert && (first === 'changed' || first === 'due')) ? deck[0] : undefined;
    const permission = first === 'input' && activity.awaiting[ideas[0].id] === 'permission';
    const Marker = first !== 'input' ? Bell : permission ? Shield : MessageCircleQuestion;
    const action = recall && t(first === 'due' ? 'work.showReminder' : first === 'changed' ? 'work.showUpdate' :
        permission ? 'work.showRequest' : 'work.showQuestion');
    return (
        <section className="day-desk" data-folded={folded || undefined} aria-label={t('work.ideas')} onKeyDown={(e) => {
            if (e.key === 'Escape' && flip) {
                e.stopPropagation();
                setFlip(undefined);
                e.currentTarget.querySelector<HTMLButtonElement>('.day-turn[aria-expanded=true]')?.focus();
            }
        }}>
            <div className="day-heading">
                <h2 aria-live="polite" aria-atomic="true">
                    {recall && <button ref={restoreFocus} type="button" className="day-recall" aria-controls={handId}
                        title={[recall.title, recall.label].join(' · ')} aria-label={[action, recall.title, recall.label].join(' · ')}
                        onClick={() => {
                            deal(-hand);
                            setFold(false);
                            toggle.current?.focus({ preventScroll: true });
                        }}>
                        <Marker size={15} />{action}
                    </button>}
                    <button ref={toggle} type="button" className="day-toggle" aria-expanded={!folded} aria-controls={handId}
                        aria-label={recall ? t(folded ? 'work.unfold' : 'work.fold') : undefined}
                        title={t(folded ? 'work.unfold' : 'work.fold')}
                        onClick={() => { setFold(!folded); setFlip(undefined); }}>
                        {!recall && folded && <span className="day-fan" aria-hidden="true">
                            {shown.map((card, i) => <span key={card.id} data-scene={order[i]}>
                                <WorkPrint name={card.topic} title={card.title} days={card.days} />
                            </span>)}
                        </span>}
                        {!recall && (folded && !alert ? t('work.unfold') : observation())}
                        <ChevronDown size={14} />
                    </button>
                </h2>
                {!folded && hand > 0 && <button type="button" onClick={() => deal(-1)} title={t('work.previousDeal')} aria-label={t('work.previousDeal')}>
                    <ChevronLeft size={15} className="day-back" />
                </button>}
                {!folded && hands > 1 && <button type="button" ref={more} onClick={() => deal(1)}>
                    <Shuffle size={14} />{t('work.more')}
                </button>}
                <button type="button" onClick={() => open({ preferences: true })} title={t('work.options')} aria-label={t('work.options')}>
                    <Lightbulb size={15} />
                </button>
            </div>
            <div key={offset} id={handId} className="day-hand" hidden={folded} data-size={size} role="group" aria-label={t('newChat.cardsLabel')} data-deal={hand > 0 || undefined}>
                {!folded && shown.map((card, pos) => {
                    const s = card.suggestion;
                    const back = flip === card.id;
                    const history = s?.previous;
                    const turn = back ? t('work.back') : history ? plainTranslator(t.locale).plural('work.chatCount', history.length) : t('work.why');
                    const Signal = s?.reason === 'input' ? activity.awaiting[s.id] === 'permission' ? Shield : MessageCircleQuestion
                        : s?.kind === 'repeat' ? PencilLine : s?.reason === 'finished' ? MessageSquareText : s?.kind === 'watch' ? Bell
                        : s?.agenda ? CalendarClock : ArrowUpRight;
                    const follow = size === 1 && !history && s && (s.kind === 'chat' || s.kind === 'project' || s.kind === 'document')
                        ? { kind: s.kind, id: s.id } : null;
                    const clue = s?.kind === 'chat' ? s.detail : undefined;
                    const tag = s?.kind === 'chat' && !history ? chatTag(s.id, index) : undefined;
                    const detail = s?.kind === 'watch' && s.count && s.count > 1 ? '' :
                        s?.kind === 'group' ? s.detail || t.plural('work.chatCount', s.count ?? 0) : s?.detail || tag || (s?.at && s.kind !== 'repeat'
                        ? new Date(s.at).toLocaleDateString(dateLocale(t), { month: 'short', day: 'numeric' }) : '');
                    const watch = s?.kind === 'watch' ? desk.watches.find(w => sourceKey(w) === s.id) : undefined;
                    const file = watch?.kind === 'document' ? watch.id
                        : s?.kind === 'document' || s?.kind === 'group' ? s.id : undefined;
                    const path = file && visibleName(index.docs.get(file)?.filepath ?? '');
                    const hint = [card.title, card.label, path || detail, card.why].filter(Boolean).join(' · ');
                    return (
                        <article key={card.id} className="day-paper" data-scene={order[pos]} data-kind={history ? 'repeat' : s?.kind} data-topic={card.topic} data-reason={s?.reason} data-overdue={s?.agenda === 'late' || undefined}
                            data-flip={back || undefined} data-follow={follow ? true : undefined} {...cardEvents(pos)}>
                            <button className="day-face" type="button" title={hint} onClick={(event) => pick(event, card)}
                                aria-label={[card.label, card.title, path || detail].filter(Boolean).join(' · ')} inert={back || undefined}>
                                <span className="day-art"><WorkPrint name={card.topic} title={card.title} days={card.days} /></span>
                                <span className="day-title" data-file-label={clue ? true : undefined}><bdi>{clue || card.title}</bdi></span>
                                <span className="day-label">
                                    <Signal size={14} />
                                    <span>{card.label}</span>
                                    {detail && <bdi>{clue ? card.title : detail}</bdi>}
                                </span>
                            </button>
                            {follow && !back && <button type="button" data-no-drag className="day-follow"
                                onClick={() => open({ watch: follow })}>
                                <Eye size={15} />{t('work.watch')}
                            </button>}
                            <button type="button" data-no-drag className="day-turn" aria-expanded={back}
                                data-history={history && !back ? true : undefined}
                                title={back ? turn : t('work.why')} aria-label={[turn, card.title, path || detail].filter(Boolean).join(' · ')}
                                onClick={() => setFlip(back ? undefined : card.id)}>
                                {back ? <ChevronLeft size={16} /> : history ? <><History size={14} />{turn}</> : <MoreHorizontal size={17} />}
                            </button>
                            <div className="day-reverse" inert={!back || undefined}>
                                {history ? back && earlier(card, history) : <div className="day-clue">
                                    <bdi>{card.title}</bdi>
                                    <p>{card.why}</p>
                                    {detail && <small><bdi>{detail}</bdi></small>}
                                </div>}
                                <div className="day-tools">
                                    {s?.kind === 'repeat' && <button type="button" data-no-drag onClick={event => pick(event, card)}>
                                        <PencilLine size={14} />{t.bare('work.reason.repeat')}
                                    </button>}
                                    {actions(s)}
                                </div>
                            </div>
                        </article>
                    );
                })}
            </div>
            <div role="status" className="day-status">
                {problem ? <button type="button" onClick={() => open()}>{t('work.problem.' + problem as MessageKey)}</button>
                    : notice ? t(notice) : undo && <>
                        <Check size={14} />{t('work.dismissed')}
                        <button type="button" onClick={async () => {
                            if (await save((d) => ({ ...d, dismissed: d.dismissed.filter(k => !undo.includes(k)) }))) {
                                setUndo(undefined);
                                more.current?.focus({ preventScroll: true });
                            }
                        }}><Undo2 size={14} />{t('work.undo')}</button>
                    </>}
            </div>
        </section>
    );
}
