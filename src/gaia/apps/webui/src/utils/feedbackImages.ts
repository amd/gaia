// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Turn a photo or screenshot into a JPEG small enough to send. */

/** Four images of this size fit in one report. */
export const IMAGE_BYTES = 700_000;
const MAX_EDGE = 2000;

/** How many bytes a base64 data URL holds. */
export function dataUrlBytes(url: string): number {
    const data = url.slice(url.indexOf(',') + 1);
    return Math.floor(data.length * 3 / 4) - (data.endsWith('==') ? 2 : data.endsWith('=') ? 1 : 0);
}

/** Redrawn, so where a photo was taken and its other hidden data stay behind. */
export async function encodeJpeg(file: Blob): Promise<string> {
    const bitmap = await createImageBitmap(file);
    try {
        let scale = Math.min(1, MAX_EDGE / Math.max(bitmap.width, bitmap.height));
        for (const quality of [0.88, 0.75, 0.6, 0.6, 0.6, 0.6]) {
            const canvas = document.createElement('canvas');
            canvas.width = Math.max(1, Math.round(bitmap.width * scale));
            canvas.height = Math.max(1, Math.round(bitmap.height * scale));
            const ctx = canvas.getContext('2d');
            if (!ctx) throw new Error('This browser has no 2D canvas to redraw the image on.');
            // JPEG has no transparency; unpainted, it would turn black.
            ctx.fillStyle = '#fff';
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
            const url = canvas.toDataURL('image/jpeg', quality);
            if (dataUrlBytes(url) <= IMAGE_BYTES) return url;
            scale *= 0.8;
        }
        throw new Error('The image stays too big however far it is reduced.');
    } finally {
        bitmap.close();
    }
}
