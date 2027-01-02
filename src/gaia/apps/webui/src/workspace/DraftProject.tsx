// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { FolderOpen, X } from 'lucide-react';
import { useT } from '../i18n/useT';
import { useWorkStore } from '../stores/workStore';
import { unlinkDraftProject } from './projectLink';

export function DraftProject() {
    const t = useT();
    const project = useWorkStore((s) => s.draftProject ? s.desk?.projects.find((p) => p.id === s.draftProject) : null);
    if (!project) return null;
    return (
        <button type="button" className="day-link" title={t('work.unlink')}
            aria-label={t('work.unlink') + ' · ' + project.name} onClick={unlinkDraftProject}>
            <FolderOpen size={15} /><bdi>{project.name}</bdi><X size={13} />
        </button>
    );
}
