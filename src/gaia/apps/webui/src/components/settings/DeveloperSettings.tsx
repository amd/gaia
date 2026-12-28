// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2 } from 'lucide-react';
import * as api from '../../services/api';
import { log } from '../../utils/logger';
import { displayModelName, useModelNames } from '../../stores/modelStore';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { isolate, type MessageKey } from '../../i18n/registry';
import { InfoBubble } from '../InfoBubble';
import type { MCPServerStatus, Settings } from '../../types';
import { SaveError } from './SaveError';
import { DeveloperWorkspace } from './DeveloperWorkspace';
import { RadioGroup } from '../RadioGroup';
import '../SettingsModal.css';
import './DeveloperSettings.css';

type DeveloperMode = Pick<Settings,
    'developer_mode' | 'developer_mode_locked' | 'developer_mode_blocked_by' | 'developer_mode_chat_model'>;
const TIERS: { value: Settings['feature_tier']; label: MessageKey }[] = [
    { value: '', label: 'settings.developer.tierAuto' },
    { value: 'full', label: 'settings.developer.tierFull' },
    { value: 'compact', label: 'settings.developer.tierCompact' },
];

const CODERS: { value: Settings['developer_coder']; label: MessageKey }[] = [
    { value: 'gaia', label: 'settings.developer.coderGaia' },
    { value: 'claude-code', label: 'settings.developer.coderClaudeCode' },
];

// The catalogue can give both routes the same model name. Keep the route
// visible and offer the full identifier in the button's tooltip.
function codingModelName(id: string): string {
    if (id === 'fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast') return 'DeepSeek V4.1 Flash 1214 · Ultra-fast';
    if (id === 'fireworks.deepseek-v4p1-flash-1214') return 'DeepSeek V4.1 Flash 1214';
    return displayModelName(id);
}

type Coder = Pick<Settings,
    'developer_coder' | 'developer_coder_model' | 'developer_coder_models' | 'developer_coder_claude_code_installed'>;

/** Developer mode, and the settings only someone working on GAIA itself needs. */
export function DeveloperSettings() {
    const t = useT();
    useModelNames();
    const openSettings = useChatStore((s) => s.openSettings);
    const [mode, setMode] = useState<DeveloperMode | null>(null);
    const [savingMode, setSavingMode] = useState(false);
    const [modeError, setModeError] = useState<string | null>(null);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [savedError, setSavedError] = useState('');
    const [coder, setCoder] = useState<Coder | null>(null);
    const [savingCoder, setSavingCoder] = useState(false);
    const [coderError, setCoderError] = useState<string | null>(null);

    const [tier, setTier] = useState<Pick<Settings, 'feature_tier' | 'feature_tier_locked'> | null>(null);
    const [savingTier, setSavingTier] = useState(false);
    const [tierError, setTierError] = useState<string | null>(null);

    const [dynamicTools, setDynamicTools] = useState(false);
    const [dynamicToolsLocked, setDynamicToolsLocked] = useState(false);
    const [savingDynamicTools, setSavingDynamicTools] = useState(false);
    const [dynamicToolsError, setDynamicToolsError] = useState<string | null>(null);
    const [mcpServers, setMcpServers] = useState<MCPServerStatus[]>([]);

    const adopt = useCallback((s: Settings) => {
        setMode({
            developer_mode: s.developer_mode,
            developer_mode_locked: s.developer_mode_locked,
            developer_mode_blocked_by: s.developer_mode_blocked_by,
            developer_mode_chat_model: s.developer_mode_chat_model,
        });
        setCoder({
            developer_coder: s.developer_coder,
            developer_coder_model: s.developer_coder_model,
            developer_coder_models: s.developer_coder_models,
            developer_coder_claude_code_installed: s.developer_coder_claude_code_installed,
        });
        setSavedError(s.developer_settings_error);
        setTier({ feature_tier: s.feature_tier, feature_tier_locked: s.feature_tier_locked });
        setDynamicTools(s.dynamic_tools);
        setDynamicToolsLocked(s.dynamic_tools_locked);
    }, []);

    useEffect(() => {
        api.getSettings()
            .then(adopt)
            .catch((err) => {
                log.system.error('Failed to load settings', err);
                setLoadError(err instanceof Error ? err.message : String(err));
            });
        api.getMCPRuntimeStatus()
            .then((r) => setMcpServers(r.servers))
            .catch((err) => log.system.warn('MCP status unavailable', err));
    }, [adopt]);

    const toggleMode = useCallback(async () => {
        if (!mode || mode.developer_mode_locked || savingMode) return;
        const next = !mode.developer_mode;
        setMode({ ...mode, developer_mode: next });
        setSavingMode(true);
        setModeError(null);
        try {
            log.system.info('Saving developer_mode setting', { developer_mode: next });
            adopt(await api.updateSettings({ developer_mode: next }));
        } catch (err) {
            log.system.error('Failed to save developer_mode', err);
            setMode(mode);
            setModeError(err instanceof Error ? err.message : String(err));
        } finally {
            setSavingMode(false);
        }
    }, [adopt, mode, savingMode]);

    const saveCoder = useCallback(async (change: Pick<Settings, 'developer_coder'> | Pick<Settings, 'developer_coder_model'>) => {
        if (!coder || savingCoder) return;
        setCoder({ ...coder, ...change });
        setSavingCoder(true);
        setCoderError(null);
        try {
            log.system.info('Saving developer coder setting', change);
            adopt(await api.updateSettings(change));
        } catch (err) {
            log.system.error('Failed to save the developer coder', err);
            setCoder(coder);
            setCoderError(err instanceof Error ? err.message : String(err));
        } finally {
            setSavingCoder(false);
        }
    }, [adopt, coder, savingCoder]);

    const saveTier = useCallback(async (next: Settings['feature_tier']) => {
        if (!tier || tier.feature_tier_locked || savingTier || tier.feature_tier === next) return;
        setTier({ ...tier, feature_tier: next });
        setSavingTier(true);
        setTierError(null);
        try {
            log.system.info('Saving feature_tier setting', { feature_tier: next });
            adopt(await api.updateSettings({ feature_tier: next }));
        } catch (err) {
            log.system.error('Failed to save feature_tier', err);
            setTier(tier);
            setTierError(err instanceof Error ? err.message : String(err));
        } finally {
            setSavingTier(false);
        }
    }, [adopt, tier, savingTier]);

    const toggleDynamicTools = useCallback(async () => {
        if (dynamicToolsLocked || savingDynamicTools) return;
        const previous = dynamicTools;
        setDynamicTools(!previous);
        setSavingDynamicTools(true);
        setDynamicToolsError(null);
        try {
            log.system.info('Saving dynamic_tools setting', { dynamic_tools: !previous });
            const updated = await api.updateSettings({ dynamic_tools: !previous });
            setDynamicTools(updated.dynamic_tools);
            setDynamicToolsLocked(updated.dynamic_tools_locked);
        } catch (err) {
            log.system.error('Failed to save dynamic_tools', err);
            setDynamicTools(previous);
            setDynamicToolsError(err instanceof Error ? err.message : String(err));
        } finally {
            setSavingDynamicTools(false);
        }
    }, [dynamicTools, dynamicToolsLocked, savingDynamicTools]);

    const on = !!mode?.developer_mode;
    const blockedBy = mode?.developer_mode_blocked_by ?? '';
    const chatModel = mode?.developer_mode_chat_model;

    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.developer')}</h2>
            <section className="settings-card" aria-labelledby="developer-mode-title">
                <div className="setting-row developer-mode-row">
                    <span className="developer-mode-name">
                        <strong id="developer-mode-title">{t('settings.developer.modeTitle')}</strong>
                        <InfoBubble label={t('settings.developer.modeAbout')}>
                            <div className="info-bubble-title">{t('settings.developer.aboutTitle')}</div>
                            <ul className="info-bubble-lines">
                                <li>{t('settings.developer.aboutWork')}</li>
                                <li>{t('settings.developer.aboutConsent')}</li>
                                <li>{t('settings.developer.aboutModel')}</li>
                                <li>{t('settings.developer.aboutCost')}</li>
                            </ul>
                        </InfoBubble>
                    </span>
                    <label className="toggle-switch">
                        <input
                            type="checkbox"
                            role="switch"
                            checked={on}
                            aria-labelledby="developer-mode-title"
                            aria-describedby="developer-mode-hint"
                            onChange={() => void toggleMode()}
                            // Stays enabled while saving so keyboard focus is not dropped.
                            disabled={!mode || mode.developer_mode_locked}
                            aria-busy={savingMode}
                        />
                        <span className="toggle-track" />
                    </label>
                </div>
                <p className="settings-hint" id="developer-mode-hint">{t('settings.developer.modeHint')}</p>
                {mode?.developer_mode_locked && <p className="model-status-hint">{t('settings.developer.locked')}</p>}
                {on && !blockedBy && (
                    <p className="settings-ok developer-mode-state" role="status">
                        <CheckCircle2 size={13} aria-hidden="true" /> {t('settings.developer.running')}
                    </p>
                )}
                {on && blockedBy === 'model' && (
                    <div className="model-warning" role="status">
                        <AlertCircle size={14} />
                        <div className="model-warning-content">
                            <p>
                                {chatModel
                                    ? t('settings.developer.blockedModel', { model: isolate(displayModelName(chatModel), 'ltr') })
                                    : t('settings.developer.blockedNoModel')}
                            </p>
                            <button type="button" className="btn-secondary" onClick={() => openSettings('model')}>
                                {t('settings.developer.chooseModel')}
                            </button>
                        </div>
                    </div>
                )}
                {on && blockedBy === 'harness' && (
                    <div className="model-warning" role="status">
                        <AlertCircle size={14} />
                        <div className="model-warning-content">
                            <p>{t('settings.developer.blockedHarness')}</p>
                        </div>
                    </div>
                )}
                {modeError && <SaveError message={modeError} />}
                {loadError && <p className="settings-error" role="alert">{t('settings.developer.loadFailed', { reason: loadError })}</p>}
                {savedError && <p className="settings-error" role="alert"><bdi dir="ltr">{savedError}</bdi></p>}
            </section>

            {on && !blockedBy && coder && !savingMode && (
                <DeveloperWorkspace native={coder.developer_coder === 'gaia'} />
            )}

            {coder && (
                <section className="settings-card" aria-labelledby="developer-coder-label">
                    <div className="settings-field">
                        <strong id="developer-coder-label">{t('settings.developer.coderTitle')}</strong>
                        <RadioGroup className="segmented" aria-labelledby="developer-coder-label" aria-describedby="developer-coder-hint">
                            {CODERS.map((c) => (
                                <button
                                    key={c.value}
                                    type="button"
                                    role="radio"
                                    aria-checked={coder.developer_coder === c.value}
                                    className={coder.developer_coder === c.value ? 'is-active' : ''}
                                    disabled={c.value === 'claude-code' && !coder.developer_coder_claude_code_installed}
                                    onClick={() => { if (coder.developer_coder !== c.value) void saveCoder({ developer_coder: c.value }); }}
                                >
                                    <bdi>{t(c.label)}</bdi>
                                </button>
                            ))}
                        </RadioGroup>
                        <span className="settings-hint" id="developer-coder-hint">
                            {!coder.developer_coder_claude_code_installed
                                ? t(coder.developer_coder === 'claude-code' ? 'settings.developer.coderClaudeGone' : 'settings.developer.coderClaudeMissing')
                                : coder.developer_coder === 'claude-code'
                                    ? t('settings.developer.coderClaudeNote')
                                    : t('settings.developer.coderHint')}
                        </span>
                    </div>
                    {coder.developer_coder === 'gaia' && (
                        <div className="settings-field">
                            <span className="settings-label" id="developer-coder-model-label">{t('settings.developer.coderModel')}</span>
                            <RadioGroup className="segmented developer-coder-models" aria-labelledby="developer-coder-model-label">
                                {coder.developer_coder_models.map((id) => (
                                    <button
                                        key={id}
                                        type="button"
                                        title={id}
                                        role="radio"
                                        aria-checked={coder.developer_coder_model === id}
                                        className={coder.developer_coder_model === id ? 'is-active' : ''}
                                        onClick={() => { if (coder.developer_coder_model !== id) void saveCoder({ developer_coder_model: id }); }}
                                    >
                                        <bdi dir="ltr">{codingModelName(id)}</bdi>
                                    </button>
                                ))}
                            </RadioGroup>
                        </div>
                    )}
                    {coderError && <SaveError message={coderError} />}
                </section>
            )}

            {tier && (
                <section className="settings-card" aria-labelledby="developer-tier-label">
                    <div className="settings-field">
                        <strong id="developer-tier-label">{t('settings.developer.tierTitle')}</strong>
                        <RadioGroup className="segmented" aria-labelledby="developer-tier-label" aria-describedby="developer-tier-hint">
                            {TIERS.map((c) => (
                                <button
                                    key={c.value || 'auto'}
                                    type="button"
                                    role="radio"
                                    aria-checked={tier.feature_tier === c.value}
                                    className={tier.feature_tier === c.value ? 'is-active' : ''}
                                    disabled={tier.feature_tier_locked || (!on && c.value !== '')}
                                    onClick={() => void saveTier(c.value)}
                                >
                                    {t(c.label)}
                                </button>
                            ))}
                        </RadioGroup>
                        <span className="settings-hint" id="developer-tier-hint">
                            {t(on ? 'settings.developer.tierHint' : 'settings.developer.tierNeedsMode')}
                        </span>
                    </div>
                    {on && tier.feature_tier === 'full' && (
                        <p className="model-status-hint developer-mode-state" role="status">
                            <AlertCircle size={13} aria-hidden="true" /> {t('settings.developer.tierFullWarning')}
                        </p>
                    )}
                    {tier.feature_tier_locked && <p className="model-status-hint">{t('settings.developer.tierLocked')}</p>}
                    {tierError && <SaveError message={tierError} />}
                </section>
            )}

            <section className="settings-card" aria-labelledby="developer-dynamic-title">
                <label className="setting-row">
                    <strong id="developer-dynamic-title">{t('settings.advanced.dynamicTitle')}</strong>
                    <span className="toggle-switch">
                        <input
                            type="checkbox"
                            role="switch"
                            checked={dynamicTools}
                            onChange={() => void toggleDynamicTools()}
                            disabled={!mode || dynamicToolsLocked}
                            aria-busy={savingDynamicTools}
                            aria-describedby="developer-dynamic-hint"
                        />
                        <span className="toggle-track" />
                    </span>
                </label>
                <p className="settings-hint" id="developer-dynamic-hint">{t('settings.advanced.dynamicDesc')}</p>
                {dynamicToolsLocked && <p className="model-status-hint">{t('settings.advanced.dynamicLocked')}</p>}
                {dynamicToolsError && <SaveError message={dynamicToolsError} />}
            </section>

            {mcpServers.length > 0 && (
                <section className="settings-card" aria-labelledby="developer-mcp-title">
                    <div className="developer-card-head">
                        <strong id="developer-mcp-title">{t('settings.advanced.mcp')}</strong>
                        <bdi dir="ltr" className="settings-disclosure-count">{mcpServers.length}</bdi>
                    </div>
                    <div className="status-grid">
                        {mcpServers.map((s) => (
                            <div key={s.name} className="status-row">
                                <bdi className="status-label">{s.name}</bdi>
                                <div className="status-value-wrap">
                                    {s.connected ? (
                                        <span className="status-value ok mcp-status-connected">
                                            <CheckCircle2 size={12} />
                                            {t.plural('settings.advanced.tools', s.tool_count)}
                                        </span>
                                    ) : (
                                        <span className="status-value warn mcp-status-failed" title={s.error ?? undefined}>
                                            <AlertCircle size={12} />
                                            {t('settings.custom.failed')}
                                        </span>
                                    )}
                                </div>
                            </div>
                        ))}
                    </div>
                </section>
            )}
        </div>
    );
}
