// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The terminal panel: a real shell docked between the conversation and the
 * composer, in the desktop app only. See docs/plans/desktop-terminal.mdx.
 */

import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { AlertTriangle, Check, ChevronDown, Plus, X } from 'lucide-react';
import { useT } from '../../i18n/useT';
import {
    TERMINAL_DEFAULT_HEIGHT,
    TERMINAL_MAX_HEIGHT,
    TERMINAL_MIN_HEIGHT,
    clampTerminalHeight,
    useTerminalStore,
    type TerminalTab,
} from '../../stores/terminalStore';
import { stopAgentRun } from '../../terminal/terminalActions';
import { attach, closeTab, openTab, refit, sendToGaia } from '../../terminal/terminalSessions';
import './TerminalPanel.css';

const KEY_STEP = 24;

/** The command GAIA's tab shows, so it stays in view however far the output scrolls. */
function Command({ tab }: { tab: TerminalTab }) {
    if (tab.kind !== 'gaia' || !tab.command) return null;
    return (
        // dir on the element itself isolates it and keeps the cut at the command's end in either direction.
        <code className="terminal-status-command" dir="ltr" title={tab.command}>
            {tab.command}
        </code>
    );
}

function Status({ tab }: { tab: TerminalTab }) {
    const t = useT();
    const { status } = tab;
    if (status.kind === 'error') {
        return (
            <div className="terminal-status is-failed" role="alert">
                <AlertTriangle size={13} aria-hidden="true" />
                <span>{t('terminal.startFailed', { reason: status.message })}</span>
            </div>
        );
    }
    if (status.kind === 'offered') {
        return <div className="terminal-status is-offered" role="status">{t('terminal.offered')}</div>;
    }
    if (status.kind === 'waiting') {
        return (
            <div className="terminal-status is-offered" role="alert">
                <span className="terminal-dot" aria-hidden="true" />
                <span>{t('terminal.waitingForYou')}</span>
                <Command tab={tab} />
                <button type="button" className="terminal-send" onClick={() => stopAgentRun(tab.key)}>
                    {t('terminal.stop')}
                </button>
            </div>
        );
    }
    if (status.kind === 'running' && tab.kind === 'gaia') {
        return (
            <div className="terminal-status is-offered" role="status">
                <span className="terminal-dot" aria-hidden="true" />
                <span>{t('terminal.gaiaRunning')}</span>
                <Command tab={tab} />
                <button type="button" className="terminal-send" onClick={() => stopAgentRun(tab.key)}>
                    {t('terminal.stop')}
                </button>
            </div>
        );
    }
    if (status.kind === 'running') {
        return (
            <div className="terminal-status" role="status">
                <span className="terminal-dot" aria-hidden="true" />
                <span>{t('terminal.running')}</span>
            </div>
        );
    }
    // GAIA's own command has ended. It already has the result, so there is nothing to send.
    if (status.kind === 'ran') {
        const stopped = status.exitCode === null;
        const failed = !stopped && status.exitCode !== 0;
        const seconds = status.seconds < 10 ? status.seconds.toFixed(1) : String(Math.round(status.seconds));
        return (
            <div className={`terminal-status ${failed ? 'is-failed' : stopped ? '' : 'is-ok'}`} role="status">
                {failed || stopped ? <X size={13} aria-hidden="true" /> : <Check size={13} aria-hidden="true" />}
                <span>{stopped ? t('terminal.stopped') : failed ? t('terminal.failed') : t('terminal.finished')}</span>
                <Command tab={tab} />
                <span className="terminal-status-detail">
                    {failed && <bdi dir="ltr">{t.bare('terminal.exit', { code: String(status.exitCode) })}</bdi>}
                    <bdi dir="ltr">{t.bare('answer.duration.sec', { n: seconds })}</bdi>
                </span>
            </div>
        );
    }
    if (status.kind === 'done') {
        const failed = status.result.exitCode !== 0;
        const seconds = status.seconds < 10 ? status.seconds.toFixed(1) : String(Math.round(status.seconds));
        return (
            <div className={`terminal-status ${failed ? 'is-failed' : 'is-ok'}`} role="status">
                {failed ? <X size={13} aria-hidden="true" /> : <Check size={13} aria-hidden="true" />}
                <span>{failed ? t('terminal.failed') : t('terminal.finished')}</span>
                <span className="terminal-status-detail">
                    {failed && <bdi dir="ltr">{t.bare('terminal.exit', { code: String(status.result.exitCode) })}</bdi>}
                    <bdi dir="ltr">{t.bare('answer.duration.sec', { n: seconds })}</bdi>
                </span>
                <button type="button" className="terminal-send" onClick={() => sendToGaia(tab.key)}>
                    {failed ? t('terminal.askAboutError') : t('terminal.sendResult')}
                </button>
            </div>
        );
    }
    // A shell that can't report a command's end still lets the user share what it shows.
    if (status.kind === 'idle' && !tab.integrated && tab.kind === 'user') {
        return (
            <div className="terminal-status" role="status">
                <button type="button" className="terminal-send" onClick={() => sendToGaia(tab.key)}>
                    {t('terminal.sendScreen')}
                </button>
            </div>
        );
    }
    return null;
}

export default function TerminalPanel() {
    const t = useT();
    const available = useTerminalStore((s) => s.available);
    const open = useTerminalStore((s) => s.open);
    const height = useTerminalStore((s) => s.height);
    const tabs = useTerminalStore((s) => s.tabs);
    const activeKey = useTerminalStore((s) => s.activeKey);
    const setHeight = useTerminalStore((s) => s.setHeight);
    const setOpen = useTerminalStore((s) => s.setOpen);
    const setActive = useTerminalStore((s) => s.setActive);
    const screenRef = useRef<HTMLDivElement>(null);
    const [dragHeight, setDragHeight] = useState<number | null>(null);

    const shown = available && open && tabs.length > 0;

    useEffect(() => {
        if (!shown || !activeKey || !screenRef.current) return undefined;
        const el = screenRef.current;
        attach(activeKey, el);
        const observer = new ResizeObserver(() => refit(activeKey));
        observer.observe(el);
        return () => observer.disconnect();
    }, [shown, activeKey]);

    const startDrag = useCallback((e: PointerEvent<HTMLDivElement>) => {
        if (e.button !== 0) return;
        e.preventDefault();
        const startY = e.clientY;
        const target = e.currentTarget;
        target.setPointerCapture?.(e.pointerId);
        let latest = height;
        const move = (ev: globalThis.PointerEvent) => {
            latest = clampTerminalHeight(height + (startY - ev.clientY));
            setDragHeight(latest);
        };
        const up = () => {
            target.removeEventListener('pointermove', move);
            target.removeEventListener('pointerup', up);
            target.removeEventListener('pointercancel', up);
            setDragHeight(null);
            setHeight(latest);
        };
        target.addEventListener('pointermove', move);
        target.addEventListener('pointerup', up);
        target.addEventListener('pointercancel', up);
    }, [height, setHeight]);

    const onSeparatorKey = useCallback((e: KeyboardEvent<HTMLDivElement>) => {
        const next = {
            ArrowUp: height + KEY_STEP,
            ArrowDown: height - KEY_STEP,
            Home: TERMINAL_MIN_HEIGHT,
            End: TERMINAL_MAX_HEIGHT,
        }[e.key];
        if (next === undefined) return;
        e.preventDefault();
        setHeight(next);
    }, [height, setHeight]);

    if (!shown) return null;

    const active = tabs.find((tab) => tab.key === activeKey);
    const current = dragHeight ?? height;
    const tabName = (tab: TerminalTab) => {
        const shell = tab.shellName || t('terminal.label');
        // Each kind is numbered on its own, and only once there are two of it.
        const same = tabs.filter((other) => other.kind === tab.kind);
        return same.length > 1 ? t('terminal.tabName', { shell, n: String(same.indexOf(tab) + 1) }) : shell;
    };

    return (
        <section className="terminal-panel" style={{ height: current }} aria-label={t('terminal.label')}>
            <div
                className={`terminal-resize${dragHeight != null ? ' is-dragging' : ''}`}
                role="separator"
                aria-orientation="horizontal"
                aria-label={t('terminal.resize')}
                aria-valuemin={TERMINAL_MIN_HEIGHT}
                aria-valuemax={TERMINAL_MAX_HEIGHT}
                aria-valuenow={current}
                tabIndex={0}
                onPointerDown={startDrag}
                onKeyDown={onSeparatorKey}
                onDoubleClick={() => setHeight(TERMINAL_DEFAULT_HEIGHT)}
            />
            <header className="terminal-bar">
                <div className="terminal-tabs" role="tablist" aria-label={t('terminal.tabs')}>
                    {tabs.map((tab, index) => (
                        <div key={tab.key} className={`terminal-tab${tab.key === activeKey ? ' is-active' : ''}`}>
                            <button
                                type="button"
                                role="tab"
                                aria-selected={tab.key === activeKey}
                                className="terminal-tab-name"
                                onClick={() => setActive(tab.key)}
                            >
                                {(tab.status.kind === 'running' || tab.status.kind === 'waiting') && <span className="terminal-dot" aria-hidden="true" />}
                                <bdi>{tab.status.kind === 'starting' ? t('terminal.starting') : tabName(tab)}</bdi>
                            </button>
                            <button
                                type="button"
                                className="terminal-tab-close"
                                onClick={() => closeTab(tab.key)}
                                aria-label={t('terminal.closeTab', { name: tabName(tab) })}
                                title={t('terminal.closeTab', { name: tabName(tab) })}
                            >
                                <X size={12} aria-hidden="true" />
                            </button>
                        </div>
                    ))}
                    <button
                        type="button"
                        className="terminal-bar-btn"
                        onClick={() => openTab()}
                        aria-label={t('terminal.newTab')}
                        title={t('terminal.newTab')}
                    >
                        <Plus size={14} aria-hidden="true" />
                    </button>
                </div>
                <button
                    type="button"
                    className="terminal-bar-btn"
                    onClick={() => setOpen(false)}
                    aria-label={t('terminal.hide')}
                    title={t('terminal.withShortcut', { label: t.bare('terminal.hide') })}
                >
                    <ChevronDown size={14} aria-hidden="true" />
                </button>
            </header>
            {/* A shell's text runs left to right in every language. */}
            <div className="terminal-screen-slot" ref={screenRef} dir="ltr" />
            {active && <Status tab={active} />}
        </section>
    );
}
