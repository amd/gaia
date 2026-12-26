// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import { AlertTriangle, CalendarClock } from 'lucide-react';
import { useT } from '../i18n/useT';
import type { AutomationOrigin } from '../types';
import { automationDue, automationKind, automationName } from '../utils/automationNote.core';
import './AutomationNote.css';

/** What it is, and its name unless the text already says it. */
export function AutomationHeading({ origin, text, failed }: { origin: AutomationOrigin; text: string; failed?: boolean }) {
    const t = useT();
    const name = automationName(origin, text);
    return (
        <>
            {automationKind(origin.kind, t)}
            {name && <>{' · '}<bdi>{name}</bdi></>}
            {failed && <span className="automation-note-failed">{t('automation.problem')}</span>}
        </>
    );
}

/** When it was due, and that it is late when it is. */
export function AutomationDue({ origin }: { origin: AutomationOrigin }) {
    const t = useT();
    return (
        <span className={`automation-note-due${origin.late ? ' is-late' : ''}`}>
            {automationDue(origin, t)}
        </span>
    );
}

/** A reminder, summary or alert in the chat it was asked for in. */
export function AutomationNote({ origin, text, failed, actions, children }: {
    origin: AutomationOrigin;
    text: string;
    failed?: boolean;
    actions?: ReactNode;
    children: ReactNode;
}) {
    const Icon = failed ? AlertTriangle : CalendarClock;
    return (
        <div className={`automation-note${failed ? ' is-failed' : ''}`} role="note">
            <div className="automation-note-head">
                <Icon size={14} aria-hidden="true" />
                <span className="automation-note-title"><AutomationHeading origin={origin} text={text} failed={failed} /></span>
                <AutomationDue origin={origin} />
            </div>
            <div className="automation-note-body">{children}</div>
            {actions}
        </div>
    );
}
