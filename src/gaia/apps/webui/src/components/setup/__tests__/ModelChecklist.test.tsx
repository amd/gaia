// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ModelChecklist } from '../ModelChecklist';
import { initialSelection } from '../selection';
import { FLM, GEMMA, QWEN, entry, plan } from './fixtures';

const QWEN_VL = entry({
    id: 'Qwen3-VL-4B-Instruct-GGUF', name: 'Qwen3 VL 4B', roles: ['vision'], size_gb: 3.3, full_size_gb: 3.3,
    chat_choice: false,
});

function renderSettings(catalog: Parameters<typeof plan>[0]) {
    const p = plan(catalog);
    render(
        <>
            <h2 id="h">Models</h2>
            <ModelChecklist plan={p} selection={initialSelection(p)} onToggle={vi.fn()} onDefaultChat={vi.fn()} labelledBy="h" place="settings" />
        </>,
    );
}

describe('image-reading caveat in Settings', () => {
    it('stays quiet about an unticked image model when another one is on this PC', () => {
        renderSettings([{ ...GEMMA, downloaded: true, size_gb: 0 }, QWEN_VL]);
        expect(screen.queryByText(/can’t read images or screenshots/)).not.toBeInTheDocument();
    });

    it('warns when no image-reading model is ticked or on this PC', () => {
        renderSettings([{ ...GEMMA, selected: false, planned: false, recommended: false, gaia_model: true }, QWEN_VL]);
        expect(screen.getAllByText(/can’t read images or screenshots/).length).toBeGreaterThan(0);
    });
});

describe('fit unknown in Settings', () => {
    it("blames the model's unknown need, not the PC's memory, when the PC's memory is known", () => {
        renderSettings([{ ...QWEN_VL, fits: null, need_gb: null, capacity_gb: 40.2 }]);
        expect(screen.getByText(/doesn’t know how much memory this model needs/)).toBeInTheDocument();
        expect(screen.queryByText(/couldn’t read this PC’s memory/)).not.toBeInTheDocument();
    });

    it("still blames the PC's memory when that is what couldn't be read", () => {
        renderSettings([{ ...QWEN_VL, fits: null, need_gb: null, capacity_gb: null }]);
        expect(screen.getByText(/couldn’t read this PC’s memory/)).toBeInTheDocument();
    });
});

describe('a model whose files are on this PC but not yet registered', () => {
    it('says it is here and will be checked, not that it downloads', () => {
        renderSettings([{ ...GEMMA, downloaded: false, size_gb: 0, partial: false }]);
        expect(screen.getByText('On this PC, checked during setup')).toBeInTheDocument();
        expect(screen.queryByText(/Download 0/)).not.toBeInTheDocument();
    });
});

describe('models GAIA has not proven (#10947)', () => {
    const notOffered = { ...FLM, id: 'lfm2-1.2b-FLM', name: 'LFM2 1.2B (NPU)', chat_choice: false };
    const untested = { ...FLM, support: 'untested' as const };
    const qwenNpu = entry({ id: 'qwen4-35b-a3b-FLM', name: 'Qwen4 35B A3B (NPU)', recipe: 'flm', support: 'untested', fits: null, need_gb: null, capacity_gb: null });

    it('offers as the default only what the plan lets be the chat model', () => {
        renderSettings([QWEN, untested, notOffered]);
        const options = screen.getByRole('combobox', { name: 'Default chat model' }).querySelectorAll('option');
        expect([...options].map((o) => o.value)).toEqual([QWEN.id, FLM.id]);
        expect(screen.queryByText(notOffered.name)).not.toBeInTheDocument();
        expect(screen.getByRole('radio', { name: /Gemma 4 E2B/ })).toBeInTheDocument();
        expect(screen.queryByRole('radio', { name: /LFM2/ })).not.toBeInTheDocument();
    });

    it('tags every untested option and row, in the select and in the lists', () => {
        renderSettings([QWEN, untested, qwenNpu]);
        const options = [...screen.getByRole('combobox', { name: 'Default chat model' }).querySelectorAll('option')];
        expect(options.find((o) => o.value === FLM.id)?.textContent).toBe('Gemma 4 E2B (NPU) (NPU) · Untested');
        expect(options.find((o) => o.value === QWEN.id)?.textContent).toBe(QWEN.name);
        // The installed radio row and Qwen4's checklist row both carry the chip.
        expect(screen.getAllByText('Untested')).toHaveLength(2);
    });
});
