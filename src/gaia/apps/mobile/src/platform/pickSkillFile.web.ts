// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { GaiaUploadUnsupportedError } from '@/api/errors';
import type { SkillFile } from '@/api/skills';

/** The web build is a preview: its transport has no file on disk to send. */
export async function pickSkillFile(): Promise<SkillFile | null> {
    throw new GaiaUploadUnsupportedError();
}
