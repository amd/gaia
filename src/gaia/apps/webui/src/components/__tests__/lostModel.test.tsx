// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A picked model that is gone: no surface calls it local, in use or not downloaded, and each says what to do. */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelStatusPill } from '../ModelStatusPill';
import { RunModeChip } from '../RunModeChip';
import { ModelInUse } from '../settings/ModelInUse';
import { RunModeSettings } from '../settings/RunModeSettings';
import { useModelStore, resetModelRetryForTests } from '../../stores/modelStore';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { LOCALES, stripIsolates, translateBare } from '../../i18n/registry';
import { lostModelText } from '../../utils/lostModel';
import { useT } from '../../i18n/useT';
import { runModesView } from '../../test/runModes';
import type { ActiveModel, LostModel, ProviderInfo } from '../../types';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

const GEMMA = 'Gemma-4-E4B-it-GGUF';
const ID = 'venice.deepseek-v4-1-flash';
const NAME = 'deepseek-v4-1-flash';
const GONE = `Venice isn't connected any more, so ${NAME} can't run. Reconnect Venice, or pick another model.`;

const lost = (over: Partial<LostModel> = {}): LostModel => ({
    reason_code: 'provider_gone', message: GONE, name: NAME, provider_name: 'Venice', ...over,
});
const PROVIDER_GONE: ActiveModel = {
    provider: 'local', model: ID, display_name: NAME, label: `${NAME} · Venice`, remote: true, provider_name: 'Venice',
    is_default: false, downloaded: null, place: 'cloud', inference_remote: true, lost: lost(),
};
const WITHDRAWN: ActiveModel = {
    ...PROVIDER_GONE, lost: lost({ reason_code: 'not_offered', message: `Venice no longer offers ${NAME}. Pick another model.` }),
};
const NOT_FOUND: ActiveModel = {
    ...PROVIDER_GONE, display_name: ID, label: ID, remote: false, provider_name: null, place: null, inference_remote: null,
    lost: lost({ reason_code: 'not_found', message: `GAIA can't find ${ID}.`, name: ID, provider_name: null }),
};
const LOCAL_DELETED: ActiveModel = {
    provider: 'local', model: 'Qwen3.5-2B-GGUF', display_name: 'Qwen3.5 2B', label: 'Qwen3.5 2B · local', remote: false,
    is_default: false, downloaded: false, place: 'local', inference_remote: false, lost: null,
};

const LOCAL: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' };

function show(active: ActiveModel) {
    useModelStore.setState({ active, error: null, restoreNotice: null, queued: null, queueError: null, names: {} });
    mockedApi.getActiveModel.mockResolvedValue(active);
    mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL], active, lemonade_error: null });
    mockedApi.getRunModes.mockResolvedValue({
        ...runModesView('cloud', { local: GEMMA, cloud: ID }),
        ...(active.place === null ? { active: null } : {}),
    });
}

beforeEach(() => {
    vi.clearAllMocks();
    resetModelRetryForTests();
    useChatStore.setState({ settingsSection: null, settingsJump: null, sessions: [], currentSessionId: null, isStreaming: false, locale: 'en' });
    mockedApi.listProviderModels.mockResolvedValue({
        provider: 'local', models: [{ id: GEMMA, context_length: null, downloaded: true, labels: [], rank: null, note: null, evidence: null }],
    });
    mockedApi.getContextCap.mockReturnValue(new Promise(() => {}));
    mockedApi.listSessions.mockResolvedValue({ sessions: [], total: 0 });
});

const CASES = [['provider removed', PROVIDER_GONE], ['model withdrawn', WITHDRAWN], ['not found', NOT_FOUND]] as const;

describe('a model that is gone', () => {
    it.each(CASES)('is not shown as in use or not downloaded in Settings (%s)', (_, active) => {
        show(active);
        render(<ModelInUse row={null} providerName={active.provider_name ?? null} />);
        expect(screen.queryByText('Model in use')).toBeNull();
        expect(screen.queryByText('Not downloaded')).toBeNull();
        expect(screen.getByText('Last model picked')).toBeInTheDocument();
        expect(screen.getByRole('alert')).toHaveTextContent(active.lost!.name);
        expect(screen.getByRole('button', { name: 'Pick a model' })).toBeInTheDocument();
    });

    it.each(CASES)('is never called Local on the composer chip or in the sidebar (%s)', (_, active) => {
        show(active);
        render(<><RunModeChip /><ModelStatusPill /></>);
        for (const button of screen.getAllByRole('button', { name: new RegExp(NAME) })) expect(button).not.toHaveTextContent('Local');
        expect(screen.queryByLabelText('Not downloaded')).toBeNull();
    });

    it('names the provider in the sidebar and the chip title', () => {
        show(PROVIDER_GONE);
        render(<><RunModeChip /><ModelStatusPill /></>);
        const titles = screen.getAllByRole('button').map((b) => stripIsolates(b.getAttribute('title') ?? ''));
        expect(titles.filter((title) => title.includes(GONE))).toHaveLength(2);
        expect(screen.getByText('Not connected')).toBeInTheDocument();
    });

    it('is marked in the menu on the mode it belongs to, and on none when GAIA cannot tell', async () => {
        show(PROVIDER_GONE);
        const { unmount } = render(<RunModeChip />);
        fireEvent.click(screen.getAllByRole('button')[0]);
        const cloud = await screen.findByRole('option', { name: /^Cloud/ });
        await waitFor(() => expect(stripIsolates(cloud.textContent!)).toContain('Not connected'));
        expect(screen.getByRole('option', { name: /^Local/ })).toHaveTextContent(GEMMA);
        unmount();

        show(NOT_FOUND);
        render(<RunModeChip />);
        fireEvent.click(screen.getAllByRole('button')[0]);
        await screen.findByRole('option', { name: /^Local/ });
        for (const option of screen.getAllByRole('option')) expect(option).toHaveAttribute('aria-selected', 'false');
    });

    it('takes the In use badge off its mode', async () => {
        show(PROVIDER_GONE);
        render(<RunModeSettings />);
        const local = await screen.findByRole('region', { name: /^Local/ });
        expect(within(local).queryByText(/isn't downloaded yet/)).toBeNull();
        expect(screen.queryByText('In use')).toBeNull();
    });

    it('offers to reconnect only where that can help', () => {
        show(PROVIDER_GONE);
        const { unmount } = render(<ModelInUse row={null} providerName="Venice" />);
        fireEvent.click(screen.getByRole('button', { name: /^Reconnect/ }));
        expect(useChatStore.getState().settingsJump?.target).toContain('add-provider');
        unmount();
        for (const active of [WITHDRAWN, { ...PROVIDER_GONE, lost: lost({ reason_code: 'provider_gone_local_only' }) }]) {
            show(active);
            const view = render(<ModelInUse row={null} providerName="Venice" />);
            expect(screen.queryByRole('button', { name: /connect/i })).toBeNull();
            view.unmount();
        }
    });
});

describe('the notice about it', () => {
    it('shows whether or not there was a model to restore, once per dismissal', async () => {
        show({ ...PROVIDER_GONE, restore: { status: 'none', message: null } });
        await useModelStore.getState().refresh();
        expect(useModelStore.getState().restoreNotice?.lost?.reason_code).toBe('provider_gone');
        useModelStore.getState().dismissRestoreNotice();
        await useModelStore.getState().refresh();
        expect(useModelStore.getState().restoreNotice).toBeNull();
    });

    it('goes when the provider is back', async () => {
        show(PROVIDER_GONE);
        await useModelStore.getState().refresh();
        show({ ...PROVIDER_GONE, lost: null, restore: { status: 'restored', message: null } });
        useModelStore.setState({ restoreNotice: { ok: false, message: GONE, lost: lost() } });
        await useModelStore.getState().refresh();
        expect(useModelStore.getState().restoreNotice).toBeNull();
    });

    it("reads in English exactly as the backend's own line", () => {
        let t!: ReturnType<typeof useT>;
        const Probe = () => { t = useT(); return null; };
        render(<Probe />);
        expect(stripIsolates(lostModelText(t, lost()))).toBe(GONE);
        expect(stripIsolates(lostModelText(t, WITHDRAWN.lost!))).toBe(WITHDRAWN.lost!.message);
    });

    it.each(LOCALES.map((l) => l.meta.code))('has its own words in %s', (locale) => {
        for (const code of ['provider_gone', 'provider_gone_local_only', 'not_offered', 'not_found'] as const) {
            const text = translateBare(locale, `model.lost.${code}`, { name: 'x', provider: 'y' });
            if (locale !== 'en') expect(text).not.toBe(translateBare('en', `model.lost.${code}`, { name: 'x', provider: 'y' }));
        }
    });
});

it('still calls a deleted local model local and not downloaded', () => {
    show(LOCAL_DELETED);
    render(<><ModelInUse row={null} providerName={null} /><ModelStatusPill /></>);
    expect(screen.getByText('Model in use')).toBeInTheDocument();
    expect(screen.getByText('Not downloaded')).toBeInTheDocument();
    expect(screen.getByText('Local')).toBeInTheDocument();
});
