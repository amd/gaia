// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A dropped folder as one uncompressed zip: a browser can hand a server files,
 * never a folder. Written by hand so the app needs no zip library for it.
 */

export interface FolderFile { path: string; file: File }

/** More than any skill holds; past it the drop is something else, like a whole drive. */
export const MAX_FOLDER_FILES = 2000;
export const MAX_FOLDER_BYTES = 60 * 1024 * 1024;

export class FolderTooBigError extends Error {}

let table: Uint32Array | null = null;

function crc32(data: Uint8Array): number {
    if (!table) {
        table = new Uint32Array(256);
        for (let n = 0; n < 256; n++) {
            let c = n;
            for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
            table[n] = c;
        }
    }
    let crc = 0xffffffff;
    for (const byte of data) crc = table[(crc ^ byte) & 0xff] ^ (crc >>> 8);
    return (crc ^ 0xffffffff) >>> 0;
}

/** The fields a file's local and central records share, from "version needed" on. */
function shared(crc: number, size: number, nameLength: number): Uint8Array {
    const view = new DataView(new ArrayBuffer(26));
    view.setUint16(0, 20, true);
    view.setUint16(2, 0x0800, true); // names are UTF-8
    view.setUint16(8, 0x21, true); // 1980-01-01, so the same folder makes the same zip
    view.setUint32(10, crc, true);
    view.setUint32(14, size, true);
    view.setUint32(18, size, true);
    view.setUint16(22, nameLength, true);
    return new Uint8Array(view.buffer);
}

function signature(value: number, more = 0): Uint8Array {
    const view = new DataView(new ArrayBuffer(4 + more));
    view.setUint32(0, value, true);
    if (more) view.setUint16(4, 20, true);
    return new Uint8Array(view.buffer);
}

export async function zipFolder(name: string, files: FolderFile[]): Promise<File> {
    if (files.length > MAX_FOLDER_FILES || files.reduce((n, f) => n + f.file.size, 0) > MAX_FOLDER_BYTES) {
        throw new FolderTooBigError(name);
    }
    const parts: Uint8Array[] = [];
    const central: Uint8Array[] = [];
    let offset = 0;
    const push = (list: Uint8Array[], ...chunks: Uint8Array[]) => {
        list.push(...chunks);
        return chunks.reduce((n, c) => n + c.length, 0);
    };
    for (const { path, file } of [...files].sort((a, b) => (a.path < b.path ? -1 : 1))) {
        const data = new Uint8Array(await file.arrayBuffer());
        const label = new TextEncoder().encode(path);
        const fields = shared(crc32(data), data.length, label.length);
        const tail = new DataView(new ArrayBuffer(14));
        tail.setUint32(10, offset, true);
        push(central, signature(0x02014b50, 2), fields, new Uint8Array(tail.buffer), label);
        offset += push(parts, signature(0x04034b50), fields, label, data);
    }
    const size = central.reduce((n, c) => n + c.length, 0);
    const end = new DataView(new ArrayBuffer(22));
    end.setUint32(0, 0x06054b50, true);
    end.setUint16(8, files.length, true);
    end.setUint16(10, files.length, true);
    end.setUint32(12, size, true);
    end.setUint32(16, offset, true);
    return new File([...parts, ...central, new Uint8Array(end.buffer)] as BlobPart[], `${name}.zip`, { type: 'application/zip' });
}

async function walk(entry: FileSystemEntry, prefix: string, out: FolderFile[]): Promise<void> {
    if (out.length > MAX_FOLDER_FILES) throw new FolderTooBigError(prefix);
    const path = prefix ? `${prefix}/${entry.name}` : entry.name;
    if (entry.isFile) {
        const file = await new Promise<File>((ok, no) => (entry as FileSystemFileEntry).file(ok, no));
        out.push({ path, file });
        return;
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    // It answers in batches of up to 100 until it has none left.
    for (;;) {
        const batch = await new Promise<FileSystemEntry[]>((ok, no) => reader.readEntries(ok, no));
        if (batch.length === 0) return;
        for (const child of batch) await walk(child, path, out);
    }
}

/** The folders of a drop. Read them at once: the browser empties the drop when its handler returns. */
export function droppedFolders(data: DataTransfer | null): FileSystemEntry[] {
    return Array.from(data?.items ?? [])
        .map((item) => (item.kind === 'file' ? item.webkitGetAsEntry?.() ?? null : null))
        .filter((e): e is FileSystemEntry => !!e?.isDirectory);
}

export async function zipDroppedFolder(folder: FileSystemEntry): Promise<File> {
    const files: FolderFile[] = [];
    await walk(folder, '', files);
    return zipFolder(folder.name, files);
}

/** A folder chosen with a folder picker, whose files carry their path inside it. */
export async function zipPickedFolder(files: File[]): Promise<File> {
    const name = files[0]?.webkitRelativePath.split('/')[0] || 'skill';
    return zipFolder(name, files.map((file) => ({ path: file.webkitRelativePath || file.name, file })));
}
