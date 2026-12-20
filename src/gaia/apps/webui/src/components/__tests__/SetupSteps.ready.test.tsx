// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ReadySummary } from '../SetupSteps';
import { EMBED, GEMMA, QWEN, plan } from '../setup/__tests__/fixtures';

const done = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
const ready = plan([done(QWEN), done(GEMMA), done(EMBED)]);

function documentsRow(): HTMLElement {
    return screen.getByText('Documents and memory').closest('div') as HTMLElement;
}

describe('ReadySummary documents row', () => {
    it('names the search model the Full-featured agent uses', () => {
        render(<ReadySummary plan={ready} chatModel={QWEN.id} gpu={null} agent="gaiapy" />);
        expect(documentsRow()).toHaveTextContent(/^Documents and memoryembeddinggemma-300m$/);
    });

    // #10946: Ready promised the search model while Settings said Fast and light searches by words.
    it('says Fast and light chats search by words, as Settings does, and what the model serves', () => {
        render(<ReadySummary plan={ready} chatModel={QWEN.id} gpu={null} agent="gaiacpp" />);
        expect(documentsRow()).toHaveTextContent(
            'embeddinggemma-300m · Fast and light chats search by words; this model serves Full-featured and the document library.',
        );
        expect(screen.getByText('embeddinggemma-300m').tagName).toBe('BDI');
    });
});
