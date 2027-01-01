// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Files sent with feedback: what is accepted, and how the triage page gets them back.
 *
 * A file's kind is read from its bytes, never taken from its name, and decides how it is
 * served: images with a fixed content type, everything else only as a download. SVG and
 * HTML are never accepted.
 */

export const FILE_LIMITS = {
  /** Files in one report, a screenshot included. */
  count: 4,
  /** Bytes in one file; a D1 row holds at most 2 MB. */
  each: 1_500_000,
  /** Bytes in all of them together. */
  total: 3_000_000,
  name: 200,
} as const;

export const IMAGE_KINDS = ["png", "jpeg", "webp"] as const;
export type FileKind = (typeof IMAGE_KINDS)[number] | "pdf" | "docx" | "pptx" | "xlsx" | "text";

export interface SentFile {
  name: string;
  kind: FileKind;
  data: Uint8Array<ArrayBuffer>;
}

/** The names each kind may go by, the first being the one it is downloaded as. */
const EXTENSIONS: Record<FileKind, readonly string[]> = {
  png: ["png"],
  jpeg: ["jpg", "jpeg"],
  webp: ["webp"],
  pdf: ["pdf"],
  docx: ["docx"],
  pptx: ["pptx"],
  xlsx: ["xlsx"],
  text: ["txt", "md", "log", "csv"],
};

const startsWith = (d: Uint8Array, bytes: number[], at = 0) => bytes.every((b, i) => d[at + i] === b);

function indexOf(d: Uint8Array, ascii: string): number {
  const want = [...ascii].map((c) => c.charCodeAt(0));
  for (let i = d.indexOf(want[0]!); i >= 0 && i + want.length <= d.length; i = d.indexOf(want[0]!, i + 1)) {
    if (startsWith(d, want, i)) return i;
  }
  return -1;
}

/** What *d* is by its bytes, or null for anything not accepted. */
export function fileKind(d: Uint8Array): FileKind | null {
  if (startsWith(d, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return "png";
  if (startsWith(d, [0xff, 0xd8, 0xff])) return "jpeg";
  if (startsWith(d, [0x52, 0x49, 0x46, 0x46]) && startsWith(d, [0x57, 0x45, 0x42, 0x50], 8)) return "webp";
  if (startsWith(d, [0x25, 0x50, 0x44, 0x46, 0x2d])) return "pdf";
  if (startsWith(d, [0x50, 0x4b, 0x03, 0x04])) {
    // A zip keeps its entries' names in the clear. Macros are refused.
    if (indexOf(d, "[Content_Types].xml") < 0 || indexOf(d, "vbaProject.bin") >= 0) return null;
    if (indexOf(d, "word/document.xml") >= 0) return "docx";
    if (indexOf(d, "ppt/presentation.xml") >= 0) return "pptx";
    if (indexOf(d, "xl/workbook.xml") >= 0) return "xlsx";
    return null;
  }
  try {
    const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(d);
    return /[\u0000-\u0008\u000e-\u001a\u001c-\u001f\u007f]/.test(text) ? null : "text";
  } catch {
    return null; // not UTF-8, so not text either
  }
}

function decodeBase64(v: string): Uint8Array<ArrayBuffer> | null {
  if (v.length % 4 || !/^[A-Za-z0-9+/]+={0,2}$/.test(v)) return null;
  const bin = atob(v);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** The files of a submission, checked; throws naming the first thing wrong. */
export function parseFiles(raw: unknown): SentFile[] {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw)) throw new Error("files must be a list.");
  if (raw.length > FILE_LIMITS.count) throw new Error(`At most ${FILE_LIMITS.count} files are accepted.`);
  let total = 0;
  return raw.map((item: unknown, i) => {
    const at = `files[${i}]`;
    if (typeof item !== "object" || item === null || Array.isArray(item)) throw new Error(`${at} must be an object.`);
    const f = item as Record<string, unknown>;
    const unknown = Object.keys(f).filter((k) => k !== "name" && k !== "data");
    if (unknown.length) throw new Error(`Unknown field(s) in ${at}: ${unknown.join(", ")}. Accepted: name, data.`);
    if (typeof f.name !== "string" || typeof f.data !== "string") throw new Error(`${at} needs a name and base64 data.`);
    const name = f.name.trim();
    // Controls, path separators and direction overrides can disguise what a name says.
    if (!name || [...name].length > FILE_LIMITS.name || /[\u0000-\u001f\u007f-\u009f\\/\u200e\u200f\u202a-\u202e\u2066-\u2069]/.test(name)) {
      throw new Error(`${at} has a name that is empty, too long or not a plain file name.`);
    }
    if (f.data.length > Math.ceil(FILE_LIMITS.each / 3) * 4) throw new Error(`${at} is over ${FILE_LIMITS.each} bytes.`);
    const data = decodeBase64(f.data);
    if (!data) throw new Error(`${at} is empty or not valid base64.`);
    if (data.byteLength > FILE_LIMITS.each) throw new Error(`${at} is over ${FILE_LIMITS.each} bytes.`);
    total += data.byteLength;
    if (total > FILE_LIMITS.total) throw new Error(`The files are over ${FILE_LIMITS.total} bytes together.`);
    const kind = fileKind(data);
    const extension = /\.([^.]+)$/.exec(name)?.[1]?.toLowerCase() ?? "";
    if (!kind || !EXTENSIONS[kind].includes(extension)) {
      throw new Error(`${at} is not a file type accepted here, or its content doesn't match its name.`);
    }
    return { name, kind, data };
  });
}

export interface StoredFile {
  id: number;
  feedback_id: number;
  kind: FileKind;
  data: ArrayBuffer | Uint8Array<ArrayBuffer> | number[];
}

export function getFile(db: D1Database, feedbackId: number, id: number): Promise<StoredFile | null> {
  return db.prepare("SELECT id, feedback_id, kind, data FROM feedback_files WHERE id = ? AND feedback_id = ?").bind(id, feedbackId).first<StoredFile>();
}

/** The file for a signed-in maintainer: an image to look at, anything else only to save. The name is ours, not the sender's. */
export function serveFile(f: StoredFile): Response {
  const image = (IMAGE_KINDS as readonly string[]).includes(f.kind);
  const name = `feedback-${f.feedback_id}-${f.id}.${EXTENSIONS[f.kind][0]}`;
  // D1 hands a BLOB back as a list of numbers.
  const data = Array.isArray(f.data) ? new Uint8Array(f.data) : f.data;
  return new Response(data, {
    headers: {
      "content-type": image ? `image/${f.kind}` : "application/octet-stream",
      "content-disposition": `${image ? "inline" : "attachment"}; filename="${name}"`,
      "content-security-policy": "default-src 'none'; sandbox",
      "cross-origin-resource-policy": "same-origin",
      "x-content-type-options": "nosniff",
      "cache-control": "no-store",
    },
  });
}
