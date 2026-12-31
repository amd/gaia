// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The skill dialog: one place to add a dropped skill, set it up and look after it, opened from anywhere. */

import { create } from 'zustand';
import { getSkillFiles, setSkillFiles } from '../services/skillsApi';
import { log } from '../utils/logger';
import { droppedFolders, zipDroppedFolder } from '../utils/storedZip';

export type SkillView =
    | { kind: 'add'; file: File }
    /** A drop that is still being read, or that couldn't be. */
    | { kind: 'reading'; name: string; error?: unknown }
    | { kind: 'setup'; name: string }
    | { kind: 'skill'; name: string };

interface SkillDialogState {
    view: SkillView | null;
    /** Skills dropped beside the one shown, opened in turn. */
    waiting: File[];
    /** Whether adding a skill from a file is on; null until read. */
    filesOn: boolean | null;
    /** Goes up when a skill was added, removed or changed, so lists read again. */
    revision: number;
    open: (view: SkillView) => void;
    close: () => void;
    changed: () => void;
    readFilesOn: () => Promise<void>;
    setFilesOn: (on: boolean) => Promise<void>;
    addFiles: (files: File[]) => void;
    addFolder: (folder: FileSystemEntry) => Promise<void>;
}

export const useSkillDialogStore = create<SkillDialogState>((set, get) => ({
    view: null,
    waiting: [],
    filesOn: null,
    revision: 0,
    open: (view) => set({ view }),
    close: () => set(({ waiting: [next, ...rest] }) => ({ view: next ? { kind: 'add', file: next } : null, waiting: rest })),
    changed: () => set((s) => ({ revision: s.revision + 1 })),
    readFilesOn: async () => {
        try {
            set({ filesOn: (await getSkillFiles()).enabled });
        } catch (err) {
            log.ui.warn('Could not read whether skills can be added from a file', err);
        }
    },
    setFilesOn: async (on) => set({ filesOn: (await setSkillFiles(on)).enabled }),
    addFiles: (files) => {
        const [first, ...rest] = files;
        if (!first) return;
        if (get().view) set((s) => ({ waiting: [...s.waiting, ...files] }));
        else set({ view: { kind: 'add', file: first }, waiting: rest });
    },
    addFolder: async (folder) => {
        set({ view: { kind: 'reading', name: folder.name } });
        try {
            const file = await zipDroppedFolder(folder);
            if (get().view?.kind === 'reading') set({ view: { kind: 'add', file } });
        } catch (error) {
            log.ui.warn(`Could not read the dropped folder ${folder.name}`, error);
            if (get().view?.kind === 'reading') set({ view: { kind: 'reading', name: folder.name, error } });
        }
    },
}));

/** A file GAIA reads as a skill when it is dropped. */
export const isSkillFile = (file: File) => /\.(zip|skill)$/i.test(file.name);

/**
 * Take the skills out of a drop and open them; returns the other files. With
 * adding from a file turned off, everything is returned as it came.
 */
export function takeDroppedSkills(data: DataTransfer): File[] {
    const files = Array.from(data.files);
    const { filesOn, addFiles, addFolder } = useSkillDialogStore.getState();
    if (!filesOn) return files;
    const folder = droppedFolders(data)[0];
    if (folder) {
        void addFolder(folder);
        return files.filter((f) => f.name !== folder.name);
    }
    const skills = files.filter(isSkillFile);
    addFiles(skills);
    return files.filter((f) => !isSkillFile(f));
}
