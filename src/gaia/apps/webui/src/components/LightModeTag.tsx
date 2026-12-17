// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import './setup/setup.css';

/** The tag on a model gaiacpp runs in light mode; its title says what that withholds. */
export function LightModeTag({ show = true }: { show?: boolean }) {
    const t = useT();
    if (!show) return null;
    return <span className="mc-chip is-light-mode" title={t('modelStatus.lightModeNote')}>{t('modelStatus.lightMode')}</span>;
}
