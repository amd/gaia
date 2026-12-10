// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Where images, reading aloud and transcription run (`/api/cloud-media/settings`). */

import { apiFetch } from './api';
import type { CloudMediaSettings, CloudMediaUpdate } from '../types/api.gen';

export type { CloudMediaSettings, CloudModelChoice, FeatureChoice } from '../types/api.gen';

export type CloudFeature = CloudMediaUpdate['feature'];

export async function getCloudMediaSettings(): Promise<CloudMediaSettings> {
    return apiFetch<CloudMediaSettings>('GET', '/cloud-media/settings');
}

/** An empty `value` runs the feature on this PC; fields left out keep their value. */
export async function updateCloudMediaSettings(data: CloudMediaUpdate): Promise<CloudMediaSettings> {
    return apiFetch<CloudMediaSettings>('PUT', '/cloud-media/settings', data);
}
