// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { forgetModelChecks } from '../../stores/modelNeededStore';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { scopedStatus, useSetupDownloads } from '../../stores/setupDownloadsStore';
import { useModelStore } from '../../stores/modelStore';
import type { GpuMemoryStatus, SetupCatalogEntry, SetupModelProgress, SetupPlan } from '../../types';
import { DownloadConfirmation } from '../setup/DownloadConfirmation';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { DownloadProgress, downloadsActive } from '../setup/DownloadProgress';
import { diskShortText, diskShortTitle, driveName } from '../setup/diskSpace';
import { formatSize } from '../setup/format';
import { GpuMemoryPanel } from '../setup/GpuMemoryPanel';
import { ModelChecklist, SelectionSummary, tooBigText } from '../setup/ModelChecklist';
import { ModelsFolderForm } from '../setup/ModelsFolderForm';
import {
    cantRunHere, catalogOf, chooseChat, fitWarnings, initialSelection, isVision, onlyTight, pendingDownloads,
    searchChange, shortfall, skipChanges, toggle, type Selection,
} from '../setup/selection';
import { ErrorNotice, isServerDown } from './ErrorNotice';
import { SettingsDisclosure } from './SettingsDisclosure';
import '../setup/setup.css';

function errorText(err: unknown): string {
    return err instanceof Error ? err.message : String(err);
}

function sameSet(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
    return a.size === b.size && [...a].every((x) => b.has(x));
}

type Sheet =
    | { kind: 'remove'; entry: SetupCatalogEntry }
    | { kind: 'no_fit'; models: SetupCatalogEntry[]; acknowledgeLowDisk: boolean; defaultChanged: boolean }
    | { kind: 'low_disk'; title: string; message: string; acknowledgeNoFit: boolean }
    | { kind: 'server'; detail: { message: string }; acknowledgeLowDisk: boolean };

/**
 * Settings > Models > Model provider, for models on this PC: the setup checklist with live state
 * (Apply downloads what is ticked and missing; nothing is deleted except by an
 * explicit Remove), the GPU memory split on an integrated GPU, and the
 * downloads in progress, shown in `downloadsSlot` when the page gives one
 * (`null` while that slot is still mounting).
 */
export function LocalModelsSections({ downloadsSlot }: { downloadsSlot?: HTMLElement | null }) {
    const t = useT();
    const [plan, setPlan] = useState<SetupPlan | null>(null);
    const [planError, setPlanError] = useState<string | null>(null);
    const [selection, setSelection] = useState<Selection | null>(null);
    const [sheet, setSheet] = useState<Sheet | null>(null);
    const [busy, setBusy] = useState(false);
    const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
    const [gpu, setGpu] = useState<GpuMemoryStatus | null>(null);
    const [gpuError, setGpuError] = useState<string | null>(null);
    const rawStatus = useSetupDownloads((s) => s.status);
    const started = useSetupDownloads((s) => s.started);
    const status = useMemo(() => scopedStatus(rawStatus, started), [rawStatus, started]);
    const storeError = useSetupDownloads((s) => s.error);
    const refreshDownloads = useSetupDownloads((s) => s.refresh);
    const enqueue = useSetupDownloads((s) => s.enqueue);
    const asking = useSetupDownloads((s) => s.asking);
    const confirmDownload = useSetupDownloads((s) => s.confirm);
    const dismissAsking = useSetupDownloads((s) => s.dismiss);
    const cancelDownload = useSetupDownloads((s) => s.cancel);

    const loadPlan = useCallback(async (reseed = false) => {
        setPlanError(null);
        try {
            const p = await api.getSetupPlan();
            setPlan(p);
            setSelection((s) => (reseed || !s ? initialSelection(p) : s));
        } catch (err) {
            setPlanError(errorText(err));
        }
    }, []);

    useEffect(() => {
        void loadPlan(true);
        void refreshDownloads();
        void (async () => {
            try {
                setGpu((await api.getGpuMemory()) ?? null);
            } catch (err) {
                setGpuError(errorText(err));
            }
        })();
    }, [loadPlan, refreshDownloads]);

    // A model that finishes downloading is on this PC now: read the plan again.
    const readyIds = (status?.models ?? []).filter((m) => m.state === 'ready').map((m) => m.id).join(',');
    const firstReady = useRef(readyIds);
    useEffect(() => {
        if (readyIds === firstReady.current) return;
        firstReady.current = readyIds;
        void loadPlan(true);
    }, [readyIds, loadPlan]);

    const progress = useMemo(() => {
        const out: Record<string, SetupModelProgress> = {};
        for (const m of status?.models ?? []) out[m.id] = m;
        return out;
    }, [status]);

    const names = useMemo(() => {
        const out: Record<string, string> = {};
        for (const e of plan?.catalog ?? []) out[e.id] = e.name;
        return out;
    }, [plan]);

    const baseline = useMemo(() => (plan ? initialSelection(plan) : null), [plan]);
    const catalog = catalogOf(plan);
    const toDownload = plan && selection ? pendingDownloads(catalog, selection).filter((e) => progress[e.id]?.state !== 'downloading') : [];
    const downloadGb = toDownload.reduce((sum, e) => sum + (e.size_gb ?? 0), 0);
    const staged = !!plan && !!selection && !!baseline
        && (!sameSet(selection.ticked, baseline.ticked) || selection.defaultChat !== baseline.defaultChat || toDownload.length > 0);

    const apply = useCallback(async (acknowledgeNoFit: boolean, acknowledgeLowDisk: boolean, defaultChanged = false) => {
        if (!plan || !selection) return;
        setNotice(null);
        const fitConfirmed = (current: SetupPlan) => {
            const big = fitWarnings(current, selection);
            const cantRun = big.find(cantRunHere);
            if (cantRun) {
                const key = cantRun.id === selection.defaultChat ? 'setup.models.cantRun.chat' : 'setup.models.cantRun.other';
                setNotice({ ok: false, text: t(key, { name: cantRun.name, why: tooBigText(cantRun, t) }) });
                return false;
            }
            if (!acknowledgeNoFit && big.length > 0 && big.every((e) => e.need_gb != null)) {
                setSheet({ kind: 'no_fit', models: big, acknowledgeLowDisk, defaultChanged });
                return false;
            }
            return true;
        };
        setBusy(true);
        try {
            // Leave the chat provider unchanged when previewing document search in Settings.
            const search = searchChange(plan, selection);
            const preview = search ? await api.getSetupPlan(undefined, search.skipped) : plan;
            if (!fitConfirmed(preview)) return;
            const short = shortfall(preview, selection);
            if (short && !acknowledgeLowDisk) {
                setSheet({
                    kind: 'low_disk', acknowledgeNoFit,
                    title: diskShortTitle(short.needGb, short.freeGb, t),
                    message: diskShortText(short, t, { drive: driveName(preview.disk?.path ?? null), drop: short.drop, otherwise: 'untick' }),
                });
                return;
            }
            // Keep each saved choice if a later change needs confirmation or fails.
            let latest = plan;
            if (search) {
                latest = await api.skipSetupModel(search.id, search.skipped);
                setPlan(latest);
            }
            if (selection.defaultChat && selection.defaultChat !== latest.chat_model.id) {
                try {
                    latest = await api.chooseSetupChatModel(selection.defaultChat, acknowledgeNoFit);
                    defaultChanged = true;
                    setPlan(latest);
                } catch (err) {
                    const detail = api.setupConfirmFrom(err);
                    if (detail) {
                        setSheet({ kind: 'server', detail, acknowledgeLowDisk });
                        return;
                    }
                    throw err;
                }
            }
            for (const change of skipChanges(latest, selection)) {
                latest = await api.skipSetupModel(change.id, change.skipped);
                setPlan(latest);
            }
            if (latest !== plan && !fitConfirmed(latest)) return;
            const ids = pendingDownloads(catalogOf(latest), selection).map((e) => e.id).filter((id) => progress[id]?.state !== 'downloading');
            setSelection({ ...selection, defaultChat: latest.chat_model.id });
            // The last model picked outranks the default, so a new default that is
            // on this PC is picked too; otherwise "In use" would never change.
            let notSwitched: string | null = null;
            if (defaultChanged && latest.chat_model.downloaded) {
                try {
                    await useModelStore.getState().select(latest.chat_model.id);
                } catch (err) {
                    // The default is saved; say the switch didn't happen and carry on.
                    notSwitched = errorText(err);
                    void useModelStore.getState().refresh();
                }
            } else {
                void useModelStore.getState().refresh();
            }
            if (ids.length) await enqueue(ids, { acknowledgeLowDisk });
            setNotice(notSwitched === null
                ? { ok: true, text: t('settings.models.applied') }
                : { ok: false, text: t('settings.models.appliedNotSwitched', { reason: notSwitched }) });
        } catch (err) {
            setNotice({ ok: false, text: errorText(err) });
        } finally {
            setBusy(false);
        }
    }, [plan, selection, progress, enqueue, t]);

    const remove = useCallback(async (entry: SetupCatalogEntry) => {
        setSheet(null);
        setBusy(true);
        setNotice(null);
        try {
            const r = await api.removeSetupModel(entry.id);
            forgetModelChecks();
            setPlan(r);
            setSelection(initialSelection(r));
            setNotice({ ok: true, text: t('settings.models.removed', { name: entry.name, size: formatSize(r.freed_gb) }) });
        } catch (err) {
            setNotice({ ok: false, text: errorText(err) });
        } finally {
            setBusy(false);
        }
    }, [t]);

    const folderChanged = () => {
        forgetModelChecks();
        setNotice(null);
        void useModelStore.getState().refresh();
        void loadPlan(true);
    };

    const retry = useCallback((id: string, kind: SetupModelProgress['error_kind']) => {
        void (async () => {
            try {
                if (kind === 'verify') await api.removeSetupModel(id);
                await enqueue([id]);
            } catch (err) {
                setNotice({ ok: false, text: errorText(err) });
            }
        })();
    }, [enqueue]);

    const showDownloads = !!status && (status.models?.length ?? 0) > 0 && (downloadsActive(status)
        || status.models!.some((m) => m.state !== 'skipped'));

    const downloads = showDownloads && status && (
        <section className="settings-field models-pane-section" aria-labelledby="settings-downloads-title">
            <span className="settings-label" id="settings-downloads-title">{t('settings.models.downloads')}</span>
            <DownloadProgress
                status={status}
                names={names}
                freeGb={plan?.disk?.free_gb ?? null}
                onCancel={() => void cancelDownload()}
                onRetry={retry}
                onResume={(id) => void enqueue([id])}
                onResumeAll={() => void enqueue((status.models ?? []).filter((m) => m.state === 'cancelled').map((m) => m.id))}
            />
            {storeError && <p className="settings-error" role="alert">{storeError}</p>}
        </section>
    );

    return (
        <>
            <SettingsDisclosure title={t('settings.models.manage')} hint={t('settings.models.manageHint')} forceOpen={!!planError || notice?.ok === false} targetId="manage-models">
                <section className="settings-field models-pane-section" aria-labelledby="settings-models-title">
                    <span className="visually-hidden" id="settings-models-title">{t('settings.models.title')}</span>
                    <p className="settings-hint">{t('settings.models.lede')}</p>
                    {planError && <ErrorNotice message={planError} />}
                    {plan && !plan.lemonade.reachable && (
                        <p className="settings-hint">{t('settings.models.unavailable')}</p>
                    )}
                    {!plan && !planError && <p className="settings-hint"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('setup.models.loading')}</p>}
                    {plan && plan.lemonade.reachable && selection && (
                        <>
                            <ModelChecklist
                                plan={plan}
                                selection={selection}
                                onToggle={(id, on) => setSelection(toggle(selection, catalog, id, on))}
                                onDefaultChat={(id) => setSelection(chooseChat(selection, catalog, id))}
                                labelledBy="settings-models-title"
                                place="settings"
                                disabled={busy}
                                progress={progress}
                                rowActions={(e) => (e.downloaded && e.id !== selection.defaultChat ? (
                                    <button
                                        type="button"
                                        className="btn-secondary"
                                        onClick={() => setSheet({ kind: 'remove', entry: e })}
                                        disabled={busy || progress[e.id]?.state === 'downloading'}
                                        aria-label={t('settings.models.removeAria', { name: e.name })}
                                    >
                                        {t('settings.models.remove')}
                                    </button>
                                ) : null)}
                            />
                            <SelectionSummary plan={plan} selection={selection} />
                            <div className="models-apply">
                                <button type="button" className="btn-primary" disabled={!staged || busy} onClick={() => void apply(false, false)}>
                                    {busy && <Loader2 size={13} className="spin" aria-hidden="true" />}
                                    {busy ? t('settings.models.applying') : toDownload.length > 0
                                        ? t('settings.models.applyDownload', { size: formatSize(Math.round(downloadGb * 10) / 10) })
                                        : t('settings.models.apply')}
                                </button>
                            </div>
                        </>
                    )}
                    {plan?.lemonade.mode === 'external' && <p className="settings-hint">{t('settings.models.folderOwnServer')}</p>}
                    {plan?.lemonade.mode === 'gaia' && plan.lemonade.reachable && (
                        <ModelsFolderForm folder={plan.lemonade.models_folder ?? null} missing={plan.lemonade.models_folder_missing} onChanged={folderChanged} />
                    )}
                    {notice?.ok && <p className="settings-ok" role="status">{notice.text}</p>}
                    {notice && !notice.ok && <ErrorNotice message={notice.text} />}
                </section>
            </SettingsDisclosure>

            {(gpu?.applies || (gpuError && !isServerDown(gpuError))) && (
                <SettingsDisclosure title={t('gpu.settingsTitle')} titleId="settings-gpu-title" defaultOpen={!!gpu?.pending || !!gpuError}>
                    <section className="settings-field models-pane-section" aria-labelledby="settings-gpu-title">
                        {gpuError && <p className="settings-error" role="alert">{gpuError}</p>}
                        {gpu?.applies && <GpuMemoryPanel status={gpu} onStatus={setGpu} mode="settings" names={names} headingId="settings-gpu-title" />}
                    </section>
                </SettingsDisclosure>
            )}

            {downloadsSlot ? createPortal(downloads, downloadsSlot) : downloadsSlot === undefined && downloads}

            {sheet?.kind === 'remove' && (
                <ConfirmSheet
                    title={t('settings.models.removeTitle', { name: sheet.entry.name })}
                    confirmLabel={t('settings.models.removeConfirm')}
                    cancelLabel={t('settings.models.keep')}
                    danger
                    onConfirm={() => void remove(sheet.entry)}
                    onCancel={() => setSheet(null)}
                >
                    <p>{isVision(sheet.entry)
                        ? t('settings.models.removeVision', { size: formatSize(sheet.entry.full_size_gb ?? 0) })
                        : t('settings.models.removeBody', { size: formatSize(sheet.entry.full_size_gb ?? 0) })}</p>
                </ConfirmSheet>
            )}
            {sheet?.kind === 'no_fit' && (
                <ConfirmSheet
                    title={onlyTight(sheet.models) ? t('setup.confirm.tightOne', { name: sheet.models[0].name }) : sheet.models.length === 1 ? t('setup.confirm.noFitOne', { name: sheet.models[0].name }) : t('setup.confirm.noFitMany')}
                    confirmLabel={onlyTight(sheet.models) ? t('setup.confirm.useAnyway') : t('setup.confirm.downloadAnyway')}
                    cancelLabel={t(onlyTight(sheet.models) ? 'setup.confirm.changeModels' : 'setup.confirm.pickSmaller')}
                    onConfirm={() => { setSheet(null); void apply(true, sheet.acknowledgeLowDisk, sheet.defaultChanged); }}
                    onCancel={() => setSheet(null)}
                >
                    {sheet.models.map((e) => <p key={e.id}><bdi>{e.name}</bdi>: {tooBigText(e, t)}</p>)}
                </ConfirmSheet>
            )}
            {sheet?.kind === 'low_disk' && (
                <ConfirmSheet
                    title={sheet.title}
                    confirmLabel={t('setup.confirm.downloadAnyway')}
                    cancelLabel={t('setup.confirm.changeModels')}
                    onConfirm={() => { setSheet(null); void apply(sheet.acknowledgeNoFit, true); }}
                    onCancel={() => setSheet(null)}
                >
                    <p>{sheet.message}</p>
                </ConfirmSheet>
            )}
            {!sheet && asking && (
                <DownloadConfirmation
                    model={asking.item.id}
                    detail={asking.detail}
                    onConfirm={() => void confirmDownload()}
                    onCancel={dismissAsking}
                />
            )}
            {sheet?.kind === 'server' && (
                <ConfirmSheet
                    title={t('setup.confirm.noFitServerTitle')}
                    confirmLabel={t('setup.confirm.useAnyway')}
                    cancelLabel={t('setup.confirm.changeModels')}
                    onConfirm={() => { setSheet(null); void apply(true, sheet.acknowledgeLowDisk); }}
                    onCancel={() => setSheet(null)}
                >
                    <p>{sheet.detail.message}</p>
                </ConfirmSheet>
            )}
        </>
    );
}
