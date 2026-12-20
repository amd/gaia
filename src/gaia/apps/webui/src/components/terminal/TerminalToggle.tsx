// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect } from 'react';
import { SquareTerminal } from 'lucide-react';
import { useT } from '../../i18n/useT';
import { useTerminalStore } from '../../stores/terminalStore';
import { toggleTerminal } from '../../terminal/terminalActions';
import './TerminalPanel.css';

/** Ctrl+` shows or hides the terminal, wherever the keyboard is. */
export function useTerminalShortcut() {
    const available = useTerminalStore((s) => s.available);
    useEffect(() => {
        if (!available) return undefined;
        const onKey = (e: KeyboardEvent) => {
            if (!e.ctrlKey || e.altKey || e.metaKey || e.key !== '`') return;
            e.preventDefault();
            toggleTerminal();
        };
        window.addEventListener('keydown', onKey, true);
        return () => window.removeEventListener('keydown', onKey, true);
    }, [available]);
}

/** The chat header's button that shows or hides the terminal. Desktop app only. */
export function TerminalToggle() {
    const t = useT();
    const available = useTerminalStore((s) => s.available);
    const open = useTerminalStore((s) => s.open);
    const running = useTerminalStore((s) => s.tabs.some((tab) => tab.status.kind === 'running' || tab.status.kind === 'waiting'));
    if (!available) return null;
    const label = t.bare(open ? 'terminal.hide' : running ? 'terminal.showRunning' : 'terminal.show');
    return (
        <button
            type="button"
            className={`btn-icon-sm terminal-toggle${open ? ' active' : ''}${running ? ' is-running' : ''}`}
            onClick={toggleTerminal}
            aria-label={label}
            aria-pressed={open}
            title={t('terminal.withShortcut', { label })}
        >
            <SquareTerminal size={15} aria-hidden="true" />
        </button>
    );
}
