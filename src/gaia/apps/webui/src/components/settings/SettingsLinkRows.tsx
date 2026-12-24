// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { ChevronRight } from 'lucide-react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useChatStore } from '../../stores/chatStore';
import { useDeviceStore } from '../../stores/deviceStore';
import { log } from '../../utils/logger';
import { isServerDown } from '../../utils/serverDown';
import type { RowNeed, SettingsGroup, SettingsLink } from './settingsGroups';

/** Settings > Models shows GPU memory only where it can be changed, or says why it couldn't be read. */
function useGpuMemoryShown(wanted: boolean): boolean {
    const [shown, setShown] = useState(false);
    useEffect(() => {
        if (!wanted) return undefined;
        let live = true;
        void (async () => {
            try {
                const status = await api.getGpuMemory();
                if (live) setShown(!!status?.applies);
            } catch (err) {
                log.ui.warn('Could not read GPU memory for the Models page', err);
                if (live) setShown(!isServerDown(err instanceof Error ? err.message : String(err)));
            }
        })();
        return () => { live = false; };
    }, [wanted]);
    return shown;
}

/** The rows of a settings group: each opens a section, or one setting in it, with a way back here. */
export function SettingsLinkRows({ group }: { group: SettingsGroup }) {
    const t = useT();
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const fastAgent = useActiveAgentStore((s) => s.current) === 'gaiacpp';
    const devices = useDeviceStore((s) => s.available === true);
    const gpuMemory = useGpuMemoryShown(group.links.some((g) => g.links.some((l) => l.needs === 'gpuMemory')));
    const met: Record<RowNeed, boolean> = { devices, gpuMemory, fullAgent: !fastAgent };
    const visible = (l: SettingsLink) => !l.needs || met[l.needs];

    return (
        <div className="settings-links">
            {group.links.map((g) => (
                <section key={g.title} aria-label={t(g.title)}>
                    <h3 className="settings-links-title">{t(g.title)}</h3>
                    {g.links.filter(visible).map((l) => (
                        <button
                            key={l.label}
                            type="button"
                            className="settings-link-row"
                            data-link={l.label}
                            onClick={() => jumpToSetting({ section: l.section, target: l.target ?? '.settings-pane-title', from: group.shown[0] }, l.provider)}
                        >
                            <span>
                                <span className="settings-link-label">{t(l.label)}</span>
                                {l.hint && <span className="settings-hint settings-link-hint">{t(l.hint)}</span>}
                            </span>
                            <ChevronRight size={16} className="settings-link-chevron" aria-hidden="true" />
                        </button>
                    ))}
                </section>
            ))}
        </div>
    );
}
