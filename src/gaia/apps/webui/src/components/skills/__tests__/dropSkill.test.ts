// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/skillsApi';
import { takeDroppedSkills, useSkillDialogStore } from '../../../stores/skillDialogStore';
import { FolderTooBigError, MAX_FOLDER_FILES, zipFolder } from '../../../utils/storedZip';

vi.mock('../../../services/skillsApi');

const file = (name: string) => new File(['x'], name);
const drop = (files: File[], folder?: FileSystemEntry): DataTransfer => ({
    files,
    items: folder ? [{ kind: 'file', webkitGetAsEntry: () => folder }] : files.map(() => ({ kind: 'file', webkitGetAsEntry: () => null })),
} as unknown as DataTransfer);
const folderOf = (name: string, files: File[]): FileSystemEntry => {
    const entries = files.map((f) => ({ name: f.name, isFile: true, isDirectory: false, file: (ok: (f: File) => void) => ok(f) }));
    let read = false;
    return {
        name, isFile: false, isDirectory: true,
        createReader: () => ({ readEntries: (ok: (e: unknown[]) => void) => { ok(read ? [] : entries); read = true; } }),
    } as unknown as FileSystemEntry;
};

beforeEach(() => {
    vi.clearAllMocks();
    useSkillDialogStore.setState({ view: null, waiting: [], filesOn: true, revision: 0 });
});

describe('dropping a skill', () => {
    it('opens a dropped zip as a skill and hands back the other files', () => {
        const rest = takeDroppedSkills(drop([file('tracker.zip'), file('notes.pdf')]));
        expect(rest.map((f) => f.name)).toEqual(['notes.pdf']);
        expect(useSkillDialogStore.getState().view).toMatchObject({ kind: 'add' });
    });

    it.each([[false], [null]])('leaves a zip alone while adding from a file is %s', (filesOn) => {
        useSkillDialogStore.setState({ filesOn });
        expect(takeDroppedSkills(drop([file('tracker.zip')]))).toHaveLength(1);
        expect(useSkillDialogStore.getState().view).toBeNull();
    });

    it('zips a dropped folder and reviews it', async () => {
        const rest = takeDroppedSkills(drop([file('tracker')], folderOf('tracker', [file('SKILL.md')])));
        expect(rest).toEqual([]);
        await vi.waitFor(() => expect(useSkillDialogStore.getState().view).toMatchObject({ kind: 'add', file: { name: 'tracker.zip' } }));
    });

    it('shows several skills one after another', () => {
        const { addFiles, close } = useSkillDialogStore.getState();
        addFiles([file('a.zip'), file('b.zip')]);
        close();
        expect(useSkillDialogStore.getState().view).toMatchObject({ kind: 'add', file: { name: 'b.zip' } });
        close();
        expect(useSkillDialogStore.getState().view).toBeNull();
    });

    it('keeps the setting unknown, so off, when it cannot be read', async () => {
        useSkillDialogStore.setState({ filesOn: null });
        vi.mocked(api.getSkillFiles).mockRejectedValue(new Error('down'));
        await useSkillDialogStore.getState().readFilesOn();
        expect(useSkillDialogStore.getState().filesOn).toBeNull();
    });
});

describe('zipFolder', () => {
    it('writes one stored entry per file, whatever the names', async () => {
        const zip = await zipFolder('tracker', [
            { path: 'tracker/SKILL.md', file: new File(['hello'], 'SKILL.md') },
            { path: 'tracker/قراءة.txt', file: new File([''], 'x') },
        ]);
        const bytes = new Uint8Array(await zip.arrayBuffer());
        const view = new DataView(bytes.buffer);
        const end = bytes.length - 22;
        expect(view.getUint32(end, true)).toBe(0x06054b50);
        expect(view.getUint16(end + 10, true)).toBe(2);
        expect(view.getUint32(view.getUint32(end + 16, true), true)).toBe(0x02014b50);
        // CRC-32 of "hello".
        expect(view.getUint32(14, true)).toBe(0x3610a686);
    });

    it('refuses a folder with more files than a skill has', async () => {
        const many = Array.from({ length: MAX_FOLDER_FILES + 1 }, (_, i) => ({ path: `a/${i}`, file: file(`${i}`) }));
        await expect(zipFolder('a', many)).rejects.toBeInstanceOf(FolderTooBigError);
    });
});
