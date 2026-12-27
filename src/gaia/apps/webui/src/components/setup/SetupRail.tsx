// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { FileText } from 'lucide-react';
import { useT } from '../../i18n/useT';
import { StatusRing } from '../StatusRing';

export interface RailStep {
    id: string;
    label: string;
    status: 'done' | 'current' | 'active' | 'failed' | 'pending';
    /** The step on screen, which may be behind where setup is. */
    shown?: boolean;
    /** Open it. Only steps setup has reached can be opened. */
    onOpen?: () => void;
}

const RING = { done: 'ready', active: 'working', failed: 'failed' } as const;

interface Props {
    steps: RailStep[];
    /** Whether the logs and the report are open under the screen. */
    helpOpen: boolean;
    onHelp: () => void;
}

/** The steps of setup and the way to its logs, always in view. */
export function SetupRail({ steps, helpOpen, onHelp }: Props) {
    const t = useT();
    return (
        <div className="setup-rail">
            <nav className="setup-rail-steps" aria-label={t('setup.rail.label')}>
                <p className="setup-rail-title">{t('setup.title')}</p>
                <ol className="setup-rail-list">
                    {steps.map((s, i) => {
                        const icon = s.status === 'current' || s.status === 'pending'
                            ? <span className="setup-rail-num">{i + 1}</span>
                            : <StatusRing status={RING[s.status]} size={20} />;
                        const body = <>{icon}<span className="setup-rail-label">{s.label}</span></>;
                        const cls = `setup-rail-step is-${s.status}${s.shown ? ' is-shown' : ''}`;
                        const current = s.shown ? 'step' : undefined;
                        return (
                            <li key={s.id}>
                                {s.onOpen
                                    ? <button type="button" className={cls} onClick={s.onOpen} title={s.label}>{body}</button>
                                    : <span className={cls} aria-current={current}>{body}</span>}
                            </li>
                        );
                    })}
                </ol>
            </nav>
            <div className="setup-rail-help">
                <p className="setup-rail-group">{t('setup.logs.help')}</p>
                <button type="button" className="setup-help-toggle" onClick={onHelp} aria-expanded={helpOpen} aria-controls="setup-help">
                    <FileText size={18} className="duo" data-hue="coral" aria-hidden="true" />
                    <span>{t('setup.logs.entry')}</span>
                </button>
            </div>
        </div>
    );
}
