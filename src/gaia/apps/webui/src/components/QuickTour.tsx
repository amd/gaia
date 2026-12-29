// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId, useRef } from 'react';
import { ArrowRight, ChevronLeft, X } from 'lucide-react';
import { useT } from '../i18n/useT';
import { StarterPrint } from './StarterPrint';
import './QuickTour.css';

const STOPS = [
    { id: 'prompt', topic: 'cards.try.checklist' },
    { id: 'files', topic: 'files' },
    { id: 'privacy', topic: 'privacy' },
    { id: 'tools', topic: 'coding' },
] as const;

export type TourStop = typeof STOPS[number]['id'];

/** A guide beside the live composer. It never sends, attaches files or changes settings. */
export function QuickTour({ stop, onStep, onExample }: {
    stop: TourStop;
    onStep: (step: TourStop | null) => void;
    onExample?: () => void;
}) {
    const t = useT();
    const id = useId();
    const advance = useRef<HTMLButtonElement>(null);
    const index = STOPS.findIndex((s) => s.id === stop);
    const next = STOPS[index + 1];
    const prev = STOPS[index - 1];
    return (
        <section className="quick-tour" aria-label={t('tour.title')}>
            <div className="tour-art" key={stop}><StarterPrint topic={STOPS[index].topic} /></div>
            <div className="tour-body">
                <div role="status" aria-atomic="true" id={id}>
                    <h2>
                        <bdi dir="ltr">{index + 1} / {STOPS.length}</bdi>
                        {t(`tour.${stop}.title`)}
                    </h2>
                    <p>{t(`tour.${stop}.hint`)}</p>
                </div>
                <div className="tour-controls">
                    {stop === 'prompt' && onExample && (
                        <button type="button" className="link-btn" onClick={onExample}>{t('tour.try')}</button>
                    )}
                    {prev && (
                        <button type="button" className="tour-back" onClick={() => {
                            // Back disappears on the first stop. Keep keyboard navigation inside the tour.
                            if (index === 1) advance.current?.focus();
                            onStep(prev.id);
                        }}>
                            <ChevronLeft size={14} aria-hidden="true" />{t('setup.back')}
                        </button>
                    )}
                    <button type="button" ref={advance} autoFocus className="tour-next" aria-describedby={id} onClick={() => onStep(next?.id ?? null)}>
                        {next ? t('tour.next') : t('cards.done')}
                        {next && <ArrowRight size={14} aria-hidden="true" />}
                    </button>
                </div>
            </div>
            <button type="button" className="tour-close btn-icon" onClick={() => onStep(null)} aria-label={t('tour.close')} title={t('tour.close')}>
                <X size={15} aria-hidden="true" />
            </button>
        </section>
    );
}
