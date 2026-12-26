// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Shows page files from this PC in the browser pane, at gaia-page://<id>/<path>.
 * Only the pane's session answers that scheme, so no port is open and no other
 * program can ask. gaiacpp decides which folder a page may use; every request
 * here is held to that folder.
 */

"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");
const { pathToFileURL } = require("url");
const { net, protocol } = require("electron");
const { PAGE_PROTOCOL } = require("./navigation-policy.cjs");

const LIBRARY_HOSTS =
  " https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://unpkg.com https://cdn.tailwindcss.com" +
  " https://fonts.googleapis.com https://fonts.gstatic.com";

/** Call once, before the app is ready: a second call replaces the first. */
function registerPageScheme() {
  const privileges = { standard: true, secure: true, supportFetchAPI: true, stream: true };
  protocol.registerSchemesAsPrivileged([{ scheme: PAGE_PROTOCOL.slice(0, -1), privileges }]);
}

/** A page loads its own files and common libraries. Requests to any other site are blocked. */
function headersFor(folder) {
  return {
    "Content-Security-Policy":
      `default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:${folder.offline ? "" : LIBRARY_HOSTS}; ` +
      "frame-src 'self' data: blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
  };
}

/** The key page addresses are made from, kept in `file`: what a page saves belongs to its address, so that must outlive a restart. */
function loadPageKey(file) {
  try {
    const kept = fs.readFileSync(file);
    if (kept.length === 32) return kept;
    console.error(`[browser-pane] ${file} is damaged, so pages lose what they saved.`);
  } catch (err) {
    if (err.code !== "ENOENT") console.error(`[browser-pane] Can't read ${file}, so pages lose what they saved: ${err.message}`);
  }
  const key = crypto.randomBytes(32);
  try {
    fs.writeFileSync(file, key, { mode: 0o600 });
  } catch (err) {
    console.error(`[browser-pane] Can't write ${file}, so pages lose what they save when GAIA closes: ${err.message}`);
  }
  return key;
}

class PageFiles {
  /** @param {Buffer} key from `loadPageKey`. */
  constructor(key) {
    this.folders = new Map();
    this.key = key;
  }

  /** Answer the scheme for `session`, and for no other. */
  serve(session) {
    session.protocol.handle(PAGE_PROTOCOL.slice(0, -1), (request) => this.answer(request));
  }

  /**
   * The address of `file`, which may use the files in `root`; only itself when `root` is the file.
   * @param {{ root: string, file: string, secrets: { names: string[], extensions: string[] }, offline: boolean }} page
   */
  urlFor({ root, file, secrets, offline }) {
    const folder = { root, dir: path.dirname(file), secrets, offline };
    // `offline` is part of it, so one chat's internet setting never changes another chat's page.
    const id = crypto.createHmac("sha256", this.key).update(JSON.stringify([root, folder.dir, offline])).digest("hex").slice(0, 32);
    this.folders.set(id, folder);
    const inside = root === file ? path.basename(file) : path.relative(root, file);
    return `${PAGE_PROTOCOL}//${id}/${inside.split(path.sep).map(encodeURIComponent).join("/")}`;
  }

  /** The file `parts` name under `base` with links followed, or null when the page may not have it. */
  async find({ root, secrets }, base, parts) {
    try {
      const real = await fs.promises.realpath(path.join(base, ...parts));
      const inside = path.relative(await fs.promises.realpath(root), real);
      const name = path.basename(real).toLowerCase();
      if (path.isAbsolute(inside) || inside.split(path.sep).some((part) => part.startsWith("."))) return null;
      if (secrets.names.includes(name) || secrets.extensions.includes(path.extname(name))) return null;
      return (await fs.promises.stat(real)).isFile() ? real : null;
    } catch (err) {
      if (err.code !== "ENOENT" && err.code !== "ENOTDIR") console.warn(`[browser-pane] A page can't have ${parts.join("/")}: ${err.message}`);
      return null;
    }
  }

  /** @param {Request} request */
  async answer(request) {
    const url = new URL(request.url);
    const folder = this.folders.get(url.host);
    // An empty answer can be framed by the page, so it follows the page's rules too.
    const refuse = (status) => new Response(null, { status, headers: folder ? headersFor(folder) : { "Cache-Control": "no-store" } });
    if (!folder) return refuse(404);
    if (request.method !== "GET" && request.method !== "HEAD") return refuse(405);
    let parts;
    try {
      parts = url.pathname.split("/").filter(Boolean).map(decodeURIComponent);
    } catch {
      return refuse(400);
    }
    // On Windows a backslash climbs folders, and a colon names a drive or a hidden stream.
    if (parts.some((part) => part.startsWith(".") || /[\\/:\0]/.test(part))) return refuse(404);
    if (url.pathname.endsWith("/")) parts.push("index.html");
    const alone = path.dirname(folder.root) === folder.dir && parts.length === 1 && parts[0] === path.basename(folder.root);
    // "/style.css" means the page's own folder when the chat's folder has no such file.
    const file = (await this.find(folder, alone ? folder.dir : folder.root, parts)) || (await this.find(folder, folder.dir, parts));
    if (!file) return refuse(404);
    const { body, headers } = await net.fetch(pathToFileURL(file).href);
    return new Response(body, { headers: { ...Object.fromEntries(headers), ...headersFor(folder) } });
  }
}

module.exports = { PageFiles, loadPageKey, registerPageScheme };
