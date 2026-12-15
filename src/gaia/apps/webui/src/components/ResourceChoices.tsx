// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId } from 'react';
import type { MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import {
    HARDWARE_KINDS,
    MODEL_KINDS,
    tileVisible,
    useResourceMonitorStore,
    type TempUnit,
    type TileKind,
} from '../stores/resourceMonitorStore';
import './ResourceChoices.css';

/** Each stat's name, as the chooser and the Undo note say it. */
export const KIND_TEXT = {
    cpu: 'resources.cpu',
    gpu: 'resources.gpu',
    npu: 'resources.npu',
    memory: 'resources.memory',
    network: 'resources.network',
    power: 'resources.power',
    temp: 'resources.temp',
    speed: 'resources.speed',
    first: 'resources.first',
    reading: 'resources.readingSpeed',
    cost: 'resources.cost',
} as const satisfies Record<TileKind, MessageKey>;

const UNITS: readonly TempUnit[] = ['C', 'F'];

/** Which stats the resource strip shows, whether new ones appear on their own, and the temperature unit. */
export function ResourceChoices() {
    const t = useT();
    const s = useResourceMonitorStore();
    const id = useId();

    const state = (kind: TileKind): string | null => {
        if (s.off.includes(kind)) return t('resources.chooser.off');
        if (s.closed.includes(kind)) return t('resources.chooser.closed');
        if (s.auto && !s.shown.includes(kind)) return t('resources.chooser.whenActive');
        return null;
    };

    const group = (title: string, kinds: readonly TileKind[]) => (
        <fieldset className="resource-choices-group">
            <legend>{title}</legend>
            {kinds.map((kind) => {
                const note = state(kind);
                return (
                    <label key={kind} className="resource-choice">
                        <input
                            type="checkbox"
                            id={`${id}-${kind}`}
                            checked={tileVisible(s, kind)}
                            onChange={(e) => s.setTile(kind, e.target.checked)}
                        />
                        {/* Like the strip's tile labels: CPU, GPU and NPU stay as named. */}
                        <span><bdi>{t(KIND_TEXT[kind])}</bdi></span>
                        {note && <span className="resource-choice-note">{note}</span>}
                    </label>
                );
            })}
        </fieldset>
    );

    return (
        <div className="resource-choices">
            <label className="resource-choice resource-choice-auto">
                <input type="checkbox" id={`${id}-auto`} checked={s.auto} onChange={(e) => s.setAuto(e.target.checked)} />
                <span>{t('resources.chooser.auto')}</span>
            </label>
            <div className="resource-choices-groups">
                {group(t('resources.chooser.pc'), HARDWARE_KINDS)}
                {group(t('resources.chooser.model'), MODEL_KINDS)}
            </div>
            <div className="resource-choices-unit" role="radiogroup" aria-labelledby={`${id}-unit`}>
                <span id={`${id}-unit`}>{t('resources.chooser.unit')}</span>
                <span className="resource-unit-seg">
                    {UNITS.map((unit) => (
                        <button
                            key={unit}
                            type="button"
                            role="radio"
                            aria-checked={s.unit === unit}
                            className={s.unit === unit ? 'is-on' : undefined}
                            onClick={() => s.setUnit(unit)}
                        >
                            <bdi dir="ltr">°{unit}</bdi>
                        </button>
                    ))}
                </span>
            </div>
            <button type="button" className="resource-hidden-undo resource-choices-reset" onClick={s.resetTiles}>
                {t('resources.chooser.reset')}
            </button>
        </div>
    );
}
