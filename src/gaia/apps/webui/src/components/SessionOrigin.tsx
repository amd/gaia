// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useChatStore } from '../stores/chatStore';
import { useT } from '../i18n/useT';
import { cleanupAbandonedDraft } from '../utils/sessionCleanup';
import { shownTitle } from '../utils/sessionTitle';
import type { Session } from '../types';

/** "Started by <parent>" in a chat another chat started; the title opens the parent. */
export function SessionOrigin({ session }: { session: Session | undefined }) {
    const t = useT();
    const parentId = session?.parent_session_id;
    const parent = useChatStore((s) => (parentId ? s.sessions.find((x) => x.id === parentId) : undefined));
    if (!session || !parent) return null;
    const open = () => {
        const { currentSessionId, setCurrentSession, setMessages } = useChatStore.getState();
        void cleanupAbandonedDraft(currentSessionId);
        setCurrentSession(parent.id);
        setMessages([]);
    };
    const title = shownTitle(t, parent);
    return (
        <p className="task-origin">
            <span>{t('session.startedBy')}</span>
            <button type="button" className="task-origin-link" onClick={open} title={title} dir="auto">
                <bdi>{title}</bdi>
            </button>
        </p>
    );
}
