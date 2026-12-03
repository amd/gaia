// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { Folder, FolderGit2, GitBranch, Plus, X } from 'lucide-react';
import * as gitApi from '../services/gitApi';
import { log } from '../utils/logger';
import type { GitHead } from '../types/git';
import { visibleName } from './CalendarApproval';
import './git/Git.css';
import { useFolderPicker } from '../hooks/useFolderPicker';
import { useSessionEnvironment } from '../hooks/useSessionEnvironment';
import { useChatStore } from '../stores/chatStore';
import { useT } from '../i18n/useT';
import type { StartScreen } from '../types';
import './FolderChip.css';

type WorkingFolder = StartScreen['working_folder'];

const baseName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;

/**
 * The new chat's folders: where GAIA works, and an "Add a folder" button that
 * gives this chat one more, when the agent can be held to it. GAIA's own
 * documents folder is not named, since a user never chose it.
 */
export function FolderChip({ folder, disabled }: { folder: WorkingFolder; disabled?: boolean }) {
    const t = useT();
    const picked = useChatStore((s) => s.draftFolder);
    const setPicked = useChatStore((s) => s.setDraftFolder);
    const { open, picker, error } = useFolderPicker(setPicked);

    const where = folder.gaia_folder
        ? t('folderChip.worksInOwn', { path: folder.path })
        : t('folderChip.worksIn', { path: folder.path });
    const working = !folder.gaia_folder && (
        <span className="new-chat-folder" title={where}>
            <Folder size={13} aria-hidden="true" />
            <span className="new-chat-folder-name" dir="auto">{folder.name}</span>
        </span>
    );

    if (!folder.choosable) {
        return working || (
            <span className="new-chat-folder" title={`${where} ${t('folderChip.ownFixedHint')}`}>
                <Folder size={13} aria-hidden="true" />
                <span className="new-chat-folder-name">{t('folderChip.gaiaFolder')}</span>
            </span>
        );
    }

    const worktree = <WorktreeOption folder={picked ?? (folder.gaia_folder ? null : folder.path)} disabled={disabled} />;
    return (
        <>
            {working}
            {!picked && worktree}
            {picked ? (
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
            ) : (
                <button
                    type="button"
                    className="new-chat-folder is-button"
                    onClick={() => open(folder.path)}
                    disabled={disabled}
                    aria-haspopup="dialog"
                    title={`${where} ${t('folderChip.addHint')}`}
                >
                    <Plus size={13} aria-hidden="true" />
                    <span className="new-chat-folder-name">{t('folderChip.add')}</span>
                </button>
            )}
            {picked && worktree}
            {error && <span className="new-chat-folder-error" role="alert">{error}</span>}
            {picker}
        </>
    );
}

/** A short, unlikely-to-clash branch name the user can replace. */
function suggestBranch(): string {
    return `gaia/${new Date().toISOString().slice(5, 10).replace('-', '')}-${Math.random().toString(36).slice(2, 6)}`;
}

/**
 * When the new chat's folder is a git repository: its branch, and the choice
 * to work on a new branch in a separate worktree, so the chat's changes never
 * touch the checkout the user has open.
 */
function WorktreeOption({ folder, disabled }: { folder: string | null; disabled?: boolean }) {
    const t = useT();
    const worktree = useChatStore((s) => s.draftWorktree);
    const setWorktree = useChatStore((s) => s.setDraftWorktree);
    const [repo, setRepo] = useState<GitHead | null>(null);

    useEffect(() => {
        let live = true;
        setRepo(null);
        if (!folder) return undefined;
        Promise.resolve()
            .then(() => gitApi.inspectFolder(folder))
            .then((res) => { if (live) setRepo(res.repo ?? null); })
            // No branch line is shown; the chat itself still starts in the folder.
            .catch((err) => log.ui.warn(`Could not check whether ${folder} is a git repository`, err));
        return () => { live = false; };
    }, [folder]);

    if (!folder || !repo) return null;
    const on = worktree?.repo === folder;
    return (
        <span className="new-chat-worktree">
            <span className="new-chat-folder" title={t('folderChip.branchTitle', { repo: repo.name })}>
                <GitBranch size={13} aria-hidden="true" />
                <bdi className="new-chat-folder-name" dir="ltr">{visibleName(repo.branch)}</bdi>
            </span>
            <label className="new-chat-worktree" title={t('folderChip.worktreeHint')}>
                <input
                    type="checkbox"
                    checked={on}
                    disabled={disabled}
                    onChange={(e) => setWorktree(e.target.checked ? { repo: folder, branch: suggestBranch() } : null)}
                />
                <FolderGit2 size={13} aria-hidden="true" />
                <span>{t('folderChip.worktree')}</span>
            </label>
            {on && worktree && (
                <input
                    type="text"
                    value={worktree.branch}
                    disabled={disabled}
                    onChange={(e) => setWorktree({ repo: folder, branch: e.target.value })}
                    aria-label={t('folderChip.worktreeBranch')}
                    title={t('folderChip.worktreeBranch')}
                    dir="ltr"
                    spellCheck={false}
                />
            )}
        </span>
    );
}

/** The folder a chat started in, beside the model in its composer; opens the panel where it can be changed. */
export function SessionFolderChip({ sessionId, onOpen }: { sessionId: string; onOpen: () => void }) {
    const t = useT();
    const { env } = useSessionEnvironment(sessionId);
    const folder = env?.folders.find((f) => f.kind === 'folder' && f.source === 'added')
        ?? env?.folders.find((f) => f.source === 'working_folder');
    if (!folder) return null;
    const name = baseName(folder.path);
    return (
        <button
            type="button"
            className="composer-chip folder-chip"
            title={t('folderChip.sessionTitle', { path: folder.path })}
            aria-label={t('folderChip.sessionAria', { name })}
            onClick={onOpen}
        >
            <Folder size={13} aria-hidden="true" />
            <span className="composer-chip-label" dir="auto">{name}</span>
        </button>
    );
}
