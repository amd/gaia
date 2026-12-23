// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What a file is, by its extension: for its icon, its name in words and how a group of them is counted. */

import { AUDIO_EXTENSIONS, VIDEO_EXTENSIONS } from './mediaFiles';

export type FileKind = 'text' | 'image' | 'sheet' | 'slides' | 'word' | 'pdf' | 'code' | 'data' | 'audio' | 'video' | 'archive' | 'file';

const EXTENSIONS: Partial<Record<FileKind, string>> = {
    text: 'md markdown mdx txt',
    image: 'svg png jpg jpeg gif webp bmp tif tiff heic avif ico',
    sheet: 'xlsx xls xlsm ods csv tsv',
    slides: 'pptx ppt odp key',
    word: 'docx doc odt rtf',
    pdf: 'pdf',
    code: 'py js mjs cjs ts tsx jsx html htm css scss c h cc cpp hpp cs go rs java kt swift rb php lua r sh bash ps1 bat cmd sql ipynb vue',
    data: 'json jsonl yaml yml xml toml ini cfg env log db sqlite parquet',
    archive: 'zip tar gz tgz 7z rar',
};

const BY_EXTENSION = new Map<string, FileKind>(
    Object.entries(EXTENSIONS).flatMap(([kind, list]) => list.split(' ').map((ext) => [`.${ext}`, kind as FileKind] as const)),
);

export function fileKind(path: string): FileKind {
    const ext = /\.[^.\\/]+$/.exec(path)?.[0].toLowerCase() ?? '';
    // Audio and video first would claim ".ts" streams; code is what GAIA writes.
    return BY_EXTENSION.get(ext) ?? (AUDIO_EXTENSIONS.has(ext) ? 'audio' : VIDEO_EXTENSIONS.has(ext) ? 'video' : 'file');
}

/** What to call these files together: "images", "documents", or just "files" when they are mixed. */
export function groupNoun(paths: readonly string[]): 'images' | 'documents' | 'files' {
    const kinds = new Set(paths.map(fileKind));
    if (kinds.size === 1 && kinds.has('image')) return 'images';
    return [...kinds].every((k) => k === 'text' || k === 'word' || k === 'pdf') ? 'documents' : 'files';
}
