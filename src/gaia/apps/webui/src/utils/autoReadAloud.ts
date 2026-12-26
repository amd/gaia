// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { AgentStep } from '../types';
import { desktopOperation } from './agentActivity.core';

export { readsAloudWhenDone } from './autoReadAloud.core';

// Automatic playback only. Leave the written reply and manual Read Aloud
// intact, including for people who want every label read back to them.
export function automaticSpeech(content: string, steps: AgentStep[], request: string): string {
    if (!request || /\b(all|each|every|everything|entire|full|verbatim|exactly|complete|enumerate|list|individually|one by one|read aloud)\b/i.test(request)
        || content.includes('~~~') || content.includes('```')) return content;
    const desktop = steps.filter(step => step.type === 'tool' && step.tool === 'pc_app');
    if (!desktop.some(step => desktopOperation(step.detail) === '_controls')
        || desktop.some(step => step.success === false || !['_controls', '_find'].includes(desktopOperation(step.detail)))) return content;

    // Only compact a whole group of plain English labels. Keep surrounding
    // prose (including caveats and selected controls) exactly as written.
    const lines = content.split('\n');
    for (let i = 0; i < lines.length; i++) {
        const heading = lines[i].replace(/[*#]/g, '').trim().replace(/\s+/g, ' ');
        const group = /^(?:drawing )?(tools|shapes|icons|buttons)(?: group)?(?: \((\d+) \1\)| (\([^()]+\)))?:?$/i.exec(heading);
        if (!group) continue;
        let end = i + 1;
        if (lines[end]?.trim() === '') end++;
        const labels: string[] = [];
        while (end < lines.length && /^[-*+] /.test(lines[end])) {
            for (const label of lines[end++].slice(2).split(',')) labels.push(label.trim());
        }
        if (labels.length < 10 || new Set(labels).size !== labels.length || (group[2] && Number(group[2]) !== labels.length)
            || (end < lines.length && lines[end].trim() !== '')
            || labels.some(label => !/^[A-Z][a-z-]*(?: [A-Za-z-]+){0,3}$/.test(label)
                || /\b(selected|active|disabled|enabled|missing|unavailable|not|failed|warning)\b/i.test(label))) continue;
        const note = group[3] ? group[3].slice(1, -1) + '. ' : '';
        lines[i] = note + 'The chat lists ' + labels.length + ' ' + group[1].toLowerCase() + ', including '
            + labels[0] + ', ' + labels[1] + ' and ' + labels[2] + '.';
        lines.fill('', i + 1, end);
        i = end - 1;
    }
    return lines.join('\n');
}
