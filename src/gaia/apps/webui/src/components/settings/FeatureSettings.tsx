// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Feather, Gauge, Loader2, RotateCcw, Sparkles, ThumbsUp, Wand2 } from 'lucide-react';
import * as api from '../../services/api';
import { RadioGroup } from '../RadioGroup';
import { ref, type MessageKey } from '../../i18n/registry';
import { useT, type Translate } from '../../i18n/useT';
import { requestErrorText } from '../../utils/requestErrors';
import { harnessSaveErrorText } from '../../utils/harnessErrors';
import { syncModelAfterSettingChange, useModelStore } from '../../stores/modelStore';
import { log } from '../../utils/logger';
import type { HarnessModeId, HarnessPartId, HarnessParts, HarnessUpdate, HarnessView } from '../../types';
import './FeatureSettings.css';

const MODES: HarnessModeId[] = ['light', 'balanced', 'full'];
const MODE_ICON = { light: Feather, balanced: Gauge, full: Sparkles } as const;

const AUTO_WHY: Record<string, MessageKey> = {
    ram: 'features.auto.why.ram',
    model: 'features.auto.why.model',
    unknown_ram: 'features.auto.why.unknownRam',
    cloud: 'features.auto.why.cloud',
};

/** While a chat answers, how often to ask whether it has finished. */
export const BUSY_POLL_MS = 2000;

/** "0.8 GB": binary, one decimal, as the backend measures. */
export function formatSavedGb(mb: number): string {
    return `${(mb / 1024).toFixed(1)} GB`;
}

// Private-use, so no message or name can contain it.
const SLOT = '';

/** A message made with SLOT for one param, with `node` in its place. */
function withSlot(text: string, node: ReactNode): ReactNode {
    // An rtl translation wraps string params in a first-strong isolate.
    const [before, after = ''] = text.split(new RegExp(`⁨?${SLOT}⁩?`));
    return <>{before}{node}{after}</>;
}

const Size = ({ text }: { text: string }) => <bdi dir="ltr" className="features-size">{text}</bdi>;

/** A change on its way to the server: shown at once, since applying it reloads models. */
type Pending = { mode: HarnessUpdate['mode'] } | { part: HarnessPartId; on: boolean };

/** The parts that differ from the mode as it stands here, which is what the server keeps as overrides. */
function overridesFor(view: HarnessView, parts: HarnessParts): Partial<HarnessParts> {
    return Object.fromEntries(view.part_ids.filter((p) => parts[p] !== view.base[p]).map((p) => [p, parts[p]]));
}

/** Why a part is off when the user didn't turn it off, or that it is on but not reliable on the chat model. */
function modelNote(view: HarnessView, part: HarnessPartId, t: Translate): string | null {
    const model = view.chat_model ?? '';
    const why = view.unreliable[part];
    const reason = why ? ` ${t(`features.unreliable.${why}`, { model })}` : '';
    if (view.parts[part]) return why ? t('features.unreliable', { model }) + reason : null;
    if (!view.auto || part in view.overrides) return null;
    return view.model_off.includes(part) ? t('features.offForModel', { model }) + reason : t('features.offForMemory');
}

function Saving({ prefix, mb }: { prefix: string; mb: number }) {
    return <span className="features-saving">{prefix} <Size text={formatSavedGb(mb)} /></span>;
}

/** What Automatic picked and why, or what it would pick. */
function autoText(view: HarnessView, t: Translate): ReactNode {
    const mode = ref(`features.mode.${view.auto ? view.mode : view.recommended}.name`);
    if (!view.auto) return t('features.auto.pick', { mode });
    const key = AUTO_WHY[view.auto_reason ?? ''];
    if (!key) return t(`features.mode.${view.mode}.name`);
    if (key === 'features.auto.why.ram' && view.ram_gb != null) {
        return withSlot(t.bare(key, { mode, ram: SLOT }), <Size text={`${Math.round(view.ram_gb)} GB`} />);
    }
    return t(key, { mode, model: view.chat_model ?? '' });
}

/** The Recommended tag: the mode GAIA suggests for this PC's memory or chat model. */
function recommendedText(view: HarnessView, t: Translate): ReactNode {
    if (view.recommended_reason === 'ram' && view.ram_gb != null) {
        return withSlot(t.bare('features.tag.recommendedRam', { ram: SLOT }), <Size text={`${Math.round(view.ram_gb)} GB`} />);
    }
    if (view.recommended_reason === 'model' && view.chat_model) {
        return t('features.tag.recommendedModel', { model: view.chat_model });
    }
    if (view.recommended_reason === 'cloud') return t('features.tag.recommendedCloud');
    return t('features.tag.recommended');
}

/** Settings › Abilities: Automatic, Light, Balanced or Full, and each part on its own. */
export function FeatureSettings() {
    const t = useT();
    const [view, setView] = useState<HarnessView | null>(null);
    const [loadError, setLoadError] = useState<string | null>(null);
    // Shown beside the control that was used, so it isn't off screen.
    const [saveError, setSaveError] = useState<{ at: 'modes' | 'parts'; text: string } | null>(null);
    const [saving, setSaving] = useState(false);
    const [pending, setPending] = useState<Pending | null>(null);
    const inFlight = useRef(false);
    // An earlier model's read (including a busy poll) must not replace its successor.
    const latest = useRef(0);

    const load = useCallback(async (poll = false) => {
        const request = ++latest.current;
        if (!poll) setLoadError(null);
        try {
            const next = await api.getHarness();
            if (request === latest.current) setView(next);
        } catch (err) {
            if (request !== latest.current) return;
            if (poll) log.ui.warn('Could not re-read Features while a chat answers', err);
            else setLoadError(requestErrorText(err));
        }
    }, []);
    // What is on follows the chat model, which can change while this is open.
    const activeModel = useModelStore((s) => s.active?.model ?? null);
    useEffect(() => {
        setView(null);
        setSaveError(null);
        void load();
    }, [load, activeModel]);

    // The server says busy only as of the last read: ask again until the chat finishes.
    const busy = view?.busy === true;
    useEffect(() => {
        if (!busy) return undefined;
        let polling = false;
        const timer = setInterval(async () => {
            if (polling) return;
            polling = true;
            await load(true);
            polling = false;
        }, BUSY_POLL_MS);
        return () => clearInterval(timer);
    }, [busy, load, activeModel]);

    const save = async (at: 'modes' | 'parts', body: HarnessUpdate, shown: Pending) => {
        if (inFlight.current) return;
        inFlight.current = true;
        setSaving(true);
        setPending(shown);
        setSaveError(null);
        const modelBefore = useModelStore.getState().active?.model ?? null;
        const request = ++latest.current;
        try {
            const next = await api.updateHarness(body);
            if (request === latest.current) {
                setView(next);
                useModelStore.getState().dismissFeaturesChanged();
            } else {
                await load();
            }
            if (next.chat_model_changed) void syncModelAfterSettingChange(modelBefore);
        } catch (err) {
            setSaveError({ at, text: harnessSaveErrorText(err, t) });
            // A failed change may still have been saved: show what the server has.
            await load();
            // Saved before the restart failed, so the chat model may have moved.
            if (err instanceof api.ApiError && err.reason === 'features_restart_failed') void syncModelAfterSettingChange(modelBefore);
        } finally {
            inFlight.current = false;
            setSaving(false);
            setPending(null);
        }
    };

    const title = <h2 className="settings-pane-title">{t('settings.section.features')}</h2>;
    if (loadError) {
        return (
            <div className="settings-pane">
                {title}
                <p className="settings-error" role="alert">{t('features.loadFailed', { reason: loadError })}</p>
                <button type="button" className="btn-secondary" onClick={() => void load()}>{t('features.retry')}</button>
            </div>
        );
    }
    if (!view) {
        return (
            <div className="settings-pane">
                {title}
                <p className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.loading')}</p>
            </div>
        );
    }

    // Not disabled while saving: that would drop keyboard focus mid-change.
    const locked = view.busy;
    const customized = Object.keys(view.overrides).length > 0;
    // Automatic stays automatic: a reset or a part switch keeps it.
    const target: HarnessUpdate['mode'] = view.auto ? 'auto' : view.mode;
    const modeName = ref(view.auto ? 'features.mode.auto.name' : `features.mode.${view.mode}.name`);
    const agentName = ref(view.harness === 'gaiacpp' ? 'setup.agent.gaiacpp' : 'setup.agent.gaiapy');
    const noTextBuild = !view.image_reading_available;
    const pendingMode = pending && 'mode' in pending ? pending.mode : null;
    const pendingPart = pending && 'part' in pending ? pending : null;
    const shownAuto = pendingMode ? pendingMode === 'auto' : view.auto;
    // What Automatic resolves to before the server says: the mode it would pick.
    const shownMode = pendingMode && pendingMode !== 'auto' ? pendingMode : pendingMode === 'auto' && !view.auto ? view.recommended : view.mode;
    const spinner = <Loader2 size={13} className="spin" aria-hidden="true" />;
    // Native memory uses no embedder. Document search can release it independently.
    const docsOffFrees = view.harness === 'gaiacpp' || !view.parts.memory;

    const partWhat = (part: HarnessPartId): string => {
        if (part === 'image_reading' && noTextBuild) return t('features.part.image_reading.whatNoTextBuild');
        return t(`features.part.${part}.what`);
    };

    return (
        <div className="settings-pane features-pane">
            {title}
            <p className="settings-pane-lede">{t('features.lede')}</p>

            {view.busy && (
                <div className="settings-notice" role="status">
                    <p>{t('features.busy')}</p>
                </div>
            )}

            {/* Manual: every choice restarts the agent, so arrows must not pick. */}
            <RadioGroup className="features-modes" aria-label={t('features.modesLabel')} manual>
                <button
                    type="button"
                    role="radio"
                    aria-checked={shownAuto}
                    className={`features-mode features-mode-auto${shownAuto ? ' is-active' : ''}`}
                    data-mode="auto"
                    disabled={locked}
                    aria-busy={saving}
                    onClick={() => { if (!view.auto || customized) void save('modes', { mode: 'auto', overrides: {} }, { mode: 'auto' }); }}
                >
                    <span className="features-mode-name">
                        <Wand2 size={15} aria-hidden="true" /> {t('features.mode.auto.name')}
                        {pendingMode === 'auto' && spinner}
                    </span>
                    <span className="features-mode-what">
                        {autoText(view, t)}
                        {view.auto && !view.measured && view.chat_model && <> {t('features.notMeasured', { model: view.chat_model })}</>}
                    </span>
                </button>
                {MODES.map((mode) => {
                    const Icon = MODE_ICON[mode];
                    const chosen = !view.auto && view.mode === mode;
                    const picked = !shownAuto && shownMode === mode;
                    const inUse = shownAuto && shownMode === mode;
                    const recommended = view.recommended === mode;
                    const saved = view.mode_saved_mb[mode] ?? 0;
                    return (
                        <button
                            key={mode}
                            type="button"
                            role="radio"
                            aria-checked={picked}
                            className={`features-mode${picked ? ' is-active' : ''}${inUse ? ' is-in-use' : ''}`}
                            data-mode={mode}
                            disabled={locked}
                            aria-busy={saving}
                            onClick={() => { if (!chosen || customized) void save('modes', { mode, overrides: {} }, { mode }); }}
                        >
                            <span className="features-mode-name">
                                <Icon size={15} aria-hidden="true" /> {t(`features.mode.${mode}.name`)}
                                {pendingMode === mode && spinner}
                            </span>
                            {inUse && <span className="features-tag is-in-use">{t('features.tag.inUse')}</span>}
                            {recommended && (
                                <span className="features-tag is-recommended">
                                    <ThumbsUp size={12} aria-hidden="true" /> <span>{recommendedText(view, t)}</span>
                                </span>
                            )}
                            <span className="features-mode-what">{t(`features.mode.${mode}.what`)}</span>
                            {mode === 'full'
                                ? <span className="features-saving">{t('features.mode.full.memory')}</span>
                                : saved > 0 && <Saving prefix={t.bare('features.savesAbout')} mb={saved} />}
                        </button>
                    );
                })}
            </RadioGroup>
            {saveError?.at === 'modes' && <p className="settings-error" role="alert">{saveError.text}</p>}

            {customized && (
                <div className="features-customized" role="status">
                    <span>{t('features.customizedFrom', { mode: modeName })}</span>
                    <button
                        type="button"
                        className="btn-secondary"
                        disabled={locked}
                        onClick={() => void save('modes', { mode: target, overrides: {} }, { mode: target })}
                    >
                        <RotateCcw size={13} aria-hidden="true" /> {t('features.resetTo', { mode: modeName })}
                    </button>
                </div>
            )}

            <section className="settings-card features-parts" aria-labelledby="features-customize">
                <h3 className="features-parts-title" id="features-customize">{t('features.customize')}</h3>
                {view.part_ids.map((part) => {
                    const on = view.parts[part];
                    const shownOn = pendingPart?.part === part ? pendingPart.on : on;
                    const applies = view.applies_to[part]?.includes(view.harness) ?? false;
                    const note = applies ? modelNote(view, part, t) : null;
                    const noted = part === 'image_reading' && noTextBuild;
                    const id = `features-part-${part}`;
                    return (
                        <div className="features-part" key={part} data-part={part}>
                            <div className="features-part-text">
                                <label className="features-part-name" htmlFor={id}>{t(`features.part.${part}.name`)}</label>
                                <span className="features-part-what" id={`${id}-what`}>{partWhat(part)}</span>
                                {applies && part === 'memory' && view.harness === 'gaiapy' && (
                                    <Saving prefix={t.bare('features.part.searchModel', { other: ref('features.part.document_search.name') })} mb={view.embedder_mb} />
                                )}
                                {applies && part === 'document_search' && docsOffFrees && (
                                    <Saving prefix={t.bare('features.part.document_search.frees')} mb={view.embedder_mb} />
                                )}
                                {!applies && (
                                    <span className="features-part-note">{t('features.notForAgent', { agent: agentName })}</span>
                                )}
                                {note && <span className="features-part-note" id={`${id}-model-note`}>{note}</span>}
                                {noted && (
                                    <span className="features-part-note" id={`${id}-note`}>
                                        {view.chat_model
                                            ? t('features.part.image_reading.noTextBuild', { model: view.chat_model })
                                            : t('features.part.image_reading.noTextBuildAny')}
                                    </span>
                                )}
                            </div>
                            <span className="toggle-switch">
                                <input
                                    id={id}
                                    type="checkbox"
                                    role="switch"
                                    checked={shownOn}
                                    disabled={locked}
                                    aria-busy={saving}
                                    aria-describedby={[`${id}-what`, note && `${id}-model-note`, noted && `${id}-note`].filter(Boolean).join(' ')}
                                    onChange={() => void save('parts', { mode: target, overrides: overridesFor(view, { ...view.parts, [part]: !on }) }, { part, on: !on })}
                                />
                                <span className="toggle-track" />
                            </span>
                        </div>
                    );
                })}
            </section>

            {saveError?.at === 'parts' && <p className="settings-error" role="alert">{saveError.text}</p>}
            <div className="features-status" role="status">
                {saving && spinner}
                {view.chat_model_changed && (
                    <span className="features-model-changed">{t('features.chatModelNow', { model: view.chat_model_changed.to })}</span>
                )}
                {view.saved_mb > 0 && <Saving prefix={t.bare('features.savedVsFull')} mb={view.saved_mb} />}
                <span>{t('features.appliesNextMessage')}</span>
                {!!view.not_freed?.length && <span>{t('features.notFreed')}</span>}
            </div>
        </div>
    );
}
