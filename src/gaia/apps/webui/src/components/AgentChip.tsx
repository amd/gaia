// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Feather, Loader2, Sparkles } from 'lucide-react';
import { useT } from '../i18n/useT';
import { ref, type MessageKey, type Param } from '../i18n/registry';
import * as api from '../services/api';
import { useActiveAgentStore } from '../stores/activeAgentStore';
import { useChatStore } from '../stores/chatStore';
import { useModelStore } from '../stores/modelStore';
import type { FlagshipAgent } from '../types';
import { Popover } from './Popover';
import { busyChats, saveErrorParam, type BusyChat } from './setup/AgentChoice';
import { BusyChatLinks } from './BusyChatLinks';

const AGENTS: { id: FlagshipAgent; label: MessageKey; note: MessageKey }[] = [
    { id: 'gaiacpp', label: 'setup.agent.gaiacpp', note: 'agentMenu.gaiacppNote' },
    { id: 'gaiapy', label: 'setup.agent.gaiapy', note: 'agentMenu.gaiapyNote' },
];

/** GAIA's size: which agent answers and how much of it runs, with a menu to change either. */
export function AgentChip() {
    const t = useT();
    const current = useActiveAgentStore((s) => s.current);
    const refresh = useActiveAgentStore((s) => s.refresh);
    const mode = useActiveAgentStore((s) => s.mode);
    const refreshMode = useActiveAgentStore((s) => s.refreshMode);
    const setCurrent = useActiveAgentStore((s) => s.setCurrent);
    const settingsOpen = useChatStore((s) => s.settingsSection !== null);
    const openSettings = useChatStore((s) => s.openSettings);
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const [switching, setSwitching] = useState<FlagshipAgent | null>(null);
    const [error, setError] = useState<Param | null>(null);
    const [busy, setBusy] = useState<BusyChat[]>([]);
    const close = useCallback(() => setOpen(false), []);

    // Re-read on close: Settings is the other place the agent is switched.
    useEffect(() => {
        if (!settingsOpen) void refresh();
    }, [settingsOpen, refresh]);
    // HarnessNotice reads it as the app starts. Settings changes it, and so does a new chat model while GAIA picks it.
    const model = useModelStore((s) => s.active?.model);
    const seen = useRef({ settingsOpen, model });
    useEffect(() => {
        const was = seen.current;
        seen.current = { settingsOpen, model };
        if (settingsOpen) return;
        if (was.settingsOpen || (was.model && model && was.model !== model)) void refreshMode();
    }, [settingsOpen, model, refreshMode]);

    const choose = async (id: FlagshipAgent) => {
        if (id === current) return setOpen(false);
        setSwitching(id);
        setError(null);
        setBusy([]);
        try {
            const updated = await api.updateSettings({ flagship_agent: id });
            setCurrent(updated.flagship_agent);
            setOpen(false);
        } catch (err) {
            // The menu stays open on a refusal, so the reason is read where the choice was made.
            setError(saveErrorParam(err));
            setBusy(busyChats(err));
        } finally {
            setSwitching(null);
        }
    };

    const agent = AGENTS.find((a) => a.id === current);
    // Not read yet, or a name a newer GAIA wrote.
    if (!agent) return null;
    const fast = agent.id === 'gaiacpp';
    const Icon = fast ? Feather : Sparkles;
    const modeName = mode && t(`features.mode.${mode}.name`);
    return (
        <div className="composer-chip-wrap">
            <button
                ref={anchor}
                type="button"
                className="composer-chip composer-chip-agent"
                onClick={() => setOpen((v) => !v)}
                aria-haspopup="dialog"
                aria-expanded={open}
                title={[
                    t(fast ? 'composer.agentFastTitle' : 'composer.agentFullTitle'),
                    mode && t('agentMenu.features', { mode: ref(`features.mode.${mode}.name`) }),
                ].filter(Boolean).join('\n')}
            >
                <Icon size={13} aria-hidden="true" />
                <span className="composer-chip-label" dir="auto">{t(agent.label)}</span>
                {/* The title carries it for a screen reader. */}
                {modeName && <span className="composer-chip-detail" aria-hidden="true">{modeName}</span>}
                <ChevronDown size={12} aria-hidden="true" />
            </button>
            <Popover open={open} onClose={close} anchor={anchor} label={t('agentMenu.label')} align="end" className="agent-menu">
                {error && (
                    <div className="popover-message is-error" role="alert">
                        {t('setup.agent.saveFailed', { error })}
                        <BusyChatLinks chats={busy} onOpened={close} />
                    </div>
                )}
                <div role="radiogroup" aria-label={t('agentMenu.label')}>
                    {AGENTS.map((a) => (
                        <button
                            key={a.id}
                            type="button"
                            role="radio"
                            aria-checked={current === a.id}
                            className="popover-item"
                            disabled={switching !== null}
                            onClick={() => void choose(a.id)}
                        >
                            <span className="popover-item-check" aria-hidden="true">
                                {switching === a.id ? <Loader2 size={13} className="spin" /> : current === a.id ? <Check size={13} /> : null}
                            </span>
                            <span className="popover-item-body">
                                <span className="popover-item-title">{t(a.label)}</span>
                                <span className="popover-item-note">{t(a.note)}</span>
                            </span>
                        </button>
                    ))}
                </div>
                <div className="popover-divider" />
                {mode && (
                    <button
                        type="button"
                        className="popover-item"
                        onClick={() => { setOpen(false); openSettings('features'); }}
                    >
                        <span className="popover-item-check" />
                        <span className="popover-item-body">
                            <span className="popover-item-title">{t('agentMenu.features', { mode: ref(`features.mode.${mode}.name`) })}</span>
                            <span className="popover-item-note">{t('agentMenu.featuresNote')}</span>
                        </span>
                    </button>
                )}
                <button
                    type="button"
                    className="popover-item"
                    onClick={() => { setOpen(false); openSettings('agent'); }}
                >
                    <span className="popover-item-check" />
                    <span className="popover-item-body"><span className="popover-item-title">{t('agentMenu.settings')}</span></span>
                </button>
            </Popover>
        </div>
    );
}
