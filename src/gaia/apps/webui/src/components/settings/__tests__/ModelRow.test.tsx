// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { ModelRow } from '../ModelRow';
import { useChatStore } from '../../../stores/chatStore';
import type { ProviderModel } from '../../../types';

const FLASH: ProviderModel = {
    id: 'fireworks.deepseek-v4p1-flash', context_length: null, downloaded: true, labels: [],
    rank: 1, note: 'fastest', evidence: '14/14 tasks · quality 4.92/5 · $0.10 per 14-task run',
};

function renderRow(model: ProviderModel = FLASH) {
    const noop = () => {};
    return render(
        <ModelRow
            model={model} label="deepseek-v4p1-flash" current={false} remote busy={null}
            onUse={noop} onDownload={noop} onAskRemove={noop}
        />,
    );
}

/** The text a reader sees, without the bidi isolate marks around filled-in values. */
function seen(el: Element): string {
    return (el.textContent ?? '').replace(/[⁦-⁩]/g, '');
}

describe('ModelRow recommendation', () => {
    afterEach(() => useChatStore.setState({ locale: 'en' }));

    it('shows the rank note and measurement in English', () => {
        renderRow();
        expect(seen(document.querySelector('.model-badge.is-rank')!)).toBe('#1 fastest');
        expect(screen.getByText(/^Measured:/).textContent).toContain('14/14 tasks · quality 4.92/5 · $0.10 per 14-task run');
    });

    it('translates the rank note and measurement in Arabic', () => {
        useChatStore.setState({ locale: 'ar' });
        renderRow();
        expect(seen(document.querySelector('.model-badge.is-rank')!)).toContain('#1 الأسرع');
        const measured = seen(document.querySelectorAll('.model-row-meta')[0]);
        expect(measured).toContain('القياس: 14/14 مهمة · الجودة 4.92/5 · $0.10 لكل تشغيل من 14 مهمة');
    });

    it('shows a note and measurement it has no words for as sent', () => {
        useChatStore.setState({ locale: 'ar' });
        renderRow({ ...FLASH, note: 'new pick', evidence: 'run on 3 suites' });
        expect(seen(document.querySelector('.model-badge.is-rank')!)).toBe('#1 new pick');
        expect(seen(document.querySelectorAll('.model-row-meta')[0])).toContain('القياس: run on 3 suites');
    });
});

describe('ModelRow memory badge', () => {
    afterEach(() => useChatStore.setState({ locale: 'en' }));
    const LOCAL: ProviderModel = { id: 'Gemma-4-E4B-it-GGUF', context_length: null, downloaded: false, labels: [], rank: null, note: null, evidence: null, fits: true, available: true };

    it('says a model fits when it leaves other apps their room', () => {
        renderRow(LOCAL);
        expect(screen.getByText('Fits this PC')).toBeInTheDocument();
        expect(screen.queryByText('Tight on memory')).not.toBeInTheDocument();
    });

    it('says a tight model is tight, not that it fits, and why on hover', () => {
        renderRow({ ...LOCAL, tight: true });
        const badge = screen.getByText('Tight on memory');
        expect(badge).toHaveAttribute('title', 'Leaves your other apps little memory, so your PC may slow down while it runs.');
        expect(screen.queryByText('Fits this PC')).not.toBeInTheDocument();
    });

    it('translates the tight badge in Arabic', () => {
        useChatStore.setState({ locale: 'ar' });
        renderRow({ ...LOCAL, tight: true });
        expect(document.querySelector('.model-badge.is-tight')!.textContent).toContain('ذاكرة محدودة');
    });
});

describe('ModelRow support tag', () => {
    const LOCAL: ProviderModel = { id: 'gpt-oss-20b-GGUF', context_length: null, downloaded: false, labels: [], rank: null, note: null, evidence: null, support: 'untested' };
    const renderLocal = (model: ProviderModel, remote = false) =>
        render(<ModelRow model={model} label="gpt-oss 20B" current={false} remote={remote} busy={null} onUse={() => {}} onDownload={() => {}} onAskRemove={() => {}} />);

    it('marks a local model untested, as the chat box model menu does', () => {
        renderLocal(LOCAL);
        expect(screen.getByText('Untested')).toBeInTheDocument();
    });

    it('marks a verified local model verified', () => {
        renderLocal({ ...LOCAL, support: 'verified' });
        expect(screen.getByText('Verified')).toBeInTheDocument();
    });

    it('adds no tag to a cloud model', () => {
        renderLocal({ ...LOCAL, support: 'untested' }, true);
        expect(screen.queryByText('Untested')).not.toBeInTheDocument();
    });
});

describe('ModelRow backend tag', () => {
    const LOOM: ProviderModel = {
        id: 'Qwen3-8B-Loom', context_length: null, downloaded: true, labels: ['chat'],
        rank: null, note: null, evidence: null, recipe: 'loom', support: 'untested', backend_untested: true,
    };
    const local = (model: ProviderModel) => {
        const noop = () => {};
        return render(
            <ModelRow model={model} label={model.id} current={false} remote={false} busy={null} onUse={noop} onDownload={noop} onAskRemove={noop} />,
        );
    };

    it('shows Untested backend in place of the Untested tag for a model on an untested backend', () => {
        local(LOOM);
        expect(screen.getByText('Untested backend')).toHaveClass('is-untested-backend');
        expect(screen.queryByText('Untested')).not.toBeInTheDocument();
    });

    it('keeps Verified beside Untested backend: the model is tested, the backend is not', () => {
        local({ ...LOOM, support: 'verified' });
        expect(screen.getByText('Verified')).toHaveClass('is-verified');
        expect(screen.getByText('Untested backend')).toHaveClass('is-untested-backend');
    });

    it('shows no backend tag on a tested backend', () => {
        local({ ...LOOM, recipe: 'llamacpp', backend_untested: false });
        expect(screen.queryByText('Untested backend')).not.toBeInTheDocument();
    });
});

describe('ModelRow experimental tag', () => {
    const QWEN4_LOOM: ProviderModel = {
        id: 'Qwen4-35B-A3B-UD-Q4_K_XL-Loom', context_length: null, downloaded: true, labels: ['chat', 'vision'],
        rank: null, note: null, evidence: null, recipe: 'loom', support: 'verified', backend_untested: false, experimental: true,
    };
    const local = (model: ProviderModel) => {
        const noop = () => {};
        return render(
            <ModelRow model={model} label={model.id} current={false} remote={false} busy={null} onUse={noop} onDownload={noop} onAskRemove={noop} />,
        );
    };

    it('shows Experimental in place of Verified, and says it may crash and what to switch to', () => {
        local(QWEN4_LOOM);
        expect(screen.getByText('Experimental')).toHaveClass('is-experimental');
        expect(screen.queryByText('Verified')).not.toBeInTheDocument();
        expect(screen.queryByText('Untested backend')).not.toBeInTheDocument();
        expect(screen.getByRole('note')).toHaveTextContent('Experimental: may crash. If chat stops, switch to Qwen4 35B A3B.');
    });

    it('shows neither on a model that is not experimental', () => {
        local({ ...QWEN4_LOOM, id: 'Qwen4-35B-A3B-GGUF', recipe: 'llamacpp', experimental: false });
        expect(screen.getByText('Verified')).toHaveClass('is-verified');
        expect(screen.queryByText('Experimental')).not.toBeInTheDocument();
        expect(screen.queryByRole('note')).not.toBeInTheDocument();
    });
});
