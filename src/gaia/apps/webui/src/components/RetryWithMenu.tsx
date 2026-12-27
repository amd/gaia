// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, Shuffle } from 'lucide-react';
import { Popover } from './Popover';
import * as api from '../services/api';
import { displayModelName, distinctModelLabels, useModelStore } from '../stores/modelStore';
import { providerName, shownInModelMenus } from '../utils/providerText';
import { useT } from '../i18n/useT';
import type { ProviderId, ProviderInfo, ProviderModel } from '../types';

interface RetryModel { id: string; name: string; sizeGb: number | null; rank: number | null }

interface RetryCloudGroup {
    provider: ProviderInfo;
    models: RetryModel[];
}

interface RetryChoices {
    /** Ready models from connected, unblocked cloud providers (the chat's own provider first). */
    cloud: RetryCloudGroup[];
    /** Downloaded models on this PC, from every local provider. */
    local: RetryModel[];
}

function toLocalRetryModel(m: { id: string; display_name?: string; size_gb?: number | null; rank?: number | null }): RetryModel {
    return { id: m.id, name: m.display_name ?? displayModelName(m.id), sizeGb: m.size_gb ?? null, rank: m.rank ?? null };
}

function formatCloudModels(providerId: string, rawModels: ProviderModel[]): RetryModel[] {
    const available = rawModels.filter((m) => m.available !== false);
    const bareAutoId = `${providerId}.auto`;
    const hasBareAuto = available.some((m) => m.id === bareAutoId);
    const deduped = hasBareAuto
        ? available.filter((m) => m.id !== `${providerId}.firerouter/auto`)
        : available;
    const labels = distinctModelLabels(deduped);
    return deduped
        .map((m) => {
            const label = labels[m.id] ?? displayModelName(m.id);
            const name = m.id === bareAutoId && label === 'auto' ? 'Auto' : label;
            return { id: m.id, name, sizeGb: null, rank: m.rank ?? null };
        })
        .sort((a, b) => {
            if (a.rank !== null && b.rank !== null) return a.rank - b.rank;
            if (a.rank !== null) return -1;
            if (b.rank !== null) return 1;
            return 0;
        });
}

async function retryChoices(cloudProvider: ProviderId | null): Promise<RetryChoices> {
    const { providers, lemonade_error } = await api.listProviders();
    if (lemonade_error) throw new Error(lemonade_error);
    const localProviders = providers.filter((p) => !p.remote);
    const remoteProviders = providers
        .filter((p) => p.remote && !p.blocked && (p.id === cloudProvider || (p.models_discovered && shownInModelMenus(p))))
        .sort((a, b) => (a.id === cloudProvider ? -1 : b.id === cloudProvider ? 1 : 0));
    const [cloudLists, localLists] = await Promise.all([
        Promise.all(remoteProviders.map(async (provider) => ({ provider, list: await api.listProviderModels(provider.id) }))),
        Promise.all(localProviders.map((p) => api.listProviderModels(p.id))),
    ]);
    return {
        cloud: cloudLists
            .filter(({ list }) => !list.blocked)
            .map(({ provider, list }) => ({ provider, models: formatCloudModels(provider.id, list.models) }))
            .filter(({ models }) => models.length > 0),
        local: localLists.flatMap((l) => l.models.filter((m) => m.downloaded).map(toLocalRetryModel)),
    };
}

/** "Retry with…": pick another model to answer the same question. */
export function RetryWithMenu({ answeredBy, onPick }: { answeredBy?: string | null; onPick: (model: string) => void }) {
    const anchor = useRef<HTMLButtonElement>(null);
    const t = useT();
    const active = useModelStore((s) => s.active);
    const cloudName = active?.remote ? active.provider_name ?? null : null;
    const cloudProvider = active?.remote ? active.provider : null;
    const [open, setOpen] = useState(false);
    const [choices, setChoices] = useState<RetryChoices | null>(null);
    const [showAllCloud, setShowAllCloud] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const load = useCallback(async () => {
        setChoices(null);
        setError(null);
        try {
            setChoices(await retryChoices(cloudProvider));
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        }
    }, [cloudProvider]);

    useEffect(() => {
        if (open) {
            setShowAllCloud(false);
            void load();
        }
    }, [open, load]);

    const cloudGroups = (choices?.cloud ?? [])
        .map(({ provider, models }) => ({
            provider,
            models: models.filter((m) => m.id !== answeredBy),
        }))
        .filter(({ models }) => models.length > 0);
    const local = choices?.local.filter((m) => m.id !== answeredBy) ?? [];
    const item = (m: RetryModel, hint: string) => (
        <button
            key={m.id}
            type="button"
            className="retry-menu-item"
            title={m.id}
            onClick={() => { setOpen(false); onPick(m.id); }}
        >
            <span className="retry-menu-name" dir="ltr">{m.name}</span>
            <span className="retry-menu-meta">
                {m.sizeGb ? <bdi dir="ltr">{m.sizeGb} GB</bdi> : hint}
            </span>
        </button>
    );
    const renderCloudSection = () => cloudGroups.map(({ provider, models }) => {
        const collapsed = !showAllCloud && models.some((m) => m.rank !== null);
        const visible = collapsed ? models.filter((m) => m.rank !== null) : models;
        const hasHidden = collapsed && models.some((m) => m.rank === null);
        const heading = provider.id === cloudProvider && cloudName
            ? t('retry.onProvider', { provider: cloudName })
            : providerName(t, provider);
        return (
            <Fragment key={provider.id}>
                <div className="retry-menu-note">{heading}</div>
                {visible.map((m) => item(m, t('retry.cloudHint')))}
                {hasHidden && (
                    <button
                        type="button"
                        className="retry-menu-item retry-menu-show-all"
                        onClick={() => setShowAllCloud(true)}
                    >
                        {t('settings.model.showAll')}
                    </button>
                )}
            </Fragment>
        );
    });
    const renderLocalSection = () => (
        <>
            {local.length > 0 && cloudName && (
                <div className="retry-menu-note">{t('retry.onThisPc', { provider: cloudName })}</div>
            )}
            {local.map((m) => item(m, t('retry.localHint')))}
        </>
    );
    return (
        <span className="retry-menu-anchor">
            <button
                ref={anchor}
                type="button"
                className="msg-action-btn"
                onClick={() => setOpen((v) => !v)}
                title={t('retry.button')}
                aria-label={t('retry.button')}
                aria-expanded={open}
            >
                <Shuffle size={12} />
            </button>
            <Popover open={open} onClose={() => setOpen(false)} anchor={anchor} label="Retry with" placement="below" align="start">
                <div className="retry-menu">
                    <div className="retry-menu-head">{t('retry.head')}</div>
                    {error && <div className="retry-menu-error" role="alert">{error}</div>}
                    {!error && choices === null && (
                        <div className="retry-menu-empty"><Loader2 size={12} className="spin" aria-hidden="true" /> {t('retry.loading')}</div>
                    )}
                    {cloudName ? (
                        <>
                            {renderCloudSection()}
                            {renderLocalSection()}
                        </>
                    ) : (
                        <>
                            {renderLocalSection()}
                            {renderCloudSection()}
                        </>
                    )}
                    {choices !== null && cloudGroups.length === 0 && local.length === 0 && (
                        <div className="retry-menu-empty">{t('retry.none')}</div>
                    )}
                </div>
            </Popover>
        </span>
    );
}
