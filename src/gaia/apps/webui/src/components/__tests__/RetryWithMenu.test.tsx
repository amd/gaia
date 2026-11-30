// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RetryWithMenu } from '../RetryWithMenu';
import { useChatStore } from '../../stores/chatStore';
import { useModelStore } from '../../stores/modelStore';
import * as api from '../../services/api';
import type { ProviderInfo, ProviderModel } from '../../types';
import answerComparisonCss from '../AnswerComparison.css?raw';

vi.mock('../../services/api');
const mockedApi = vi.mocked(api);

const LOCAL: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' };
const FIREWORKS: ProviderInfo = { id: 'fireworks', name: 'Fireworks AI', remote: true, models_discovered: true, privacy_notice: 'x' };

function model(id: string, over: Partial<ProviderModel> = {}): ProviderModel {
    return { id, context_length: null, downloaded: true, labels: [], rank: null, note: null, evidence: null, ...over };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL, FIREWORKS], active: null as never, lemonade_error: null });
    mockedApi.listProviderModels.mockImplementation(async (id) => (id === 'local'
        ? {
            provider: 'local',
            models: [
                model('Gemma-4-E4B-it-GGUF', { display_name: 'Gemma 4 E4B', size_gb: 5.6 }),
                model('Qwen3-8B-GGUF', { display_name: 'Qwen3 8B', downloaded: false, size_gb: 5.2 }),
            ],
        }
        : { provider: id, models: [] }));
});

afterEach(() => {
    useChatStore.setState({ locale: 'en' });
});

async function openMenu() {
    fireEvent.click(screen.getByRole('button', { name: /Retry with another model/ }));
    return screen.findByRole('dialog');
}

describe('RetryWithMenu', () => {
    it('lists downloaded models on this PC with their size', async () => {
        useModelStore.setState({ active: { provider: 'local', model: 'x', label: null, remote: false, is_default: true } });
        render(<RetryWithMenu answeredBy="x" onPick={vi.fn()} />);
        const menu = await openMenu();
        const item = await within(menu).findByRole('button', { name: /Gemma 4 E4B/ });
        expect(item).toHaveTextContent('5.6 GB');
        expect(within(menu).queryByText(/Qwen3 8B/)).not.toBeInTheDocument();
        expect(within(menu).queryByText(/not on/)).not.toBeInTheDocument();
    });

    it('tells a cloud chat that the retry runs on this PC', async () => {
        const local = await mockedApi.listProviderModels('local');
        mockedApi.listProviderModels.mockImplementation(async (id) => (id === 'fireworks'
            ? { provider: 'fireworks', models: [] }
            : local));
        useModelStore.setState({
            active: { provider: 'fireworks', model: 'fireworks.glm', label: null, remote: true, is_default: false, provider_name: 'Fireworks AI' },
        });
        render(<RetryWithMenu answeredBy="fireworks.glm" onPick={vi.fn()} />);
        const menu = await openMenu();
        await within(menu).findByRole('button', { name: /Gemma 4 E4B/ });
        expect(within(menu).getByText(/These run on this PC, not on Fireworks AI/)).toBeInTheDocument();
    });

    it('lists the cloud service\'s other models first on a cloud chat', async () => {
        mockedApi.listProviderModels.mockImplementation(async (id) => (id === 'fireworks'
            ? { provider: 'fireworks', models: [model('fireworks.glm'), model('fireworks.glm-5p3-flash'), model('fireworks.gone', { available: false })] }
            : { provider: 'local', models: [model('Gemma-4-E4B-it-GGUF', { display_name: 'Gemma 4 E4B', size_gb: 5.6 })] }));
        useModelStore.setState({
            active: { provider: 'fireworks', model: 'fireworks.glm', label: null, remote: true, is_default: false, provider_name: 'Fireworks AI' },
        });
        const onPick = vi.fn();
        render(<RetryWithMenu answeredBy="fireworks.glm" onPick={onPick} />);
        const menu = await openMenu();
        const flash = await within(menu).findByRole('button', { name: /glm-5p3-flash/i });
        const items = within(menu).getAllByRole('button');
        expect(items.map((b) => b.getAttribute('title'))).toEqual(['fireworks.glm-5p3-flash', 'Gemma-4-E4B-it-GGUF']);
        expect(flash).toHaveTextContent('Cloud');
        expect(within(menu).getByText('On Fireworks AI, like this chat:')).toBeInTheDocument();
        fireEvent.click(flash);
        expect(onPick).toHaveBeenCalledWith('fireworks.glm-5p3-flash');
    });

    it('lists connected cloud models on a local chat unless Local-only blocks them', async () => {
        mockedApi.listProviderModels.mockImplementation(async (id) => (id === 'fireworks'
            ? {
                provider: 'fireworks',
                models: [
                    model('fireworks.deepseek-v4p1-flash', { rank: 1 }),
                    model('fireworks.glm-5p3-flash', { rank: 2 }),
                ],
            }
            : { provider: 'local', models: [model('Gemma-4-E4B-it-GGUF', { display_name: 'Gemma 4 E4B', size_gb: 5.6 })] }));
        useModelStore.setState({ active: { provider: 'local', model: 'x', label: null, remote: false, is_default: true } });
        const { unmount } = render(<RetryWithMenu answeredBy="x" onPick={vi.fn()} />);
        const menu = await openMenu();
        await within(menu).findByRole('button', { name: /deepseek-v4p1-flash/ });
        expect(within(menu).getAllByRole('button').map((b) => b.getAttribute('title'))).toEqual([
            'Gemma-4-E4B-it-GGUF',
            'fireworks.deepseek-v4p1-flash',
            'fireworks.glm-5p3-flash',
        ]);
        unmount();

        mockedApi.listProviderModels.mockClear();
        mockedApi.listProviders.mockResolvedValue({
            providers: [LOCAL, { ...FIREWORKS, blocked: true }],
            active: null as never,
            lemonade_error: null,
        });
        render(<RetryWithMenu answeredBy="x" onPick={vi.fn()} />);
        const blockedMenu = await openMenu();
        await within(blockedMenu).findByRole('button', { name: /Gemma 4 E4B/ });
        expect(mockedApi.listProviderModels).not.toHaveBeenCalledWith('fireworks');
        expect(within(blockedMenu).queryByText(/deepseek-v4p1-flash/)).not.toBeInTheDocument();
    });

    it('collapses unranked cloud models behind Show all and deduplicates/formats auto', async () => {
        mockedApi.listProviderModels.mockImplementation(async (id) => (id === 'fireworks'
            ? {
                provider: 'fireworks',
                models: [
                    model('fireworks.glm-5p3-flash', { rank: 2 }),
                    model('fireworks.deepseek-v4p1-flash', { rank: 1 }),
                    model('fireworks.auto'),
                    model('fireworks.firerouter/auto'),
                    model('fireworks.deepseek-v4p1-flash-1017-ultrafast'),
                ],
            }
            : { provider: 'local', models: [] }));
        useModelStore.setState({
            active: { provider: 'fireworks', model: 'fireworks.deepseek-v4p1-flash', label: null, remote: true, is_default: false, provider_name: 'Fireworks AI' },
        });
        render(<RetryWithMenu answeredBy="fireworks.deepseek-v4p1-flash" onPick={vi.fn()} />);
        const menu = await openMenu();
        await within(menu).findByRole('button', { name: /glm-5p3-flash/ });

        expect(within(menu).queryByText(/deepseek-v4p1-flash-1017-ultrafast/)).not.toBeInTheDocument();
        expect(within(menu).queryByText(/^auto$/i)).not.toBeInTheDocument();
        const showAll = within(menu).getByRole('button', { name: 'Show all models' });
        fireEvent.click(showAll);

        expect(within(menu).getByRole('button', { name: /deepseek-v4p1-flash-1017-ultrafast/ })).toBeInTheDocument();
        expect(within(menu).getAllByText(/^auto$/i).map((el) => el.textContent)).toEqual(['Auto']);
        expect(within(menu).queryByText('firerouter/auto')).not.toBeInTheDocument();
    });

    it('renders model names LTR with ellipsis truncation so Arabic RTL does not clip leading characters', async () => {
        useChatStore.setState({ locale: 'ar' });
        mockedApi.listProviderModels.mockImplementation(async (id) => (id === 'fireworks'
            ? { provider: 'fireworks', models: [model('fireworks.deepseek-v4p1-flash-1017-ultrafast', { rank: 1 })] }
            : { provider: 'local', models: [] }));
        useModelStore.setState({
            active: { provider: 'fireworks', model: 'fireworks.other', label: null, remote: true, is_default: false, provider_name: 'Fireworks AI' },
        });
        render(<RetryWithMenu answeredBy="fireworks.other" onPick={vi.fn()} />);
        const menu = await openMenu();
        const item = await within(menu).findByRole('button', { name: /deepseek-v4p1-flash-1017-ultrafast/ });
        expect(item.querySelector('.retry-menu-name')).toHaveAttribute('dir', 'ltr');
        expect(answerComparisonCss).toMatch(/\.retry-menu-name\s*\{[^}]*text-overflow:\s*ellipsis/);
    });
});

describe('RetryWithMenu placement', () => {
    it('anchors the menu to the button, not the whole message', async () => {
        useModelStore.setState({ active: { provider: 'local', model: 'x', label: null, remote: false, is_default: true } });
        render(<RetryWithMenu answeredBy="x" onPick={vi.fn()} />);
        const button = screen.getByRole('button', { name: 'Retry with another model' });
        const menu = await openMenu();
        expect(menu.parentElement).toBe(button.parentElement);
        expect(menu.parentElement).toHaveClass('retry-menu-anchor');
    });
});
