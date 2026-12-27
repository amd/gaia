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
    it('explains when chat search can use the local model', () => {
        render(<ReadySummary plan={ready} chatModel={QWEN.id} gpu={null} />);
        expect(documentsRow()).toHaveTextContent(
            'embeddinggemma-300m · Chats search by words and, when this model is available locally, by meaning.',
        );
        expect(screen.getByText('embeddinggemma-300m').tagName).toBe('BDI');
    });
});
