// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Check } from 'lucide-react';
import { useT } from '../../i18n/useT';

/** The avatar colours, as a radio group. */
export function ColorPicker({ colors, value, onChange }: { colors: string[]; value: string; onChange: (color: string) => void }) {
    const t = useT();
    return (
        <div className="acct-colors" role="radiogroup" aria-label={t('accounts.settings.color')}>
            {colors.map((color) => {
                const on = color.toLowerCase() === value.toLowerCase();
                return (
                    <button
                        key={color}
                        type="button"
                        role="radio"
                        aria-checked={on}
                        aria-label={t('accounts.settings.colorOption', { color })}
                        className={`acct-color${on ? ' is-on' : ''}`}
                        style={{ background: color }}
                        onClick={() => onChange(color)}
                    >
                        {on && <Check size={13} aria-hidden="true" />}
                    </button>
                );
            })}
        </div>
    );
}
