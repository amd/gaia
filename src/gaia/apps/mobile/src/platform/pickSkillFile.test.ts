// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { File } from 'expo-file-system';
import { Platform } from 'react-native';

import { pickSkillFile } from './pickSkillFile';

jest.mock('expo-file-system', () => {
    class MockFile {
        static pickFileAsync = jest.fn();
        copy = jest.fn(() => Promise.resolve());
        uri: string;
        constructor(...parts: string[]) {
            this.uri = parts.join('/');
        }
        get name() {
            return this.uri.split('/').pop()!;
        }
    }
    return { File: MockFile, Paths: { cache: 'file:///cache' } };
});

const pick = File.pickFileAsync as jest.Mock;
const at = (uri: string) => new (File as unknown as new (uri: string) => File)(uri);

(Platform.OS === 'web' ? describe.skip : describe)('pickSkillFile', () => {
    it.each(['The file picker was cancelled by the user', 'File picking was cancelled by the user'])('answers null when the person closes the picker (%s)', async (message) => {
        pick.mockRejectedValue(new Error(message));
        expect(await pickSkillFile()).toBeNull();
    });

    it('shows a picker that failed as an error, not as closed', async () => {
        pick.mockRejectedValue(new Error('No file picker on this phone'));
        await expect(pickSkillFile()).rejects.toThrow('No file picker on this phone');
        // The options form would answer "cancelled" to this.
        expect(pick).toHaveBeenLastCalledWith(undefined, '*/*');
    });

    it('sends a file on disk as it is, and copies a content:// one onto disk first', async () => {
        pick.mockResolvedValue(at('file:///tmp/acme-tracker.zip'));
        expect(await pickSkillFile()).toEqual({ uri: 'file:///tmp/acme-tracker.zip', name: 'acme-tracker.zip' });

        const shared = at('content://provider/document/12');
        pick.mockResolvedValue(shared);
        expect(await pickSkillFile()).toEqual({ uri: 'file:///cache/skill.zip', name: 'skill.zip' });
        expect(shared.copy).toHaveBeenCalledWith(expect.objectContaining({ uri: 'file:///cache/skill.zip' }), { overwrite: true });
    });
});
