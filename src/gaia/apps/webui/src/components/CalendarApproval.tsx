// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, type ReactNode } from 'react';
import { useT } from '../i18n/useT';
import {
    calendarFacts, calendarWhen, CALENDAR_WRITE_TOOLS, markStrayDirection, unseen, unseenWith, visibleName, visibleText, visibleWith,
    unseenCommand, unseenStrict, visibleCommand, visibleStrict,
} from '../utils/calendarApproval.core';

export {
    CALENDAR_WRITE_TOOLS, markStrayDirection, unseen, unseenCommand, unseenStrict, unseenWith, visibleCommand, visibleName, visibleStrict, visibleText, visibleWith,
};

/**
 * Each run of strong right-to-left letters, and each run of Arabic-Indic digits,
 * as its own `<bdi>`. Plain bidi would pull European numbers after an RTL run
 * into that run and read them backwards (`x = ع 10 - 3` drawn as `x = 3 - 10 ع`);
 * isolated runs stay where they were written, so what is approved reads as saved.
 * Spaces, punctuation and numbers stay inside a letter run only when another
 * letter of the run follows, so a whole RTL phrase (with its number) reads as
 * one phrase; digit runs are consecutive digits.
 */
const ARABIC_INDIC_DIGIT = /^[\u0660-\u0669\u06F0-\u06F9]$/;
const RTL_LETTER = /^[\u0590-\u08FF\uFB1D-\uFB4F\uFB50-\uFDFF\uFE70-\uFEFF\u{1E900}-\u{1E95F}]$/u;
const RUN_NEUTRAL = /^[\u0020\u0009\u00A0\p{M}\p{Nd}\p{P}\p{S}\u200C\u200D]$/u;

type RunKind = 'letters' | 'digits';

function runKind(char: string): RunKind | null {
    if (ARABIC_INDIC_DIGIT.test(char)) return 'digits';
    if (RTL_LETTER.test(char)) return 'letters';
    return null;
}

export function IsolatedRuns({ text }: { text: string }) {
    const chars = [...text];
    const parts: ReactNode[] = [];
    let plain = '';
    let at = 0;
    const flush = () => {
        if (plain) parts.push(plain);
        plain = '';
    };
    while (at < chars.length) {
        const kind = runKind(chars[at]);
        if (!kind) {
            plain += chars[at];
            at += 1;
            continue;
        }
        let end = at + 1;
        let next = at + 1;
        while (next < chars.length) {
            if (runKind(chars[next]) === kind) {
                end = next + 1;
                next += 1;
                continue;
            }
            // Digit runs end at the first non-digit; letter runs keep what sits
            // between their words (spaces, punctuation, numbers) only when
            // another letter of the run follows.
            if (kind === 'digits' || !RUN_NEUTRAL.test(chars[next])) break;
            let after = next;
            while (after < chars.length && RUN_NEUTRAL.test(chars[after])) after += 1;
            if (after >= chars.length || runKind(chars[after]) !== kind) break;
            next = after;
        }
        flush();
        parts.push(<bdi key={at}>{chars.slice(at, end).join('')}</bdi>);
        at = end;
    }
    flush();
    return <>{parts}</>;
}

function Name({ value }: { value: string }) {
    return <bdi dir="auto"><IsolatedRuns text={value} /></bdi>;
}

/** The title, time, account and people a calendar approval turns on, with no click needed. */
export function CalendarApproval({ tool, args }: { tool: string; args: Record<string, unknown> }) {
    const t = useT();
    const { rows, peopleLabel, people, unseenNote } = calendarFacts(tool, args, t);
    return (
        <>
        <dl className="perm-card-facts" data-testid="perm-calendar">
            {rows.map(({ label, value }) => (
                <Fragment key={label}>
                    <dt>{label}</dt>
                    <dd>
                        {value.kind === 'when' ? <When when={value.when} /> : value.ltr ? <bdi dir="ltr">{value.text}</bdi> : <Name value={value.text} />}
                    </dd>
                </Fragment>
            ))}
            <dt>{peopleLabel}</dt>
            <dd>
                {people.length > 0 && (
                    <div className="perm-card-people" tabIndex={0}>
                        {people.map((person) => <Name key={person} value={person} />)}
                    </div>
                )}
            </dd>
        </dl>
        {unseenNote && <p className="perm-card-risk" role="note" data-testid="perm-calendar-unseen">{unseenNote}</p>}
        </>
    );
}

function When({ when }: { when: ReturnType<typeof calendarWhen> }) {
    const t = useT();
    if (when.raw !== undefined) return <bdi dir="ltr">{when.raw}</bdi>;
    return <><bdi dir="auto">{when.text}</bdi>{when.allDay ? ` (${t('permission.calendar.allDay')})` : null}</>;
}
