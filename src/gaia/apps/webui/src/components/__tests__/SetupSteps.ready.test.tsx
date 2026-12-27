// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ModelsStep, ReadySummary } from '../SetupSteps';
import { initialSelection } from '../setup/selection';
import { EMBED, GEMMA, QWEN, plan } from '../setup/__tests__/fixtures';

const done = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
const ready = plan([done(QWEN), done(GEMMA), done(EMBED)]);

function documentsRow(): HTMLElement {
    return screen.getByText('Documents and memory').closest('div') as HTMLElement;
}

it('announces the same usable memory budget as the model checklist', () => {
    const p = plan([{ ...QWEN, fits: false, need_gb: 6.8, capacity_gb: 9.7 }, EMBED], { capacity_gb: 6.4 });
    render(<ModelsStep
        plan={p} selection={initialSelection(p)} cloud={false} keepTrying busy={false} error={null} planError={null}
        onRetryPlan={vi.fn()} onUseRecommended={vi.fn()} onSelection={vi.fn()} onKeepTrying={vi.fn()}
        onBack={vi.fn()} onContinue={vi.fn()}
    />);
    expect(screen.getByText(/Needs about/, { selector: '.visually-hidden' }))
        .toHaveTextContent('Needs about 6.3 GB; this PC has 6.0 GB.');
});

describe('ReadySummary documents row', () => {
    it('explains when chat search can use the local model', () => {
        render(<ReadySummary plan={ready} chatModel={QWEN.id} gpu={null} />);
        expect(documentsRow()).toHaveTextContent(
            'embeddinggemma-300m · Chats search by words and, when this model is available locally, by meaning.',
        );
        expect(screen.getByText('embeddinggemma-300m').tagName).toBe('BDI');
    });
});
