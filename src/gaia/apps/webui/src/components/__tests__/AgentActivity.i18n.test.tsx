// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The timeline in Arabic: each line written once in Arabic and bracketed once
// with the English, and English byte-identical to what it was before.

import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity, stepsSummary, thoughtLabel, toolRowText, type ActivityRow } from '../AgentActivity';
import { stripIsolates } from '../../i18n/registry';
import { readsAs } from '../../test/readsAs';
import { translator } from '../../i18n/useT';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

const ar = translator('ar');
const plain = (text: string) => stripIsolates(text);

function tool(id: number, name: string, opts: Partial<AgentStep> = {}): ActivityRow {
    return { id, type: 'tool', label: 'Using tool', tool: name, active: false, success: true, result: 'ok', timestamp: id, ...opts };
}

afterEach(() => act(() => useChatStore.getState().setLocale('en')));

describe("GAIA's own steps", () => {
    it('names each app review and counts rechecks of the same app', () => {
        const narration = 'Checking desktop and phone layouts';
        const checking = tool(1, 'verify_app', { narration, active: true, success: undefined });
        expect(toolRowText(checking)).toBe(narration);
        const checked = tool(1, 'verify_app', { narration });
        expect(toolRowText(checked)).toBe('Checked desktop and phone layouts');
        expect(stepsSummary([checked, tool(2, 'verify_app')])).toBe('Ran 2 app checks');
    });

    it('names the attach step in the UI language, not by its English narration', () => {
        const step = tool(1, 'index_documents', { narration: 'Indexing documents', active: true, success: undefined, result: undefined });
        expect(toolRowText(step)).toBe('Adding documents');
        expect(plain(toolRowText(step, ar))).toBe('إضافة المستندات (Adding documents)');
    });
});

describe('folded-run summary', () => {
    const rows = [tool(1, 'index_documents'), tool(2, 'query_specific_file'), tool(3, 'query_specific_file')];

    it('stays byte-identical in English', () => {
        expect(stepsSummary(rows)).toBe('Added documents, searched 2 documents');
    });

    it('reads in Arabic with the whole English line in brackets once', () => {
        expect(plain(stepsSummary(rows, ar))).toBe('أضاف المستندات، بحث في مستندات (2) (Added documents, searched 2 documents)');
    });

    it('says how many more kinds there were', () => {
        const many = [
            tool(1, 'index_documents'), tool(2, 'query_documents'), tool(3, 'read_file'),
            tool(4, 'web_search'), { id: 5, type: 'error', label: 'x', timestamp: 5 } as ActivityRow,
        ];
        expect(stepsSummary(many)).toBe('Added documents, searched your documents, read 1 file and 2 more');
        expect(plain(stepsSummary(many, ar)))
            .toBe('أضاف المستندات، بحث في مستنداتك، قرأ ملفًا و2 أخرى (Added documents, searched your documents, read 1 file and 2 more)');
    });

    it('names plans, errors, policy blocks and pure reasoning', () => {
        expect(plain(stepsSummary([{ id: 1, type: 'plan', label: 'p', timestamp: 1 } as ActivityRow], ar)))
            .toBe('وضع خطة (Made a plan)');
        expect(plain(stepsSummary([{ id: 1, type: 'policy_alert', label: 'p', timestamp: 1 } as ActivityRow], ar)))
            .toBe('محظور بموجب السياسة (Blocked by policy)');
        expect(plain(stepsSummary([], ar))).toBe('فكّر في الأمر (Thought it through)');
    });

    it('names a skill the agent picked up', () => {
        const skill = tool(1, 'load_skill', { narration: 'Loading skill: meeting-notes' });
        expect(stepsSummary([skill])).toBe('Used meeting-notes skill');
        expect(plain(stepsSummary([skill], ar))).toBe('استخدم مهارة meeting-notes (Used meeting-notes skill)');
    });

    it('names a skill GAIA picked up for the model the same way', () => {
        const skill = tool(1, 'use_skill', { detail: 'analyze-recording', narration: 'Using skill: analyze-recording' });
        expect(stepsSummary([skill])).toBe('Used analyze-recording skill');
        expect(plain(stepsSummary([skill], ar))).toBe('استخدم مهارة analyze-recording (Used analyze-recording skill)');
    });

    it('names a skill that could not be loaded', () => {
        const failed = tool(1, 'load_skill', { narration: 'Loading skill: meeting-notes', success: false });
        expect(stepsSummary([failed])).toBe('Could not use meeting-notes skill');
        expect(plain(stepsSummary([failed], ar))).toBe('تعذّر استخدام مهارة meeting-notes (Could not use meeting-notes skill)');
    });
});

describe('skill in use row', () => {
    const skill = tool(1, 'use_skill', { detail: 'analyze-recording', narration: 'Using skill: analyze-recording' });

    it('says which skill in English', () => {
        expect(toolRowText(skill)).toBe('Using skill: analyze-recording');
    });

    it('says it in Arabic, not in the English narration', () => {
        expect(plain(toolRowText(skill, ar))).toBe('يستخدم مهارة: analyze-recording (Using skill: analyze-recording)');
    });
});

describe('thought label', () => {
    it.each([
        [true, undefined, 'جارٍ التفكير (Thinking)'],
        [false, 8_400, 'فكّر لمدة 8s (Thought for 8s)'],
        [false, 400, 'فكّر (Thought)'],
    ])('live %s, %s ms', (live, ms, label) => {
        expect(plain(thoughtLabel(live, ms, ar))).toBe(label);
    });
});

it('renders a failed skill reload in Arabic in the timeline', () => {
    act(() => useChatStore.getState().setLocale('ar'));
    const label = "Skill 'meeting-notes' was not restored after settings changed: its files could not be found. Reload it if needed.";
    const warning: AgentStep = { id: 1, type: 'status', label, success: false, timestamp: 1 };
    render(<AgentActivity steps={[warning]} isActive={false} />);
    expect(screen.getByRole('status')).toHaveTextContent('تعذّر العثور على ملفاتها');
    expect(screen.getByRole('status')).toHaveTextContent('meeting-notes');
});

describe('tool rows', () => {
    it('translates the document search card and its full title in Arabic', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        const step = tool(1, 'query_documents', { narration: 'Searching your documents: meeting notes' });
        const { container } = render(<AgentActivity steps={[step]} isActive={false} keepOpen />);
        const card = container.querySelector<HTMLButtonElement>('.flow-tool-header')!;
        expect(card).toHaveTextContent('استعلم في المستندات');
        expect(card).toHaveTextContent('meeting notes');
        expect(card.title).toContain('الاستعلام في المستندات');
        expect(card.title).toContain('meeting notes');
    });

    it.each(['query_documents', 'search_indexed_chunks'] as const)('translates the shared document search wording for %s', (name) => {
        const narration = 'Searching your documents';
        const step = tool(1, name, { narration });
        const running = { ...step, active: true, success: undefined, result: undefined };
        expect(toolRowText(running)).toBe('Searching your documents');
        expect(toolRowText(step)).toBe('Searched your documents');
        expect(toolRowText(running, ar)).toBe(ar(`tool.${name}.active`));
        expect(toolRowText(step, ar)).toBe(ar(`tool.${name}.done`));
        const detailed = toolRowText({ ...step, narration: `${narration}: meeting notes` }, ar);
        expect(plain(detailed)).toBe(`${plain(ar(`tool.${name}.done`))}: meeting notes`);
    });

    it.each([
        ['edit_image', 'Edited image', 'Editing image', 'عدّل صورة'],
        ['upscale_image', 'Upscaled image', 'Upscaling image', 'رفع دقة صورة'],
        ['generate_3d_model', 'Made 3D model', 'Making 3D model', 'أنشأ نموذجًا ثلاثي الأبعاد'],
    ])('labels %s while running and after completion', (name, done, active, arabic) => {
        expect(toolRowText(tool(1, name))).toBe(done);
        expect(toolRowText(tool(1, name, { active: true, success: undefined, result: undefined }))).toBe(active);
        expect(plain(toolRowText(tool(1, name), ar))).toBe(`${arabic} (${done})`);
    });

    it('says a failed call failed, in one bracket', () => {
        const failed = tool(1, 'query_documents', { success: false, result: 'timeout' });
        expect(toolRowText(failed)).toBe('Searching your documents failed');
        expect(plain(toolRowText(failed, ar))).toBe('تعذّر: الاستعلام في المستندات (Searching your documents failed)');
    });

    it('labels a tool it has no entry for by its name', () => {
        expect(plain(toolRowText(tool(1, 'make_chart', { active: true, success: undefined, result: undefined }), ar)))
            .toBe('استخدام make chart (Using make chart)');
    });

    it('renders the folded summary in Arabic in the timeline', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<AgentActivity steps={[tool(1, 'index_documents'), tool(2, 'query_specific_file')]} isActive={false} />);
        expect(screen.getByText(readsAs('أضاف المستندات، بحث في مستند (Added documents, searched 1 document)'))).toBeInTheDocument();
    });
});
