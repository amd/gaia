// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import { useModelStore } from '../stores/modelStore';
import type { ProviderModel } from '../types';
import { ExperimentalTag } from './ExperimentalTag';
import { UntestedBackendTag } from './UntestedBackendTag';
import './setup/setup.css';

export function ProviderModelWarning({ model }: { model: string }) {
    const t = useT();
    const missing = useModelStore((s) => s.providerReplies.get(model)?.missing);
    return missing ? <span className="mc-chip is-untested">{t('modelMenu.providerUnavailable')}</span> : null;
}

/**
 * Setup's Verified / Untested tag; Experimental in place of Verified for a model that may crash.
 * On an untested backend, Untested backend replaces a plain Untested, which would say the same thing.
 */
export function SupportTag({ support, experimental = false, backendUntested = false }: {
    support: ProviderModel['support'];
    experimental?: boolean;
    backendUntested?: boolean;
}) {
    const t = useT();
    const backend = <UntestedBackendTag show={backendUntested} />;
    if (experimental) return <><ExperimentalTag />{backend}</>;
    if (support === 'verified') return <><span className="mc-chip is-verified">{t('setup.label.verified')}</span>{backend}</>;
    if (support === 'untested' && !backendUntested) return <span className="mc-chip is-untested">{t('setup.label.untested')}</span>;
    return backend;
}
