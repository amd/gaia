// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import { visibleName } from './CalendarApproval';
import './TurnChanges.css';

interface UndoVersionsProps {
    files: { path: string; turn_start?: 'restore' | 'remove' | null }[];
    text: string;
    originals: string[];
    onChange: (originals: string[]) => void;
}

/** One box per file that also changed mid-turn: ticked, Undo goes back to the original. */
export function UndoVersions({ files, text, originals, onChange }: UndoVersionsProps) {
    const t = useT();
    return (
        <span className="turn-changes-versions">
            {text}
            {files.map(({ path, turn_start }) => (
                <label key={path}>
                    <input
                        type="checkbox"
                        checked={originals.includes(path)}
                        onChange={(event) => onChange(event.currentTarget.checked
                            ? [...originals, path] : originals.filter((p) => p !== path))}
                    />
                    <span>
                        {turn_start === 'remove' ? t('turnChanges.removeNew') : t('turnChanges.restoreOriginal')}
                        <bdi dir="ltr">{visibleName(path)}</bdi>
                    </span>
                </label>
            ))}
        </span>
    );
}
