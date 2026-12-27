// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useState, type ReactNode } from 'react';
import { AlertTriangle, FileText, Image, MessageSquare, Palette, Sparkles } from 'lucide-react';
import { useT } from '../../i18n/useT';
import type { SetupCatalogEntry, SetupPlan } from '../../types';
import { ExperimentalBackendsSwitch } from '../ExperimentalBackendsSwitch';
import { ExperimentalWarning } from '../ExperimentalTag';
import { SupportTag } from '../SupportTag';
import { BackendChoice } from './BackendChoice';
import { formatSize } from './format';
import { onDiskKey, statusText, tooBigText } from './ModelChecklist';
import {
    canCreateImages, cantRunHere, catalogOf, imageChoices, isEmbedding, isNpu, isOptional, isVision, isVisionChoice, pickChat, pickImage, pickVision, resolveVision,
    sdxlOf, visionOffOnNpu, toggle, VISION_NONE, withModelBudget, type Selection,
} from './selection';

interface RadioRowProps {
    name: string;
    entry: SetupCatalogEntry;
    checked: boolean;
    recommended: boolean;
    disabled?: boolean;
    remote?: boolean;
    onPick: () => void;
    children?: ReactNode;
}

function ModelTags({ entry, recommended }: Pick<RadioRowProps, 'entry' | 'recommended'>) {
    const t = useT();
    return (
        <>
            {recommended && <span className="mc-pill">{t('setup.models.recommended')}</span>}
            <SupportTag
                support={recommended && entry.support === 'verified' ? null : entry.support}
                experimental={!!entry.experimental}
                backendUntested={!!entry.backend_untested}
            />
        </>
    );
}

function RadioRow({ name, entry: e, checked, recommended, disabled, remote, onPick, children }: RadioRowProps) {
    const t = useT();
    return (
        <li className={`mc-row${checked ? ' is-ticked' : ''}`}>
            <label className="mc-row-main">
                <input type="radio" className="mc-radio" name={name} checked={checked} disabled={disabled || cantRunHere(e)} onChange={onPick} />
                <span className="mc-text">
                    <span className="mc-name-line">
                        <span className="mc-name" title={e.id}><bdi>{e.name}</bdi></span>
                        <span className="mc-chips">
                            <ModelTags entry={e} recommended={recommended} />
                            {isNpu(e) && <bdi className="mc-chip is-npu">{t('setup.models.npu')}</bdi>}
                        </span>
                    </span>
                    <span className="mc-status">{statusText(e, t, remote)}</span>
                    {e.fits === false && <span className="mc-warn is-big" role="note"><AlertTriangle size={13} aria-hidden="true" /> {tooBigText(e, t)}</span>}
                    {e.fits === true && e.tight && <span className="mc-warn" role="note"><AlertTriangle size={13} aria-hidden="true" /> {t('setup.models.warn.tight')}</span>}
                    <ExperimentalWarning show={!!e.experimental} />
                    {children}
                </span>
            </label>
        </li>
    );
}

interface CheckRowProps {
    label: string;
    note: string;
    size: string;
    checked: boolean;
    disabled?: boolean;
    warning?: string | null;
    chips?: ReactNode;
    onChange: (on: boolean) => void;
}

export function CheckRow({ label, note, size, checked, disabled, warning, chips, onChange }: CheckRowProps) {
    return (
        <li className={`mc-row${checked ? ' is-ticked' : ''}${disabled ? ' is-off' : ''}`}>
            <label className="mc-row-main">
                <input type="checkbox" className="mc-input" checked={checked} disabled={disabled} onChange={(ev) => onChange(ev.target.checked)} />
                <span className="mc-box" aria-hidden="true">
                    <svg viewBox="0 0 16 16" width="14" height="14"><path className="mc-tick" d="M3.5 8.5l3 3 6-7" /></svg>
                </span>
                <span className="mc-text">
                    <span className="mc-name-line">
                        <span className="mc-name"><bdi>{label}</bdi></span>
                        <span className="mc-chips">{chips}</span>
                    </span>
                    <span className="mc-status"><bdi>{size}</bdi></span>
                    <span className="mc-note">{note}</span>
                    {warning && <span className="mc-warn" role="note"><AlertTriangle size={13} aria-hidden="true" /> {warning}</span>}
                </span>
            </label>
        </li>
    );
}

interface ImageRowProps {
    name: string;
    label: string;
    /** The model id, shown on hover; none for Off. */
    id?: string;
    size?: string;
    checked: boolean;
    disabled?: boolean;
    onPick: () => void;
}

function ImageRow({ name, label, id, size, checked, disabled, onPick }: ImageRowProps) {
    const t = useT();
    return (
        <li className={`mc-row${checked ? ' is-ticked' : ''}${disabled ? ' is-off' : ''}`}>
            <label className="mc-row-main">
                <input type="radio" className="mc-radio" name={name} checked={checked} disabled={disabled} onChange={onPick} />
                <span className="mc-text">
                    <span className="mc-name-line">
                        <span className="mc-name" title={id}><bdi>{label}</bdi></span>
                    </span>
                    {size && <span className="mc-status"><bdi dir="ltr">{size}</bdi></span>}
                </span>
            </label>
        </li>
    );
}

interface Props {
    plan: SetupPlan;
    selection: Selection;
    onSelection: (selection: Selection) => void;
    onRecheck: () => void;
    gpuOption?: ReactNode;
    disabled?: boolean;
}

/**
 * Models by the job they do. Each job depends on the chat model, so picking one
 * updates the others here rather than leaving the user to work the links out.
 */
export function JobModels({ plan, selection, onSelection, onRecheck, gpuOption, disabled }: Props) {
    const t = useT();
    const groupId = useId();
    const catalog = catalogOf(plan);
    const [showVision, setShowVision] = useState(false);
    const chat = catalog.find((e) => e.id === selection.defaultChat);
    const onNpu = !!chat && isNpu(chat);
    const chatRows = catalog.filter((e) => e.chat_choice && !isEmbedding(e) && (e.gaia_model || e.downloaded) && isNpu(e) === onNpu
        && (e.setup_offer || e.id === selection.defaultChat));
    const verified = chatRows.filter((e) => e.support === 'verified');
    const untested = chatRows.filter((e) => e.support !== 'verified');
    const visionPick = resolveVision(catalog, selection);
    const builtIn = !!chat?.reads_images;
    const useChatOrSkip = builtIn ? visionPick === chat?.id : visionPick === null;
    // The one GAIA would pick, whatever the user picks.
    const visionAdvice = builtIn ? null : resolveVision(catalog, { ...selection, vision: null });
    const visionRows = catalog
        .filter((e) => (isVisionChoice(e, !!plan.experimental_backends) || e.id === plan.vision_model) && (!builtIn || e.id !== chat?.id))
        .sort((a, b) => Number(isVision(b) || b.reads_images) - Number(isVision(a) || a.reads_images));
    const embedder = catalog.find(isEmbedding);
    const extra = (role: string) => catalog.find((e) => isOptional(e) && e.roles.includes(role as never));
    const remote = !!plan.lemonade?.remote;
    const sizeOf = (e: SetupCatalogEntry) => {
        if (e.downloaded) return t(onDiskKey(remote));
        if (e.size_gb === 0) return t('setup.models.status.found');
        return e.size_gb != null ? formatSize(e.size_gb) : '';
    };
    const set = (id: string, on: boolean) => onSelection(toggle(selection, catalog, id, on));
    const chooseChat = (id: string) => onSelection(pickChat(selection, catalog, id));
    const chooseVision = (id: string | null) => onSelection(pickVision(selection, catalog, id));
    const speech = extra('speech');
    const voice = extra('voice');
    const images = sdxlOf(catalog);
    const imagesAllowed = canCreateImages(chat);
    const onServer = imageChoices(catalog);
    const chooseImage = (id: string | null, sdxlOn = false) => onSelection(pickImage(selection, catalog, id, sdxlOn));
    const untestedPicked = chat?.support === 'untested';
    const [showUntested, setShowUntested] = useState(untestedPicked);
    useEffect(() => {
        if (untestedPicked) setShowUntested(true);
    }, [untestedPicked]);

    return (
        <div className="mc">
            <section className="mc-job" aria-labelledby={`${groupId}-chat`}>
                <h3 className="mc-job-title" id={`${groupId}-chat`}><MessageSquare size={18} className="duo" data-hue="sky" aria-hidden="true" /> {t('setup.job.chat')}</h3>
                <ul className="mc-list" role="radiogroup" aria-labelledby={`${groupId}-chat`}>
                    {verified.map((e) => (
                        <RadioRow key={e.id} name={`${groupId}-chat-model`} entry={withModelBudget(e, plan)} checked={e.id === selection.defaultChat} recommended={e.id === plan.recommended_model && !e.tight && e.fits !== false} disabled={disabled} remote={remote} onPick={() => chooseChat(e.id)} />
                    ))}
                </ul>
                {untested.length > 0 && (
                    <details className="mc-more" open={showUntested} onToggle={(ev) => setShowUntested(ev.currentTarget.open)}>
                        <summary>{t('setup.job.showUntested', { n: String(untested.length) })}</summary>
                        <p className="setup-hint">{t('setup.job.untestedNote')}</p>
                        <ul className="mc-list" role="radiogroup" aria-label={t('setup.job.untestedLabel')}>
                            {untested.map((e) => (
                                <RadioRow key={e.id} name={`${groupId}-chat-model`} entry={withModelBudget(e, plan)} checked={e.id === selection.defaultChat} recommended={false} disabled={disabled} remote={remote} onPick={() => chooseChat(e.id)} />
                            ))}
                        </ul>
                    </details>
                )}
                {untestedPicked && <p className="mc-warn" role="note"><AlertTriangle size={13} aria-hidden="true" /> {t('setup.job.untestedPicked')}</p>}
                {plan.lemonade.reachable && (
                    <ExperimentalBackendsSwitch enabled={!!plan.experimental_backends} onChanged={onRecheck} disabled={disabled} />
                )}
            </section>

            <BackendChoice plan={plan} selection={selection} onSelection={onSelection} disabled={disabled} onRecheck={onRecheck} />
            {gpuOption}

            <section className="mc-job" aria-labelledby={`${groupId}-vision`}>
                <h3 className="mc-job-title" id={`${groupId}-vision`}><Image size={18} className="duo" data-hue="rose" aria-hidden="true" /> {t('setup.job.vision')}</h3>
                {visionOffOnNpu(chat) ? (
                    <p className="setup-hint" role="note">{t('setup.job.visionOffNpu', { name: chat?.name ?? '' })}</p>
                ) : builtIn ? (
                    <div className="setup-card">
                        <p className="mc-job-line"><bdi>{t('setup.job.visionBuiltIn', { name: chat?.name ?? '' })}</bdi><span className="setup-ok">{t('setup.job.nothingMore')}</span></p>
                        {!onNpu && (
                            <button type="button" className="link-btn" aria-expanded={showVision} onClick={() => setShowVision((v) => !v)}>
                                {showVision ? t('setup.job.hideVision') : t('setup.job.otherVision')}
                            </button>
                        )}
                    </div>
                ) : (
                    <p className="setup-hint">{t(chat?.vision_label ? 'setup.job.visionUntested' : 'setup.job.visionNeeded', { name: chat?.name ?? '' })}</p>
                )}
                {!onNpu && (!builtIn || showVision) && (
                    <ul className="mc-list" role="radiogroup" aria-labelledby={`${groupId}-vision`}>
                        {visionRows.map((e) => (
                            <RadioRow key={e.id} name={`${groupId}-vision-model`} entry={withModelBudget(e, plan)} checked={visionPick === e.id} recommended={e.id === visionAdvice && e.support === 'verified'} disabled={disabled} remote={remote} onPick={() => chooseVision(e.id)} />
                        ))}
                        <li className={`mc-row${useChatOrSkip ? ' is-ticked' : ''}`}>
                            <label className="mc-row-main">
                                <input
                                    type="radio"
                                    className="mc-radio"
                                    name={`${groupId}-vision-model`}
                                    checked={useChatOrSkip}
                                    disabled={disabled}
                                    onChange={() => chooseVision(builtIn ? null : VISION_NONE)}
                                />
                                <span className="mc-text">
                                    <span className="mc-name">{builtIn ? t('setup.job.useChatForVision') : t('setup.job.skipVision')}</span>
                                    {visionPick === null && !builtIn && <span className="mc-warn" role="note"><AlertTriangle size={13} aria-hidden="true" /> {t('setup.job.skipVisionNote')}</span>}
                                </span>
                            </label>
                        </li>
                    </ul>
                )}
            </section>

            {embedder && (
                <section className="mc-job" aria-labelledby={`${groupId}-docs`}>
                    <h3 className="mc-job-title" id={`${groupId}-docs`}><FileText size={18} className="duo" data-hue="coral" aria-hidden="true" /> {t('setup.job.documents')}</h3>
                    <ul className="mc-list">
                        <CheckRow
                            label={embedder.name}
                            note={t('setup.models.line.documents')}
                            size={sizeOf(embedder)}
                            checked={selection.ticked.has(embedder.id)}
                            disabled={disabled}
                            warning={selection.ticked.has(embedder.id) ? null : t('setup.job.documentsOff')}
                            chips={<ModelTags entry={embedder} recommended />}
                            onChange={(on) => set(embedder.id, on)}
                        />
                    </ul>
                </section>
            )}

            <section className="mc-job" aria-labelledby={`${groupId}-extras`}>
                <h3 className="mc-job-title" id={`${groupId}-extras`}><Sparkles size={18} className="duo" data-hue="violet" aria-hidden="true" /> {t('setup.job.extras')}</h3>
                <p className="setup-hint">{t('setup.job.extrasNote')}</p>
                <ul className="mc-list">
                    {speech && <CheckRow label={t('setup.job.speech')} note={t('setup.job.speechNote')} size={sizeOf(speech)} checked={selection.ticked.has(speech.id)} disabled={disabled} onChange={(on) => set(speech.id, on)} />}
                    {voice && <CheckRow label={t('setup.job.voice')} note={t('setup.job.voiceNote')} size={sizeOf(voice)} checked={selection.ticked.has(voice.id)} disabled={disabled} onChange={(on) => set(voice.id, on)} />}
                    {images && onServer.length === 0 && (
                        <CheckRow
                            label={t('setup.job.images')}
                            note={t('setup.job.imagesNote')}
                            size={sizeOf(images)}
                            checked={selection.ticked.has(images.id)}
                            disabled={disabled || !imagesAllowed}
                            warning={imagesAllowed ? null : t('setup.job.imagesBlocked', { name: chat?.name ?? '' })}
                            onChange={(on) => set(images.id, on)}
                        />
                    )}
                </ul>
            </section>

            {onServer.length > 0 && (
                <section className="mc-job" aria-labelledby={`${groupId}-images`}>
                    <h3 className="mc-job-title" id={`${groupId}-images`}><Palette size={18} className="duo" data-hue="moss" aria-hidden="true" /> {t('setup.job.images')}</h3>
                    <p className="setup-hint">{imagesAllowed ? t('setup.job.imagesOnServer') : t('setup.job.imagesBlocked', { name: chat?.name ?? '' })}</p>
                    <ul className="mc-list" role="radiogroup" aria-labelledby={`${groupId}-images`}>
                        {onServer.map((e) => (
                            <ImageRow key={e.id} name={`${groupId}-image-model`} label={e.name} id={e.id} size={t(onDiskKey(remote))} checked={selection.image === e.id} disabled={disabled || !imagesAllowed} onPick={() => chooseImage(e.id)} />
                        ))}
                        {images && (
                            <ImageRow name={`${groupId}-image-model`} label={images.name} id={images.id} size={sizeOf(images)} checked={!selection.image && selection.ticked.has(images.id)} disabled={disabled || !imagesAllowed} onPick={() => chooseImage(null, true)} />
                        )}
                        <ImageRow name={`${groupId}-image-model`} label={t('setup.job.imagesOff')} checked={!selection.image && !(images && selection.ticked.has(images.id))} disabled={disabled || !imagesAllowed} onPick={() => chooseImage(null)} />
                    </ul>
                </section>
            )}

            <WhatYouGet plan={plan} selection={selection} />
        </div>
    );
}

/** The result of every choice above, in plain words. */
export function WhatYouGet({ plan, selection }: { plan: SetupPlan; selection: Selection }) {
    const t = useT();
    const catalog = catalogOf(plan);
    const name = (id: string | null | undefined) => catalog.find((e) => e.id === id)?.name ?? id ?? t('setup.get.off');
    const ticked = (role: string) => catalog.find((e) => isOptional(e) && !e.image_choice && e.roles.includes(role as never) && selection.ticked.has(e.id));
    const embedder = catalog.find((e) => isEmbedding(e) && selection.ticked.has(e.id));
    const chat = catalog.find((e) => e.id === selection.defaultChat);
    const vision = resolveVision(catalog, selection);
    const voice = [ticked('speech') && t('setup.job.speech'), ticked('voice') && t('setup.job.voice')].filter(Boolean).join(', ');
    return (
        <section className="setup-card" aria-label={t('setup.get.title')}>
            <h3 className="mc-job-title">{t('setup.get.title')}</h3>
            <dl className="setup-summary-list">
                <div><dt>{t('setup.job.chat')}</dt><dd><bdi>{name(selection.defaultChat)}</bdi></dd></div>
                <div><dt>{t('setup.job.vision')}</dt><dd><bdi>{visionOffOnNpu(chat) ? t('setup.get.offNpu') : vision ? name(vision) : t('setup.get.off')}</bdi></dd></div>
                <div><dt>{t('setup.job.documents')}</dt><dd><bdi>{embedder ? embedder.name : t('setup.get.off')}</bdi></dd></div>
                <div><dt>{t('setup.get.voice')}</dt><dd>{voice || t('setup.get.off')}</dd></div>
                <div><dt>{t('setup.job.images')}</dt><dd>{!canCreateImages(chat) ? t('setup.get.notAvailable') : selection.image ? <bdi>{name(selection.image)}</bdi> : ticked('image_creation') ? t('setup.get.on') : t('setup.get.off')}</dd></div>
            </dl>
        </section>
    );
}
