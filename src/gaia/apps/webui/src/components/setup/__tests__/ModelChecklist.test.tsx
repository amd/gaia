// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ModelChecklist } from '../ModelChecklist';
import { initialSelection } from '../selection';
import { GEMMA, entry, plan } from './fixtures';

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

describe('where a downloaded model lives', () => {
    it('says "On your model server", not "On this PC", when the server is another PC', () => {
        const p = plan([{ ...GEMMA, downloaded: true, size_gb: 0 }]);
        const remote = { ...p, lemonade: { ...p.lemonade, remote: true } };
        render(
            <>
                <h2 id="h">Models</h2>
                <ModelChecklist plan={remote} selection={initialSelection(remote)} onToggle={vi.fn()} onDefaultChat={vi.fn()} labelledBy="h" place="settings" />
            </>,
        );
        expect(screen.getAllByText('On your model server').length).toBeGreaterThan(0);
        expect(screen.queryByText('On this PC')).not.toBeInTheDocument();
    });
});

describe('a model whose files are on this PC but not yet registered', () => {
    it('says it is here and will be checked, not that it downloads', () => {
        renderSettings([{ ...GEMMA, downloaded: false, size_gb: 0, partial: false }]);
        expect(screen.getByText('On this PC, checked during setup')).toBeInTheDocument();
        expect(screen.queryByText(/Download 0/)).not.toBeInTheDocument();
    });
});
