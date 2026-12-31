// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { File, Paths } from 'expo-file-system';

import type { SkillFile } from '@/api/skills';

// Both platforms' own wording. The error code comes from a class name, which Android release builds may rename.
const CANCELLED = /cancelled by the user/i;

/** The options form of this call reports every failure as cancelled; this one rejects with the real error. */
async function pickFile(): Promise<File | null> {
    try {
        // Any type: Android's file providers often call a zip plain bytes, and the PC checks the file.
        return (await File.pickFileAsync(undefined, '*/*')) as File;
    } catch (err) {
        if (err instanceof Error && CANCELLED.test(err.message)) return null;
        throw err;
    }
}

/** Asks for one .zip with the phone's own file picker; null when the person closes it. */
export async function pickSkillFile(): Promise<SkillFile | null> {
    const file = await pickFile();
    if (!file) return null;
    const name = /\.zip$/i.test(file.name) ? file.name : 'skill.zip';
    if (file.uri.startsWith('file://')) return { uri: file.uri, name };
    // Android answers with a content:// address, and the PC's transport sends only files on disk.
    const copy = new File(Paths.cache, 'skill.zip');
    await file.copy(copy, { overwrite: true });
    return { uri: copy.uri, name };
}
