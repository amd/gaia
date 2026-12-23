// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What a working chat's row says it is doing, in the words of the chat's own live line. */

import { toolRowText } from '../components/AgentActivity';
import { glossParts, stripIsolates, type MessageKey } from '../i18n/registry';
import { dateLocale, tEn, type Translate } from '../i18n/translator';
import type { AgentStep, RunAsk, RunStep } from '../types';
import { visibleText } from './calendarApproval.core';
import { eyesPhase } from './gaiaEyes';
import { localizeLiveStatus, splitToolAction } from './liveStatus';
import { PATH_ACCESS_TOOL, PROJECT_TRUST_TOOL, pathAccessTitle } from './permissionPrompts.core';

export interface RunStepView {
    act: 'think' | 'read' | 'tool';
    /** The coloured word. */
    word: string;
    /** The step in plain words; empty when the word says it all. */
    detail: string;
}

const say = (t: Translate, act: RunStepView['act'], word: MessageKey, detail = ''): RunStepView => ({ act, word: t.bare(word), detail });

/** The longest action a row can say as its word and still have room for a name. */
const MAX_WORD = 18;

/** A label without its English half. */
export const withoutGloss = (text: string) =>
    glossParts(text)?.filter((part) => !part.gloss).map((part) => part.text.trimEnd()).join('') ?? text;

type Call = Pick<RunStep, 'tool' | 'detail' | 'narration' | 'mcp_server' | 'mcp_server_label' | 'mcp_tool' | 'model_title'>;

/** The call as the chat's timeline knows it, so both say it the same way. */
function asToolStep(step: Call): AgentStep {
    return {
        id: 0, type: 'tool', label: '', active: true, timestamp: 0,
        tool: step.tool ?? undefined, detail: step.detail ?? undefined, narration: step.narration ?? undefined,
        mcpServer: step.mcp_server ?? undefined, mcpServerLabel: step.mcp_server_label ?? undefined, mcpTool: step.mcp_tool ?? undefined,
        ...(step.model_title ? { modelTitle: true } : {}),
    };
}

/** `line` as a word and what it is about: "Reading · Halden.pdf", "Writing file · notes.txt", "Working · Making the chart". */
function named(act: RunStepView['act'], line: string, t: Translate): RunStepView {
    const [action, name] = splitToolAction(t, line) ?? [];
    const read = act === 'read' ? name ?? /^Reading (.+)$/s.exec(line)?.[1] : undefined;
    if (read) return say(t, act, 'row.status.reading', stripIsolates(read));
    const word = action && stripIsolates(withoutGloss(action));
    if (word && name && word.length <= MAX_WORD) return { act, word, detail: stripIsolates(name) };
    return say(t, act, 'row.status.running', line);
}

/** The view of a running call; `status` is its latest progress line, from the backend in English. */
export function toolStepView(step: AgentStep, status: string | null | undefined, t: Translate): RunStepView {
    const reads = [status ?? '', toolRowText(step, tEn, false)].some((line) => eyesPhase(line, false) === 'read');
    const act = reads ? 'read' : 'tool';
    return named(act, status ? localizeLiveStatus(t, status) : toolRowText(step, t, false), t);
}

/** The view of the step GET /api/chat/active reports for a chat; an unknown step is only "Working". */
export function runStepView(step: RunStep | undefined, t: Translate): RunStepView {
    switch (step?.kind) {
        case 'thinking':
            return say(t, 'think', 'activity.thinking');
        case 'writing':
            return say(t, 'think', 'activity.writing');
        case 'tool':
            return toolStepView(asToolStep(step), step.status, t);
        case 'status': {
            const phase = eyesPhase(step.status ?? '', false);
            if (phase === 'think') return say(t, 'think', 'activity.thinking');
            return named(phase === 'read' ? 'read' : 'tool', localizeLiveStatus(t, step.status ?? ''), t);
        }
        default:
            return say(t, 'tool', 'row.status.running');
    }
}

/** What a paused chat wants, in one line; empty when the backend has not said. */
export function runAskText(ask: RunAsk | undefined, t: Translate): string {
    if (!ask) return '';
    if (ask.question) return visibleText(ask.question, false);
    if (!ask.tool) return '';
    if (ask.tool === PATH_ACCESS_TOOL) return pathAccessTitle({ kind: ask.path_kind }, false, t);
    if (ask.tool === PROJECT_TRUST_TOOL) return t('prompt.trust.title');
    return toolRowText(asToolStep(ask), t, false);
}

const MINUTE = 60_000;

/** How long a job has run, in short words: "8 sec", "3 min", "1 hr 5 min". */
export function runTime(ms: number, t: Translate): string {
    const say = (n: number, unit: 'second' | 'minute' | 'hour') =>
        new Intl.NumberFormat(dateLocale(t), { style: 'unit', unit, unitDisplay: 'short' }).format(n);
    if (ms < MINUTE) return say(Math.max(0, Math.floor(ms / 1000)), 'second');
    const minutes = Math.floor(ms / MINUTE);
    if (minutes < 60) return say(minutes, 'minute');
    const rest = minutes % 60;
    return [say(Math.floor(minutes / 60), 'hour'), rest ? say(rest, 'minute') : ''].filter(Boolean).join(' ');
}
