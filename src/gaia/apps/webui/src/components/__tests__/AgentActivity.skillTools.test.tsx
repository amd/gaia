// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Cards from a skill ("guides/show_recipe") name what they did, never the raw tool id.

import { describe, expect, it } from 'vitest';
import { stepsSummary, toolRowText, type ActivityRow } from '../AgentActivity';
import { stripIsolates } from '../../i18n/registry';
import { translator } from '../../i18n/useT';

const ar = translator('ar');

function tool(id: number, name: string): ActivityRow {
    return { id, type: 'tool', label: `Ran ${name}`, tool: name, active: false, success: true, result: 'ok', timestamp: id };
}

describe('skill card tools', () => {
    it('summarizes a recipe and a loan calculator in words', () => {
        expect(stepsSummary([tool(1, 'guides/show_recipe'), tool(2, 'calculators/show_loan_calculator')]))
            .toBe('Showed a recipe, showed a loan calculator');
    });

    it('says it in Arabic without the tool id', () => {
        const line = stripIsolates(stepsSummary([tool(1, 'guides/show_recipe')], ar));
        expect(line).toContain('عرض وصفة');
        expect(line).not.toContain('guides');
    });

    it('labels the live row of a card tool', () => {
        expect(toolRowText({ ...tool(1, 'guides/show_workout'), active: true, success: undefined, result: undefined }))
            .toBe('Showing a workout');
    });

    it("uses the card's own label over the server's name-only guess, in each language", () => {
        const step = { ...tool(1, 'calculators/show_tip_calculator'), narration: 'Running calculators/show tip calculator' };
        expect(toolRowText(step)).toBe('Showed a tip calculator');
        const live = { ...step, active: true, success: undefined, result: undefined };
        expect(toolRowText(live)).toBe('Showing a tip calculator');
        expect(stripIsolates(toolRowText(live, ar))).not.toContain('Running');
    });

    it('keeps the detail when the name-only guess carries one', () => {
        const step = { ...tool(1, 'weather/compare_cities'), narration: 'Running weather/compare cities: Paris' };
        expect(toolRowText(step)).toBe('Used compare cities: Paris');
    });

    it('shortens a long path in that detail, as every other row does', () => {
        const path = 'C:\\Users\\someone\\Documents\\Reports\\Quarterly\\2026\\q3-summary.pdf';
        const step = { ...tool(1, 'reports/summarize_pdf'), narration: `Running reports/summarize pdf: ${path}` };
        expect(toolRowText(step)).toBe('Used summarize pdf: …\\2026\\q3-summary.pdf');
    });

    it('leaves a narration the server wrote for the tool alone', () => {
        const step = { ...tool(1, 'calculators/show_tip_calculator'), narration: 'Writing file: notes.txt' };
        expect(toolRowText(step)).toBe('Writing file: notes.txt');
    });

    it('drops the skill name from a tool that has no label', () => {
        expect(stepsSummary([tool(1, 'weather/compare_cities')])).toBe('Used compare cities');
    });
});

describe('desktop app activity', () => {
    const step = { ...tool(1, 'pc_app'), detail: '{"operation":"controls","app":"app:time"}' };

    it('describes actions and keeps private arguments out of the timeline', () => {
        expect(toolRowText({ ...step, active: true, narration: 'Running pc app' })).toBe('Inspecting controls');
        expect(stepsSummary([step, { ...step, id: 2, detail: 'operation: select, control: Timer [123abc]' }]))
            .toBe('Inspected controls, selected item');
        expect(toolRowText({ ...step, detail: '{"operation":"type","value":"personal"}' })).toBe('Used desktop apps');
        expect(toolRowText({ ...step, detail: '{' })).toBe('Used desktop apps');
    });

    it('distinguishes a user interruption from an actual failure', () => {
        const paused = { ...step, success: false, result: 'error: The user is active. Pause until they ask to resume.' };
        expect(toolRowText(paused)).toBe('Desktop control paused for your input');
        expect(stepsSummary([paused])).toBe('Desktop control paused for your input');
        expect(toolRowText({ ...paused, result: 'error: Unknown control' })).toContain('failed');
    });
});
