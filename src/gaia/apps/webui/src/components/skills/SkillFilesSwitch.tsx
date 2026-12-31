// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { useT } from '../../i18n/useT';
import { useSkillDialogStore } from '../../stores/skillDialogStore';
import { requestErrorText } from '../../utils/requestErrors';

/** Turns adding a skill from a file on or off; off, a dropped zip is an ordinary file again. */
export function SkillFilesSwitch() {
    const t = useT();
    const on = useSkillDialogStore((s) => s.filesOn);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    if (on === null) return null;
    const toggle = async () => {
        if (saving) return;
        setSaving(true);
        setError(null);
        try {
            await useSkillDialogStore.getState().setFilesOn(!on);
        } catch (err) {
            setError(requestErrorText(err, t));
        } finally {
            setSaving(false);
        }
    };
    return (
        <div className="skill-files-switch">
            <div className="skill-line">
                <span id="skill-files-title" className="settings-label">{t('skill.files.title')}</span>
                <label className="toggle-switch">
                    <input
                        type="checkbox" role="switch" checked={on} aria-labelledby="skill-files-title" aria-describedby="skill-files-hint"
                        onChange={() => void toggle()} aria-busy={saving}
                    />
                    <span className="toggle-track" />
                </label>
            </div>
            <p className="settings-hint" id="skill-files-hint">{t('skill.files.hint')}</p>
            {error && <p className="settings-error" role="alert"><bdi>{error}</bdi></p>}
        </div>
    );
}
