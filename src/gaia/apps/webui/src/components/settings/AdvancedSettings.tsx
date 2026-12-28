// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState, useRef, useCallback, type ReactNode } from 'react';
import { ChevronDown, Loader2, CheckCircle2, AlertCircle, ScrollText } from 'lucide-react';
import * as api from '../../services/api';
import { log } from '../../utils/logger';
import { DEFAULT_MODEL_NAME } from '../../utils/constants';
import { useModelActions } from '../../hooks/useModelActions';
import { displayModelName, syncModelAfterSettingChange, useModelNames, useModelStore } from '../../stores/modelStore';
import { formatGb, gpuNames } from '../../utils/modelLabels';
import { useT, type Translate } from '../../i18n/useT';
import { isolate, type MessageKey } from '../../i18n/registry';
import { SaveAllLogs } from '../LogsDialog';
import { useLogsStore } from '../../stores/logsStore';
import type { SystemStatus } from '../../types';
import { LemonadeServerSection } from './LemonadeServerSection';
import { ErrorNotice, needsLocalSetup, SetUpLocalButton, startHintText } from './ErrorNotice';
import { customModelNote } from '../../utils/modelServer.core';
import { ModelServerPanel } from './ModelServerPanel';
import { SaveError } from './SaveError';
import { SettingsDisclosure } from './SettingsDisclosure';
import '../SettingsModal.css';

/** Model server status and choice, logs, and the custom model id. */
export function AdvancedSettings() {
    const t = useT();
    useModelNames();
    const [status, setStatus] = useState<SystemStatus | null>(null);
    const [loading, setLoading] = useState(true);

    // Active Model override
    const [customModel, setCustomModel] = useState<string>('');
    const [savedCustomModel, setSavedCustomModel] = useState<string>('');
    const [settingsLoaded, setSettingsLoaded] = useState(false);
    const [savingModel, setSavingModel] = useState(false);
    const [saveError, setSaveError] = useState<string | null>(null);
    /** A saved ID the model server doesn't list ('unlisted') or couldn't be asked about ('unchecked'). */
    const [saveNote, setSaveNote] = useState<{ kind: 'unlisted' | 'unchecked'; id: string } | null>(null);
    const [justSaved, setJustSaved] = useState(false);
    const justSavedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

    useEffect(() => {
        log.system.info('Checking system status...');
        const t = log.system.time();
        api.getSystemStatus()
            .then((s) => {
                setStatus(s);
                log.system.timed('System status received', t, {
                    lemonade: s.lemonade_running ? 'running' : 'stopped',
                    model: s.model_loaded || 'none',
                    embedding: s.embedding_model_loaded ? 'yes' : 'no',
                    disk: `${s.disk_space_gb}GB free`,
                    memory: s.memory_available_gb != null ? `${s.memory_available_gb}GB available` : 'unknown',
                });
                if (!s.lemonade_running) {
                    log.system.warn('Lemonade Server is NOT running.');
                }
            })
            .catch((err) => {
                log.system.error('Failed to get system status', err);
                setStatus(null);
            })
            .finally(() => setLoading(false));

        api.getSettings()
            .then((s) => {
                const value = s.custom_model ?? '';
                setCustomModel(value);
                setSavedCustomModel(value);
                // The saved ID's state, not only the last save's.
                setSaveNote(customModelNote(value, s.model_status));
            })
            .catch((err) => {
                log.system.error('Failed to load settings', err);
            })
            .finally(() => setSettingsLoaded(true));
    }, []);

    useEffect(() => {
        return () => { if (justSavedTimerRef.current) clearTimeout(justSavedTimerRef.current); };
    }, []);

    const saveCustomModel = useCallback(async () => {
        const trimmed = customModel.trim();
        const payload = trimmed.length > 0 ? trimmed : '';
        const modelBefore = useModelStore.getState().active?.model;
        setSavingModel(true);
        setSaveError(null);
        setSaveNote(null);
        setJustSaved(false);
        try {
            log.system.info('Saving custom_model override', { custom_model: payload });
            const updated = await api.updateSettings({ custom_model: payload });
            const nextValue = updated.custom_model ?? '';
            setCustomModel(nextValue);
            setSavedCustomModel(nextValue);
            // The chip, the picker and this pane's own status still name the old model.
            void syncModelAfterSettingChange(modelBefore);
            api.getSystemStatus().then(setStatus).catch((err) => log.system.error('Failed to get system status', err));
            setSaveNote(customModelNote(nextValue, updated.model_status));
            setJustSaved(true);
            if (justSavedTimerRef.current) clearTimeout(justSavedTimerRef.current);
            justSavedTimerRef.current = setTimeout(() => setJustSaved(false), 2200);
        } catch (err) {
            log.system.error('Failed to save custom_model', err);
            // The backend's 422 is pydantic's English; say it in the UI's language.
            const refused = err instanceof api.ApiError && err.httpStatus === 422 && err.fields.includes('custom_model');
            setSaveError(refused ? t('settings.advanced.customModelInvalid') : err instanceof Error ? err.message : String(err));
        } finally {
            setSavingModel(false);
        }
    }, [customModel, t]);

    const customModelDirty = customModel.trim() !== savedCustomModel.trim();

    // null: an unreadable config hides the model; the banner shows config_error.
    const modelName = status ? status.default_model_name : DEFAULT_MODEL_NAME;
    const { isLoadingModel, isDownloadingModel, downloadError, downloadPrompt, loadModel, downloadModel } = useModelActions(modelName ?? undefined);


    // A cloud model runs off this PC: no device, download, load or context to manage.
    const cloudModel   = !!status?.default_model_is_cloud;
    // A model Lemonade doesn't have (e.g. a mistyped custom ID) can't be loaded, so offer no Load.
    const wrongModel   = !cloudModel && !!(status?.lemonade_running && status.model_loaded && status.expected_model_loaded === false && status.model_downloaded !== false);
    const smallContext = !cloudModel && !!(status?.lemonade_running && status.model_loaded && status.context_size_sufficient === false);
    const notDownloaded = !cloudModel && !!(status?.lemonade_running && !status.model_loaded && status.model_downloaded === false);
    const needsLoad    = (wrongModel || smallContext) && modelName !== null;
    const stoppedHint  = status && !status.lemonade_running && !needsLocalSetup(status) && !status.lemonade_error
        ? startHintText(t, status)
        : null;

    return (
        <div className="settings-pane">
            {downloadPrompt}
            <h2 className="settings-pane-title">{t('settings.section.advanced')}</h2>
            <section className="settings-card" aria-label={t('settings.advanced.status')}>
                {loading ? (
                    <>
                        <p className="visually-hidden" role="status">{t('settings.advanced.checking')}</p>
                        {/* The rows the answer fills, so nothing below moves when it comes. */}
                        <div className="status-grid" aria-hidden="true">
                            {(['settings.advanced.modelServer', 'settings.section.model', 'settings.advanced.disk'] as const).map((label) => (
                                <div key={label} className="status-row">
                                    <span className="status-label">{t(label)}</span>
                                    <span className="status-value is-pending">…</span>
                                </div>
                            ))}
                        </div>
                        <details className="settings-more is-pending" aria-hidden="true"><summary tabIndex={-1}>{t('settings.advanced.details')}</summary></details>
                    </>
                ) : status ? (
                    <>
                        <div className="status-grid">
                            <StatusRow
                                label={t('settings.advanced.modelServer')}
                                value={status.lemonade_running
                                    ? (status.lemonade_version ? t('settings.advanced.runningAt', { version: status.lemonade_version }) : t('settings.advanced.running'))
                                    : needsLocalSetup(status) ? t('settings.advanced.notInstalled')
                                    : status.lemonade_error ? t('settings.advanced.unavailable') : t('settings.advanced.notRunning')}
                                ok={status.lemonade_running}
                                live
                                hint={!status.lemonade_running
                                    ? (needsLocalSetup(status) ? t('settings.advanced.notInstalledHint')
                                        : status.lemonade_error ? t('settings.advanced.queryFailed', { reason: status.lemonade_error })
                                        : stoppedHint ?? t('settings.advanced.notRunningHint'))
                                    : undefined}
                            />
                            {needsLocalSetup(status) && <SetUpLocalButton className="btn-primary" />}
                            <StatusRow
                                label={t('settings.section.model')}
                                value={cloudModel && modelName ? displayModelName(modelName) : status.model_loaded || t('settings.advanced.noneLoaded')}
                                ok={cloudModel ? !!modelName : !!status.model_loaded && status.expected_model_loaded !== false}
                                hint={cloudModel ? undefined : !status.model_loaded
                                    ? t(status.lemonade_running ? 'settings.advanced.loadsFirst' : 'settings.advanced.loadsWhenBack')
                                    : status.expected_model_loaded === false
                                    ? t('settings.advanced.expected', { name: modelName ?? '' })
                                    : undefined}
                            />
                            <StatusRow
                                label={t('settings.advanced.disk')}
                                value={<bdi dir="ltr">{status.disk_space_gb} GB</bdi>}
                                ok={status.disk_space_gb > 5}
                                hint={!status.model_loaded && status.disk_space_gb < 30 ? t('settings.advanced.diskLow', { need: '6 GB', size: `${status.disk_space_gb} GB` }) : undefined}
                            />
                        </div>

                        {notDownloaded && (
                            <div className="model-action-row model-action-row--download">
                                <div className="model-action-info">
                                    <span className="model-action-label">{t('settings.advanced.notDownloaded')}</span>
                                    <span className="model-action-desc">
                                        {t('settings.advanced.notDownloadedHint', { name: modelName ?? '', need: '6 GB' })}
                                    </span>
                                </div>
                                <button
                                    className="btn-primary"
                                    onClick={() => downloadModel(false, undefined, !status.model_loaded)}
                                    disabled={isDownloadingModel}
                                >
                                    {isDownloadingModel ? (
                                        <><Loader2 size={13} className="btn-spinner" /> {t('settings.advanced.downloading')}</>
                                    ) : (
                                        t('settings.model.download')
                                    )}
                                </button>
                            </div>
                        )}
                        {notDownloaded && downloadError && <ErrorNotice message={downloadError} />}

                        {needsLoad && (
                            <div className="model-action-row model-action-row--load">
                                <div className="model-action-info">
                                    <span className="model-action-label">
                                        {wrongModel ? t('settings.advanced.wrongModel') : t('settings.advanced.smallContext')}
                                    </span>
                                    <span className="model-action-desc">
                                        {t('settings.advanced.loadHint', { name: modelName ?? '' })}
                                    </span>
                                </div>
                                <button
                                    className="btn-primary"
                                    onClick={() => loadModel()}
                                    disabled={isLoadingModel}
                                >
                                    {isLoadingModel ? (
                                        <><Loader2 size={13} className="btn-spinner" /> {t('settings.advanced.loading')}</>
                                    ) : (
                                        t('settings.advanced.load')
                                    )}
                                </button>
                            </div>
                        )}

                        <details className="settings-more">
                            <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.advanced.details')}</summary>
                            <div className="status-grid">
                                {status.model_size_gb != null && (
                                    <StatusRow label={t('settings.advanced.modelSize')} value={<bdi dir="ltr">{status.model_size_gb} GB</bdi>} ok={true} />
                                )}
                                {status.model_device && !cloudModel && (
                                    <StatusRow label={t('settings.advanced.device')} value={status.model_device.toUpperCase()} ok={status.model_device !== 'cpu'} />
                                )}
                                {status.model_context_size != null && (
                                    <StatusRow label={t('settings.advanced.context')} value={t('settings.ctx.tokens', { size: `${(status.model_context_size / 1024).toFixed(0)}K` })} ok={status.context_size_sufficient} />
                                )}
                                {status.model_labels && status.model_labels.length > 0 && (
                                    <StatusRow label={t('settings.advanced.capabilities')} value={capabilitiesText(t, status.model_labels)} ok={true} />
                                )}
                                <StatusRow label={t('settings.advanced.embedding')} value={status.embedding_model_loaded ? t('settings.advanced.available') : t('settings.advanced.notLoaded')} ok={status.embedding_model_loaded} />
                                {gpuNames(status).map((name) => (
                                    <StatusRow key={name} label="GPU" value={<bdi>{`${name}${name === status.gpu_name && status.gpu_vram_gb ? ` (${formatGb(status.gpu_vram_gb)})` : ''}`}</bdi>} ok={true} />
                                ))}
                                <StatusRow
                                    label={t('settings.advanced.memory')}
                                    value={status.memory_available_gb != null ? <bdi dir="ltr">{status.memory_available_gb} GB</bdi> : t('settings.advanced.unknown')}
                                    ok={status.memory_available_gb != null && status.memory_available_gb > 2}
                                />
                                {status.processor_name && (
                                    <StatusRow label={t('settings.advanced.processor')} value={<bdi>{status.processor_name}</bdi>} ok={true} />
                                )}
                            </div>
                            {status.lemonade_running && modelName !== null && !cloudModel && (
                                <div className="force-redownload-row">
                                    <span className="force-redownload-label">{t('settings.advanced.corrupted')}</span>
                                    <button
                                        className="btn-secondary"
                                        onClick={() => downloadModel(true, undefined, !status.model_loaded)}
                                        disabled={isDownloadingModel}
                                    >
                                        {isDownloadingModel ? (
                                            <><Loader2 size={12} className="btn-spinner" /> {t('settings.advanced.downloading')}</>
                                        ) : (
                                            t('settings.advanced.redownload')
                                        )}
                                    </button>
                                </div>
                            )}
                            {!notDownloaded && downloadError && <ErrorNotice message={downloadError} />}
                        </details>
                    </>
                ) : (
                    <div className="status-error">
                        <p>{t('settings.advanced.unreachable')}</p>
                    </div>
                )}
            </section>

            <LogsCard />

            <SettingsDisclosure title={t('settings.advanced.serverTitle')} hint={t('settings.advanced.serverHint')} targetId="model-server">
                <ModelServerPanel />
                <LemonadeServerSection />
            </SettingsDisclosure>

            <SettingsDisclosure title={t('settings.advanced.customTitle')} hint={savedCustomModel ? isolate(savedCustomModel, 'ltr') : t('settings.advanced.customHint')} targetId="custom-model">
                <p className="model-override-desc">{t('settings.advanced.customDesc')}</p>
                <div className="model-input-row">
                    <input
                        type="text"
                        className={`model-input${savedCustomModel ? ' has-override' : ''}`}
                        placeholder={t.bare('settings.advanced.customPlaceholder')}
                        value={customModel}
                        dir={customModel ? 'ltr' : undefined}
                        onChange={(e) => { setCustomModel(e.target.value); setSaveError(null); setSaveNote(null); setJustSaved(false); }}
                        onKeyDown={(e) => {
                            if (e.key === 'Enter' && !savingModel && customModelDirty && settingsLoaded) {
                                e.preventDefault();
                                void saveCustomModel();
                            }
                        }}
                        disabled={!settingsLoaded || savingModel}
                        spellCheck={false}
                        autoCapitalize="off"
                        autoCorrect="off"
                        aria-label={t('settings.advanced.customAria')}
                    />
                    <div className="model-btn-group">
                        <button
                            className="btn-primary"
                            onClick={() => { void saveCustomModel(); }}
                            disabled={!settingsLoaded || savingModel || (!customModelDirty && !justSaved)}
                            aria-label={t('settings.advanced.customSave')}
                        >
                            {savingModel ? (
                                <><Loader2 size={13} className="btn-spinner" /> {t('settings.models.applying')}</>
                            ) : justSaved ? (
                                <><CheckCircle2 size={13} /> {t('settings.advanced.saved')}</>
                            ) : (
                                t('settings.advanced.save')
                            )}
                        </button>
                    </div>
                </div>
                <p className="model-status-hint">{t('settings.advanced.customIds')}</p>
                {saveError && <SaveError message={saveError} />}
                {saveNote && (
                    <div className="model-warning" role="status">
                        <AlertCircle size={14} />
                        <div className="model-warning-content">
                            <p>
                                {saveNote.kind === 'unlisted'
                                    ? t('settings.advanced.customNotListed', { id: saveNote.id })
                                    : t('settings.advanced.customNotChecked')}
                            </p>
                        </div>
                    </div>
                )}
            </SettingsDisclosure>
        </div>
    );
}

// ── Helpers ──────────────────────────────────────────────────────────────────

/** Every log GAIA keeps, one click away, and all of them saved as one file to share. */
function LogsCard() {
    const t = useT();
    const show = useLogsStore((s) => s.show);
    return (
        <section className="settings-card" aria-labelledby="settings-logs-title">
            <h3 className="settings-label" id="settings-logs-title">{t('logs.title')}</h3>
            <p className="settings-hint">{t('logs.settingsHint')}</p>
            <div className="settings-row">
                <button type="button" className="btn-secondary" onClick={() => show('gaia')}>
                    <ScrollText size={13} aria-hidden="true" /> {t('logs.view')}
                </button>
            </div>
            <SaveAllLogs />
        </section>
    );
}

// Lemonade's model labels; one it adds later shows as sent.
const CAPABILITIES: Record<string, MessageKey> = {
    cloud: 'settings.advanced.capability.cloud',
    chat: 'settings.advanced.capability.chat',
    vision: 'settings.advanced.capability.vision',
    'tool-calling': 'settings.advanced.capability.toolCalling',
    reasoning: 'settings.advanced.capability.reasoning',
    embeddings: 'settings.advanced.capability.embeddings',
    reranking: 'settings.advanced.capability.reranking',
    coding: 'settings.advanced.capability.coding',
    audio: 'settings.advanced.capability.audio',
    image: 'settings.advanced.capability.image',
    tts: 'settings.advanced.capability.tts',
    stt: 'settings.advanced.capability.stt',
    transcription: 'settings.advanced.capability.transcription',
};

function capabilitiesText(t: Translate, labels: string[]): string {
    return t.compose((say) => labels.map((l) => (CAPABILITIES[l] ? say(CAPABILITIES[l]) : l)).join(say('mem.listSeparator')));
}

/** *live* marks a state, which is green when good; a plain fact takes a colour only when it needs a look. */
function StatusRow({ label, value, ok, hint, live = false }: { label: string; value: ReactNode; ok: boolean; hint?: string; live?: boolean }) {
    return (
        <div className={`status-row${hint ? ' status-row--has-hint' : ''}`}>
            <span className="status-label">{label}</span>
            <div className="status-value-wrap">
                <span className={`status-value${ok ? (live ? ' ok' : '') : ' warn'}`}>{value}</span>
                {hint && <span className="status-hint">{hint}</span>}
            </div>
        </div>
    );
}
