// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Pencil, Plus, Trash2, Undo2, Eye } from 'lucide-react';
import * as memoryApi from '../services/memoryApi';
import { ApiError } from '../services/apiErrors';
import type { MemoryForgetSuggestion } from '../types/api.gen';
import { MemoryDamaged, MemoryRepaired, type MemoryRepair } from './MemoryDamaged';
import { ref } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { log } from '../utils/logger';
import {
    ABOUT_GROUPS,
    ABOUT_PAGE_SIZE,
    dueInputValue,
    dueLabel,
    oneLineQuote,
    relativeDay,
    sourceKey,
    type AboutYouItem,
} from '../utils/memoryFormat.core';

// Re-exported for the callers and tests that read them from here.
export { dueLabel, FORGOTTEN_QUOTE_CHARS, MEMORY_SOURCE_KEYS, oneLineQuote, sourceKey, type AboutYouItem } from '../utils/memoryFormat.core';

/** One Forget: the row clicked, how many rows went, and the others to restore on Undo. */
interface ForgottenEntry {
    item: AboutYouItem;
    count: number;
    copies: memoryApi.ForgottenCopy[];
    suggestions: MemoryForgetSuggestion[];
}

interface Props {
    memoryEnabled: boolean;
    /** Bumped by the parent whenever another tab changes memory. */
    reloadKey: number;
    onChanged: () => void;
    onOpenAdvanced: () => void;
    showToast: (text: string, type?: 'success' | 'error' | 'info') => void;
}

export function MemoryDashboardAboutYou({ memoryEnabled, reloadKey, onChanged, onOpenAdvanced, showToast }: Props) {
    const t = useT();
    const [items, setItems] = useState<AboutYouItem[] | null>(null);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [damagedPath, setDamagedPath] = useState<string | null>(null);
    const [repair, setRepair] = useState<MemoryRepair | null>(null);
    const [editingId, setEditingId] = useState<string | null>(null);
    const [draft, setDraft] = useState('');
    const [draftDue, setDraftDue] = useState('');
    const [forgotten, setForgotten] = useState<ForgottenEntry[]>([]);
    const [revealed, setRevealed] = useState<Set<string>>(new Set());
    const [newText, setNewText] = useState('');
    const [newCategory, setNewCategory] = useState('fact');
    const [newDue, setNewDue] = useState('');
    const [busyId, setBusyId] = useState<string | null>(null);
    const [total, setTotal] = useState(0);
    const [loadingMore, setLoadingMore] = useState(false);
    // Bumped by every load and every change, so an older load that lands late
    // cannot put back an item the user just forgot.
    const generation = useRef(0);
    // How many rows to show; a reload after an edit keeps the pages already open.
    const wanted = useRef(ABOUT_PAGE_SIZE);
    const offers = useRef<Set<string>>(new Set());
    useEffect(() => {
        offers.current = new Set(forgotten.flatMap(entry => entry.suggestions.map(s => s.id)));
    }, [forgotten]);

    const load = useCallback(async (want?: number) => {
        const mine = ++generation.current;
        const count = want ?? wanted.current;
        try {
            const rows: AboutYouItem[] = [];
            const seen = new Set<string>();
            // Rows read from the server, duplicates included, so the next page starts after them.
            let offset = 0;
            let found = 0;
            for (;;) {
                const limit = Math.min(ABOUT_PAGE_SIZE, count - rows.length);
                // Filtered on the server, so paging never fills up with GAIA's own notes.
                const data = await memoryApi.getKnowledge({
                    about_user: true,
                    include_sensitive: true,
                    sort_by: 'updated_at',
                    order: 'desc',
                    offset,
                    limit,
                });
                if (mine !== generation.current) return;
                offset += data.items.length;
                // A memory saved between two pages shifts the rows, repeating one at the page edge.
                for (const item of data.items as AboutYouItem[]) {
                    if (seen.has(item.id)) continue;
                    seen.add(item.id);
                    rows.push(item);
                }
                found = typeof data.total === 'number' ? data.total : rows.length;
                // A short page is the end of what the store holds right now.
                if (data.items.length < limit || rows.length >= Math.min(count, found)) break;
            }
            // Suggestions come from the entire store. Check just the missing IDs
            // so a partial refresh can also withdraw deleted, retired or private quotes.
            const loaded = new Map(rows.map(row => [row.id, row]));
            if (rows.length < found) {
                for (const id of offers.current) {
                    if (loaded.has(id)) continue;
                    try {
                        const row = await memoryApi.getKnowledgeItem(id);
                        if (row.id === id && !row.superseded_by) loaded.set(id, row);
                    } catch (err) {
                        if (!(err instanceof ApiError && err.httpStatus === 404)) throw err;
                    }
                    if (mine !== generation.current) return;
                }
            }
            wanted.current = count;
            setItems(rows);
            setForgotten(prev => prev.map(entry => ({
                ...entry,
                suggestions: entry.suggestions.filter(s => {
                    const row = loaded.get(s.id);
                    return row && !row.sensitive && row.content === s.content;
                }),
            })));
            setTotal(found);
            setLoadError(null);
        } catch (err) {
            if (mine !== generation.current) return;
            log.system.warn('Failed to load what GAIA knows about the user', err);
            setLoadError(err instanceof Error ? err.message : String(err));
        }
    }, []);

    useEffect(() => { load(); }, [load, reloadKey]);

    // Asked even when the list loads: a damaged page may hold only some of it.
    useEffect(() => {
        let live = true;
        memoryApi.getMemoryHealth()?.then(
            (health) => { if (live) setDamagedPath(health?.damaged ? health.path : null); },
            (err) => log.system.warn('Failed to check the memory file', err),
        );
        return () => { live = false; };
    }, [reloadKey]);

    const repaired = useCallback((done: MemoryRepair) => {
        setRepair(done);
        setDamagedPath(null);
        void load();
        onChanged();
    }, [load, onChanged]);

    const showMore = useCallback(async () => {
        setLoadingMore(true);
        // Set before loading, so a reload that lands mid-way fetches the new page too.
        wanted.current = Math.max(wanted.current, items?.length ?? 0) + ABOUT_PAGE_SIZE;
        try {
            await load();
        } finally {
            setLoadingMore(false);
        }
    }, [load, items]);

    const saveEdit = useCallback(async (item: AboutYouItem) => {
        const content = draft.trim();
        const dueChanged = item.category === 'reminder' && !!draftDue && draftDue !== dueInputValue(item.due_at);
        if (!content || (content === item.content && !dueChanged)) { setEditingId(null); return; }
        setBusyId(item.id);
        try {
            await memoryApi.editKnowledge(item.id, {
                ...(content !== item.content ? { content } : {}),
                ...(dueChanged ? { due_at: draftDue } : {}),
            });
            setEditingId(null);
            showToast(t('mem.about.updated'), 'success');
            await load();
            onChanged();
        } catch (err) {
            log.system.error('Failed to edit memory', err);
            showToast(t('mem.about.editFailed', { error: errorText(err) }), 'error');
        } finally {
            setBusyId(null);
        }
    }, [draft, draftDue, load, onChanged, showToast, t]);

    const forget = useCallback(async (item: AboutYouItem) => {
        setBusyId(item.id);
        try {
            const result = await memoryApi.deleteKnowledge(item.id);
            // The server forgets every copy of the fact; drop them all, not just this row.
            const gone = new Set<string>([item.id, ...(result.knowledge_ids ?? [])]);
            const shown = (items ?? []).filter(i => gone.has(i.id));
            generation.current++;
            setItems(prev => (prev ?? []).filter(i => !gone.has(i.id)));
            setTotal(prev => Math.max(prev - gone.size, 0));
            const sensitive = item.sensitive || result.sensitive === true || shown.some(i => i.sensitive);
            const suggestions = sensitive ? [] : (result.suggestions ?? []);
            setForgotten(prev => [
                { item: { ...item, sensitive }, count: gone.size, copies: result.copies ?? [], suggestions },
                ...prev.map(f => ({ ...f, suggestions: f.suggestions.filter(s => !gone.has(s.id)) })),
            ]);
            onChanged();
        } catch (err) {
            log.system.error('Failed to forget memory', err);
            showToast(t('mem.about.forgetFailed', { error: errorText(err) }), 'error');
        } finally {
            setBusyId(null);
        }
    }, [items, onChanged, showToast, t]);

    const forgetAlso = useCallback(async (entry: ForgottenEntry, suggestion: MemoryForgetSuggestion) => {
        setBusyId(suggestion.id);
        try {
            const { copies } = await memoryApi.forgetSuggestion(suggestion);
            generation.current++;
            setItems(prev => (prev ?? []).filter(i => i.id !== suggestion.id));
            setTotal(prev => Math.max(prev - 1, 0));
            setForgotten(prev => prev.map(f => ({
                ...f,
                ...(f.item.id === entry.item.id ? { count: f.count + 1, copies: [...f.copies, ...copies] } : {}),
                suggestions: f.suggestions.filter(s => s.id !== suggestion.id),
            })));
            onChanged();
        } catch (err) {
            if (err instanceof ApiError && err.httpStatus === 409) {
                setForgotten(prev => prev.map(f => ({
                    ...f, suggestions: f.suggestions.filter(s => s.id !== suggestion.id),
                })));
                showToast(t('mem.about.suggestionChanged'), 'info');
                await load();
            } else {
                log.system.error('Failed to forget a suggested memory', err);
                showToast(t('mem.about.forgetFailed', { error: errorText(err) }), 'error');
            }
        } finally {
            setBusyId(null);
        }
    }, [load, onChanged, showToast, t]);

    const undoForget = useCallback(async ({ item, copies }: ForgottenEntry) => {
        setBusyId(item.id);
        try {
            // Every row the forget removed, not just the one clicked.
            for (const row of [item, ...copies]) {
                await memoryApi.createKnowledge({
                    content: row.content,
                    category: row.category,
                    domain: row.domain ?? undefined,
                    context: row.context ?? undefined,
                    entity: row.entity ?? undefined,
                    sensitive: false,
                    ...(row.due_at ? { due_at: row.due_at } : {}),
                });
            }
            setForgotten(prev => prev.filter(f => f.item.id !== item.id));
            await load();
            onChanged();
        } catch (err) {
            log.system.error('Failed to restore memory', err);
            showToast(t('mem.about.restoreFailed', { error: errorText(err) }), 'error');
        } finally {
            setBusyId(null);
        }
    }, [load, onChanged, showToast, t]);

    const add = useCallback(async () => {
        const content = newText.trim();
        const reminder = newCategory === 'reminder';
        if (!content || (reminder && !newDue)) return;
        setBusyId('new');
        try {
            await memoryApi.createKnowledge({ content, category: newCategory, ...(reminder ? { due_at: newDue } : {}) });
            setNewText('');
            setNewDue('');
            showToast(t('mem.about.saved'), 'success');
            await load();
            onChanged();
        } catch (err) {
            log.system.error('Failed to add memory', err);
            showToast(t('mem.about.addFailed', { error: errorText(err) }), 'error');
        } finally {
            setBusyId(null);
        }
    }, [newText, newCategory, newDue, load, onChanged, showToast, t]);

    if (!memoryEnabled) {
        return (
            <div className="mem-about">
                <h2 className="mem-about-title">{t('mem.about.title')}</h2>
                <div className="mem-about-empty">
                    <p>{t('mem.about.off')}</p>
                    <button className="btn-secondary" onClick={onOpenAdvanced}>{t('mem.about.turnOn')}</button>
                </div>
            </div>
        );
    }

    const grouped = ABOUT_GROUPS
        .map(g => ({ ...g, rows: (items ?? []).filter(i => g.categories.includes(i.category)) }))
        .filter(g => g.rows.length > 0);

    return (
        <div className="mem-about">
            <h2 className="mem-about-title">{t('mem.about.title')}</h2>
            <p className="mem-about-intro">{t('mem.about.intro')}</p>

            {damagedPath && <MemoryDamaged path={damagedPath} onRepaired={repaired} />}
            {repair && <MemoryRepaired repair={repair} />}

            {!damagedPath && <form
                className="mem-about-add"
                onSubmit={e => { e.preventDefault(); add(); }}
            >
                <input
                    className="mem-input"
                    placeholder={t.bare('mem.about.addPlaceholder')}
                    aria-label={t('mem.about.addLabel')}
                    value={newText}
                    onChange={e => setNewText(e.target.value)}
                />
                <select
                    className="mem-select"
                    aria-label={t('mem.about.kind')}
                    value={newCategory}
                    onChange={e => setNewCategory(e.target.value)}
                >
                    <option value="fact">{t.bare('mem.about.group.about')}</option>
                    <option value="preference">{t.bare('mem.about.kind.preference')}</option>
                    <option value="reminder">{t.bare('mem.about.kind.reminder')}</option>
                    <option value="note">{t.bare('mem.about.kind.note')}</option>
                </select>
                {newCategory === 'reminder' && (
                    <input
                        type="datetime-local"
                        className="mem-input mem-about-when"
                        aria-label={t('mem.about.when')}
                        value={newDue}
                        onChange={e => setNewDue(e.target.value)}
                    />
                )}
                <button
                    className="btn-primary"
                    type="submit"
                    disabled={!newText.trim() || (newCategory === 'reminder' && !newDue) || busyId !== null}
                >
                    <Plus size={14} /> {t('mem.about.add')}
                </button>
            </form>}

            {forgotten.map(entry => {
                const { item, count } = entry;
                // More than one row went: say how many.
                const text = item.sensitive
                    ? (count > 1 ? t('mem.about.forgottenSensitiveMany', { count }) : t('mem.about.forgottenSensitive'))
                    : (count > 1 ? t('mem.about.forgottenMany', { content: oneLineQuote(item.content), count }) : t('mem.about.forgotten', { content: oneLineQuote(item.content) }));
                return (
                <div key={item.id} className="mem-about-forgotten" role="status">
                    <span title={item.sensitive ? undefined : item.content}>{text}</span>
                    {/* No undo for a sensitive one: it could only come back as a new, plain copy. */}
                    {!item.sensitive && (
                        <button className="mem-about-link" disabled={busyId !== null} onClick={() => undoForget(entry)}>
                            <Undo2 size={12} /> {t('mem.about.undo')}
                        </button>
                    )}
                    {!loadError && entry.suggestions.length > 0 && (
                        <div className="mem-about-suggestions">
                            {t('mem.about.suggestions', { count: entry.suggestions.length })}
                            {entry.suggestions.map(s => (
                                <div key={s.id}>
                                    <bdi>{s.content}</bdi>
                                    <button
                                        className="mem-about-link"
                                        disabled={busyId !== null || editingId === s.id}
                                        aria-label={t('mem.about.forgetTooAria', { name: s.content })}
                                        onClick={() => forgetAlso(entry, s)}
                                    >
                                        {t('mem.about.forgetToo')}
                                    </button>
                                </div>
                            ))}
                        </div>
                    )}
                </div>
                );
            })}

            {loadError ? (damagedPath ? null :
                <div className="mem-about-empty">
                    <p>{t('mem.about.loadFailed', { error: loadError })}</p>
                    <button className="btn-secondary" onClick={() => load()}>{t('mem.about.retry')}</button>
                </div>
            ) : items === null ? (
                <div className="mem-loading"><div className="mem-spinner" /> {t('mem.loading')}</div>
            ) : grouped.length === 0 ? (
                <div className="mem-about-empty">
                    <p>{t('mem.about.empty')}</p>
                    <p className="mem-about-hint">{t('mem.about.emptyHint')}</p>
                </div>
            ) : (
                grouped.map(group => (
                    <section key={group.title} className="mem-about-group" aria-label={t(group.title)}>
                        <h3 className="mem-about-group-title">{t(group.title)}</h3>
                        <ul className="mem-about-list">
                            {group.rows.map(item => {
                                const hidden = item.sensitive && !revealed.has(item.id);
                                const due = item.due_at ? dueLabel(item.due_at, new Date(), t) : null;
                                const source = item.source ? sourceKey(item.source) : null;
                                const when = relativeDay(item.updated_at, t);
                                const name = hidden ? ref('mem.about.sensitiveMemory') : item.content;
                                return (
                                    <li key={item.id} className="mem-about-item">
                                        {editingId === item.id ? (
                                            <form
                                                className="mem-about-edit"
                                                onSubmit={e => { e.preventDefault(); saveEdit(item); }}
                                            >
                                                <textarea
                                                    className="mem-input"
                                                    aria-label={t('mem.about.editLabel')}
                                                    rows={2}
                                                    autoFocus
                                                    value={draft}
                                                    onChange={e => setDraft(e.target.value)}
                                                    onKeyDown={e => {
                                                        if (e.key === 'Escape') { e.stopPropagation(); setEditingId(null); }
                                                        if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); saveEdit(item); }
                                                    }}
                                                />
                                                {item.category === 'reminder' && (
                                                    <input
                                                        type="datetime-local"
                                                        className="mem-input mem-about-when"
                                                        aria-label={t('mem.about.when')}
                                                        value={draftDue}
                                                        onChange={e => setDraftDue(e.target.value)}
                                                    />
                                                )}
                                                <div className="mem-about-edit-actions">
                                                    <button className="btn-primary" type="submit" disabled={busyId !== null}>{t('mem.about.save')}</button>
                                                    <button className="btn-secondary" type="button" onClick={() => setEditingId(null)}>{t('mem.about.cancel')}</button>
                                                </div>
                                            </form>
                                        ) : (
                                            <>
                                                <div className="mem-about-text">
                                                    {hidden ? (
                                                        <button
                                                            className="mem-about-link"
                                                            onClick={() => setRevealed(prev => new Set(prev).add(item.id))}
                                                        >
                                                            <Eye size={12} /> {t('mem.about.showSensitive')}
                                                        </button>
                                                    ) : <bdi>{item.content}</bdi>}
                                                    {due && (
                                                        <span className={`mem-about-due${due.past ? ' is-overdue' : ''}`}>
                                                            {due.text}
                                                        </span>
                                                    )}
                                                    {(source || when !== null) && (
                                                        <span className="mem-about-meta">
                                                            {source === null
                                                                ? (typeof when === 'string' ? when : t(when!.ref, when!.params))
                                                                : when === null
                                                                    ? t(source)
                                                                    : t('mem.about.meta', { source: ref(source), when })}
                                                        </span>
                                                    )}
                                                </div>
                                                <div className="mem-about-actions">
                                                    <button
                                                        className="mem-about-btn"
                                                        aria-label={t('mem.about.editAria', { name })}
                                                        title={t(hidden ? 'mem.about.editHidden' : 'mem.about.edit')}
                                                        disabled={hidden || busyId !== null}
                                                        onClick={() => { setEditingId(item.id); setDraft(item.content); setDraftDue(dueInputValue(item.due_at)); }}
                                                    >
                                                        <Pencil size={14} />
                                                    </button>
                                                    <button
                                                        className="mem-about-btn mem-about-btn-remove"
                                                        aria-label={t('mem.about.forgetAria', { name })}
                                                        title={t('mem.about.forget')}
                                                        disabled={busyId !== null}
                                                        onClick={() => forget(item)}
                                                    >
                                                        <Trash2 size={14} /> {t('mem.about.forget')}
                                                    </button>
                                                </div>
                                            </>
                                        )}
                                    </li>
                                );
                            })}
                        </ul>
                    </section>
                ))
            )}
            {!loadError && items !== null && items.length < total && (
                <div className="mem-about-more">
                    <span>{t('mem.about.showing', { shown: items.length, total })}</span>
                    <button className="btn-secondary" disabled={loadingMore} onClick={showMore}>
                        {t('mem.about.showMore')}
                    </button>
                </div>
            )}
        </div>
    );
}

function errorText(err: unknown): string {
    return err instanceof Error ? err.message : String(err);
}
