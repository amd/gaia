// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import { Folder, X } from 'lucide-react';
import type { AddItem } from './AddMenu';
import { useFolderPicker } from '../hooks/useFolderPicker';
import { useSessionEnvironment } from '../hooks/useSessionEnvironment';
import { useChatStore } from '../stores/chatStore';
import { useT } from '../i18n/useT';
import type { StartScreen } from '../types';
import './FolderChip.css';

type WorkingFolder = StartScreen['working_folder'];

const baseName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;

/**
 * The new chat's folders: where GAIA works, the one this chat was given, and the
 * plus menu's row that gives it one, when the agent can be held to it. GAIA's own
 * documents folder is not named, since a user never chose it.
 */
export function useDraftFolder(folder: WorkingFolder | undefined, disabled?: boolean): {
    item: AddItem | null;
    chips: ReactNode;
    /** The picker's popup, which outlives the menu that opened it. */
    picker: ReactNode;
    error: string | null;
} {
    const t = useT();
    const picked = useChatStore((s) => s.draftFolder);
    const setPicked = useChatStore((s) => s.setDraftFolder);
    const { open, picker, error } = useFolderPicker(setPicked);
    if (!folder) return { item: null, chips: null, picker, error };

    const where = folder.gaia_folder
        ? t('folderChip.worksInOwn', { path: folder.path })
        : t('folderChip.worksIn', { path: folder.path });
    const working = !folder.gaia_folder ? (
        <span className="new-chat-folder" title={where}>
            <Folder size={13} aria-hidden="true" />
            <span className="new-chat-folder-name" dir="auto">{folder.name}</span>
        </span>
    ) : !folder.choosable ? (
        <span className="new-chat-folder" title={`${where} ${t('folderChip.ownFixedHint')}`}>
            <Folder size={13} aria-hidden="true" />
            <span className="new-chat-folder-name">{t('folderChip.gaiaFolder')}</span>
        </span>
    ) : null;
    const given = folder.choosable && picked && (
        <span className="new-chat-folder is-on" title={t('folderChip.picked', { path: picked })}>
            <Folder size={13} aria-hidden="true" />
            <span className="new-chat-folder-name" dir="auto">{baseName(picked)}</span>
            <button
                type="button"
                className="new-chat-folder-clear"
                onClick={() => setPicked(null)}
                disabled={disabled}
                aria-label={t('folderChip.remove', { name: baseName(picked) })}
                title={t('folderChip.remove', { name: baseName(picked) })}
            >
                <X size={12} aria-hidden="true" />
            </button>
        </span>
    );
    return {
        item: folder.choosable && !picked ? {
            key: 'folder', Icon: Folder, label: t('folderChip.add'), note: t('folderChip.addHint'),
            title: `${where} ${t('folderChip.addHint')}`, disabled, leaves: true, onPick: () => open(folder.path),
        } : null,
        chips: <>{working}{given}</>,
        picker,
        error,
    };
}

/** The folders the user gave a chat, beside the plus menu in its composer; opens the panel where they can be changed. */
export function SessionFolderChip({ sessionId, onOpen }: { sessionId: string; onOpen: () => void }) {
    const t = useT();
    const { env } = useSessionEnvironment(sessionId);
    const added = env?.folders.filter((f) => f.source === 'added' && f.kind === 'folder') ?? [];
    const working = env?.folders.filter((f) => f.source === 'working_folder') ?? [];
    const [folder, ...others] = [...added, ...working];
    if (!folder) return null;
    const name = baseName(folder.path);
    const describe = (f: typeof folder) =>
        t(f.source === 'added' ? 'folderChip.picked' : 'folderChip.worksIn', { path: f.path });
    return (
        <button
            type="button"
            className="composer-chip folder-chip"
            title={[folder, ...others].map(describe).join('\n')}
            aria-label={t('folderChip.show', { name: [folder, ...others].map((f) => baseName(f.path)).join(', ') })}
            onClick={onOpen}
        >
            <Folder size={13} aria-hidden="true" />
            <span className="composer-chip-label" dir="auto">{name}</span>
            {others.length > 0 && <bdi dir="ltr">+{others.length}</bdi>}
        </button>
    );
}
