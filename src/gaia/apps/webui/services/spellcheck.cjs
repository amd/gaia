// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Keep spell-check from downloading dictionaries.
 *
 * Where Chromium spell-checks with Hunspell (Linux always, Windows for a
 * language the OS can't check), it fetches the dictionary from a Google
 * server. GAIA points that download at a local folder instead, so the app
 * never makes the request. Linux has no OS spell-checker to fall back on, so
 * spell-check is off there. macOS uses its own checker and never downloads.
 */

const path = require("path");
const { pathToFileURL } = require("url");

/** Folder a Hunspell dictionary would be read from: `<lang>-<version>.bdic`. */
function localDictionaryUrl(dictionariesDir) {
  const href = pathToFileURL(path.resolve(dictionariesDir)).href;
  return href.endsWith("/") ? href : `${href}/`;
}

/**
 * Apply the policy to one Electron session. Returns what was done, for logs
 * and tests: "os" (macOS, nothing to change), "local" or "off".
 */
function keepSpellCheckLocal(ses, { platform, dictionariesDir, warn = console.warn }) {
  if (platform === "darwin") return "os";
  ses.setSpellCheckerDictionaryDownloadURL(localDictionaryUrl(dictionariesDir));
  ses.on("spellcheck-dictionary-download-failure", (_event, language) => {
    warn(`[GAIA] Spell-check is off for ${language}: GAIA doesn't download dictionaries.`);
  });
  if (platform === "linux") {
    ses.setSpellCheckerEnabled(false);
    return "off";
  }
  return "local";
}

module.exports = { keepSpellCheckLocal, localDictionaryUrl };
