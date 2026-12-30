// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import { useWorkStore } from '../stores/workStore';
import { useQuickLine } from './quickLine';

/** A save can fail after My work has closed. Its task may be private, so it is not named out here. */
export function UnsavedNotice() {
    const t = useT();
    const closed = useWorkStore(s => !s.request && !s.unavailable);
    const tasks = useWorkStore(s => s.desk?.tasks);
    const unsaved = useQuickLine(s => s.unsaved);
    if (!closed || !unsaved.some(item => !item.task || !tasks?.some(task => task.id === item.id))) return null;
    return <div className="app-notice is-warning" role="alert">
        <span>{t('work.task.unsavedAway')}</span>
        <button type="button" className="link-btn" onClick={() => useWorkStore.getState().open({ tab: 'tasks' })}>{t('work.task.showUnsaved')}</button>
    </div>;
}
