// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ModelChecklist } from '../ModelChecklist';
import { initialSelection } from '../selection';
import { EMBED, FLM, GEMMA, QWEN, entry, plan } from './fixtures';

const QWEN_VL = entry({
    id: 'Qwen3-VL-4B-Instruct-GGUF', name: 'Qwen3 VL 4B', roles: ['vision'], size_gb: 3.3, full_size_gb: 3.3,
    chat_choice: false,
});

function renderSettings(catalog: Parameters<typeof plan>[0], over: Parameters<typeof plan>[1] = {}) {
    const p = plan(catalog, over);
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

it('reserves room for other apps while keeping the NPU pool separate', () => {
    renderSettings([
        { ...QWEN, id: 'Qwen3.5-2B-GGUF', need_gb: 5.9, capacity_gb: 9.7 },
        { ...FLM, gaia_model: true, planned: true, selected: false, downloaded: false, fits: true, need_gb: 3.5, capacity_gb: 16 },
    ], { capacity_gb: 6.4 });
    expect(screen.getByText(/this PC has 6.0 GB for models/)).toBeInTheDocument();
    expect(screen.getByText(/this PC has 14.9 GB for models/)).toBeInTheDocument();
    expect(screen.queryByText(/this PC has 9.0 GB for models/)).not.toBeInTheDocument();
});

it('warns when the selected model leaves too little memory for other apps', () => {
    renderSettings([{ ...QWEN, tight: true }]);
    expect(screen.getByText(/Leaves your other apps little memory/)).toBeInTheDocument();
    expect(screen.queryByText('Recommended for this PC')).not.toBeInTheDocument();
    expect(screen.queryByText(/this PC has .* for models/)).not.toBeInTheDocument();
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

describe('Default chat model dropdown (#10947)', () => {
    const NPU = { ...FLM, id: 'gemma4-it-e4b-FLM', name: 'Gemma 4 E4B' };
    const ROCM = entry({ id: 'Qwen3-8B-ROCm', name: 'Qwen3 8B', downloaded: true, size_gb: 0, gaia_model: false, backend_untested: true });
    const options = () => within(screen.getByRole('combobox', { name: 'Default chat model' }))
        .getAllByRole('option')
        .map((o) => o.textContent);

    it('offers the chat models the plan lists, untagged when GAIA has proven them', () => {
        renderSettings([{ ...QWEN, downloaded: true, size_gb: 0 }, NPU, EMBED]);
        expect(options()).toEqual(['Qwen3.6-35B-A3B', 'Gemma 4 E4B (NPU)']);
        expect(screen.queryByText(/Untested backend/)).not.toBeInTheDocument();
    });

    it('tags a model on a backend GAIA has not tested', () => {
        renderSettings([{ ...QWEN, downloaded: true, size_gb: 0 }, ROCM]);
        expect(options()).toEqual(['Qwen3.6-35B-A3B', 'Qwen3 8B (Untested backend)']);
        expect(screen.getByText('Untested backend', { selector: '.mc-chip' })).toBeInTheDocument();
    });
});
