// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Image creation: the default model, size and steps (`/api/images/settings`). */

import { apiFetch } from './api';
import type { DownloadProgress } from '../types/api.gen';

export interface ImageModel {
    id: string;
    recipe: string | null;
    downloaded: boolean;
    /** A legacy SD model that downloads the first time an image is made. */
    downloads_on_first_use: boolean;
    size_gb: number | null;
    /** A download started from Settings, while it runs or after it failed. */
    download_progress?: DownloadProgress | null;
    default_size: string;
    default_steps: number;
    sizes: string[];
}

export interface ImageSettings {
    model: string;
    /** null: the model's own default. */
    size: string | null;
    steps: number | null;
    max_steps: number;
    models: ImageModel[];
    /** false when the saved model is no longer on this Lemonade. */
    model_available: boolean;
    chat_model: string;
    /** False when Automatic leaves Pictures off for the selected chat model. */
    chat_model_creates_images: boolean;
    /** Pictures are off under Settings › Abilities › Features, whatever the chat model. */
    pictures_turned_off: boolean;
}

export async function getImageSettings(): Promise<ImageSettings> {
    return apiFetch<ImageSettings>('GET', '/images/settings');
}

/** Fields left out keep their value; null size or steps means automatic. */
export async function updateImageSettings(
    data: Partial<Pick<ImageSettings, 'model' | 'size' | 'steps'>>,
): Promise<ImageSettings> {
    return apiFetch<ImageSettings>('PUT', '/images/settings', data);
}
