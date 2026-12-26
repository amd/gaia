// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import { Trash2, Undo2 } from 'lucide-react';
import { useT } from '../i18n/useT';
import './UndoBar.css';

/** Says what was just deleted and offers it back. The Delete button left with its row, so Undo takes focus. */
export function UndoBar({ children, onUndo }: { children: ReactNode; onUndo: () => void }) {
    const t = useT();
    return (
        <div className="undo-bar" role="status">
            <Trash2 size={14} aria-hidden="true" />
            <span>{children}</span>
            <button type="button" className="undo-bar-btn" onClick={onUndo} autoFocus>
                <Undo2 size={12} aria-hidden="true" /> {t('docs.undo')}
            </button>
        </div>
    );
}
