// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

"use strict";

const crypto = require("crypto");
const { execFile } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { DatabaseSync } = require("node:sqlite");
const {
  GOOGLE_AUTH_COOKIE_NAMES,
  baseDomainOf,
  isLoopbackCookieDomain,
  isNonAuthCookie,
  normalizeCookieDomain,
} = require("./cookie-sites.cjs");

const CHROME_EPOCH_OFFSET_SEC = 11644473600;
const CHROME_AES_SALT = "saltysalt";
const CHROME_AES_ITERATIONS = 1003;
const CHROME_AES_KEY_LENGTH = 16;
const CHROME_AES_IV = Buffer.alloc(16, 0x20);
const KEYCHAIN_TIMEOUT_MS = 60_000;

const SAMESITE_BY_CODE = new Map([
  [-1, "unspecified"],
  [0, "no_restriction"],
  [1, "lax"],
  [2, "strict"],
]);

const GOOGLE_IMPORT_AUTH_COOKIES = new Set([
  ...GOOGLE_AUTH_COOKIE_NAMES,
  "osid",
  "nid",
  "__secure-1psidts",
  "__secure-3psidts",
  "__secure-1psidcc",
  "__secure-3psidcc",
  "lsid",
  "__host-gaps",
  "account_chooser",
]);

function mapChromeSameSite(val) {
  if (val === null || val === undefined || val === "") return "unspecified";
  return SAMESITE_BY_CODE.get(Number(val)) ?? "unspecified";
}

const MAC_CHROMIUM_BROWSERS = [
  {
    id: "chrome",
    name: "Google Chrome",
    relDir: ["Library", "Application Support", "Google", "Chrome"],
    keychainService: "Chrome Safe Storage",
    keychainAccount: "Chrome",
  },
  {
    id: "dia",
    name: "Dia",
    relDir: ["Library", "Application Support", "Dia", "User Data"],
    keychainService: "Dia Safe Storage",
    keychainAccount: "Dia",
  },
  {
    id: "arc",
    name: "Arc",
    relDir: ["Library", "Application Support", "Arc", "User Data"],
    keychainService: "Arc Safe Storage",
    keychainAccount: "Arc",
  },
  {
    id: "brave",
    name: "Brave",
    relDir: ["Library", "Application Support", "BraveSoftware", "Brave-Browser"],
    keychainService: "Brave Safe Storage",
    keychainAccount: "Brave",
  },
  {
    id: "edge",
    name: "Microsoft Edge",
    relDir: ["Library", "Application Support", "Microsoft Edge"],
    keychainService: "Microsoft Edge Safe Storage",
    keychainAccount: "Microsoft Edge",
  },
];

function chromeUserDataDir(homeDir = os.homedir()) {
  return path.join(homeDir, ...MAC_CHROMIUM_BROWSERS[0].relDir);
}

function browserUserDataDir(browser, homeDir = os.homedir()) {
  return path.join(homeDir, ...browser.relDir);
}

function isChromeProfileDirName(name) {
  return name === "Default" || name.startsWith("Profile ");
}

function readChromeProfileNames(userDataDir) {
  const localStatePath = path.join(userDataDir, "Local State");
  let raw;
  try {
    raw = fs.readFileSync(localStatePath, "utf8");
  } catch (err) {
    if (err.code !== "ENOENT") {
      console.warn(`[chrome-import] Could not read Local State: ${err.message}`);
    }
    return {};
  }
  try {
    const parsed = JSON.parse(raw);
    const infoCache = parsed && parsed.profile && parsed.profile.info_cache;
    return infoCache && typeof infoCache === "object" && !Array.isArray(infoCache) ? infoCache : {};
  } catch (err) {
    console.warn(`[chrome-import] Ignoring unreadable Local State: ${err.message}`);
    return {};
  }
}

function isRegularFile(filePath) {
  try {
    return fs.statSync(filePath).isFile();
  } catch {
    return false;
  }
}

function readProfileEmails(userDataDir, profileDir, cachedInfo) {
  const seen = new Set();
  const emails = [];
  const add = (raw) => {
    if (typeof raw !== "string") return;
    const trimmed = raw.trim();
    if (!trimmed || !trimmed.includes("@")) return;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) return;
    seen.add(key);
    emails.push(trimmed);
  };
  if (cachedInfo && typeof cachedInfo.user_name === "string") {
    add(cachedInfo.user_name);
  }
  const prefsPath = path.join(userDataDir, profileDir, "Preferences");
  try {
    const parsed = JSON.parse(fs.readFileSync(prefsPath, "utf8"));
    if (Array.isArray(parsed && parsed.account_info)) {
      for (const acct of parsed.account_info) {
        if (acct && typeof acct.email === "string") add(acct.email);
      }
    }
  } catch {
    // Missing or unreadable Preferences still leaves Local State metadata intact.
  }
  return emails;
}

function inspectProfileActivity(cookiesPath, nowSec) {
  try {
    return withCopiedCookiesDb(cookiesPath, (db) => {
      const chromeNowUs = BigInt(Math.floor((nowSec + CHROME_EPOCH_OFFSET_SEC) * 1e6));
      const row = db
        .prepare(
          "SELECT SUM(CASE WHEN host_key = 'mail.google.com' THEN 1 ELSE 0 END) AS mail_cnt, COUNT(*) AS live_cnt FROM cookies WHERE expires_utc = 0 OR expires_utc > ?"
        )
        .get(chromeNowUs);
      return {
        liveMailCookies: row ? Number(row.mail_cnt || 0) : 0,
        liveCookies: row ? Number(row.live_cnt || 0) : 0,
      };
    });
  } catch {
    return { liveMailCookies: 0, liveCookies: 0 };
  }
}

function discoverBrowserProfiles({ platform = process.platform, homeDir = os.homedir() } = {}) {
  if (platform !== "darwin") {
    return { supported: false, entries: [] };
  }
  const nowSec = Math.floor(Date.now() / 1000);
  const discovered = [];
  const browserIdsSeen = new Set();

  for (const browser of MAC_CHROMIUM_BROWSERS) {
    const userDataDir = browserUserDataDir(browser, homeDir);
    let dirEntries;
    try {
      dirEntries = fs.readdirSync(userDataDir, { withFileTypes: true });
    } catch (err) {
      if (err.code === "ENOENT" || err.code === "ENOTDIR") continue;
      throw err;
    }

    const infoCache = readChromeProfileNames(userDataDir);
    for (const entry of dirEntries) {
      if (!entry.isDirectory() || !isChromeProfileDirName(entry.name)) continue;
      const cookiesPath = path.join(userDataDir, entry.name, "Cookies");
      if (!isRegularFile(cookiesPath)) continue;
      browserIdsSeen.add(browser.id);
      const cached = infoCache[entry.name];
      const rawName =
        cached && typeof cached.name === "string" && cached.name.trim()
          ? cached.name.trim()
          : entry.name;
      const emails = readProfileEmails(userDataDir, entry.name, cached);
      const activity = inspectProfileActivity(cookiesPath, nowSec);
      const id = browser.id === "chrome" ? entry.name : `${browser.id}:${entry.name}`;
      discovered.push({
        id,
        rawDir: entry.name,
        rawName,
        browser,
        cookiesPath,
        emails,
        liveMailCookies: activity.liveMailCookies,
        liveCookies: activity.liveCookies,
      });
    }
  }

  const multipleBrowsers = browserIdsSeen.size > 1;
  discovered.sort((a, b) => {
    const aMail = a.liveMailCookies > 0 ? 1 : 0;
    const bMail = b.liveMailCookies > 0 ? 1 : 0;
    if (aMail !== bMail) return bMail - aMail;
    const aLive = a.liveCookies > 0 ? 1 : 0;
    const bLive = b.liveCookies > 0 ? 1 : 0;
    if (aLive !== bLive) return bLive - aLive;
    if (a.liveCookies !== b.liveCookies) return b.liveCookies - a.liveCookies;
    const aEmails = a.emails.length > 0 ? 1 : 0;
    const bEmails = b.emails.length > 0 ? 1 : 0;
    if (aEmails !== bEmails) return bEmails - aEmails;
    if (a.rawDir === "Default" && b.rawDir !== "Default") return -1;
    if (b.rawDir === "Default" && a.rawDir !== "Default") return 1;
    return a.id.localeCompare(b.id, undefined, { numeric: true });
  });

  const entries = discovered.map((item) => {
    const displayName = multipleBrowsers ? `${item.browser.name} - ${item.rawName}` : item.rawName;
    const info = {
      dir: item.id,
      name: displayName,
      browserName: item.browser.name,
      keychainService: item.browser.keychainService,
    };
    if (item.emails.length > 0) info.emails = item.emails;
    return {
      info,
      cookiesPath: item.cookiesPath,
      keychainService: item.browser.keychainService,
      keychainAccount: item.browser.keychainAccount,
    };
  });

  return { supported: true, entries };
}

function listChromeProfiles({ platform = process.platform, homeDir = os.homedir() } = {}) {
  const { supported, entries } = discoverBrowserProfiles({ platform, homeDir });
  if (!supported) {
    return { supported: false, profiles: [] };
  }
  return { supported: true, profiles: entries.map((e) => e.info) };
}

function resolveProfileSelection({ platform = process.platform, homeDir = os.homedir(), profileDir } = {}) {
  const { supported, entries } = discoverBrowserProfiles({ platform, homeDir });
  if (!supported) {
    return {
      supported: false,
      profiles: [],
      selectedProfile: null,
      cookiesPath: null,
      keychainService: "Chrome Safe Storage",
      keychainAccount: "Chrome",
    };
  }
  const profiles = entries.map((e) => e.info);
  let chosen;
  if (profileDir !== undefined && profileDir !== null) {
    const normalized = typeof profileDir === "string" && profileDir.startsWith("chrome:")
      ? profileDir.slice("chrome:".length)
      : profileDir;
    chosen = typeof normalized === "string"
      ? entries.find((e) => e.info.dir === normalized || e.info.dir === profileDir)
      : null;
    if (!chosen) {
      throw new Error(`Chrome profile "${String(profileDir)}" was not found.`);
    }
  } else {
    chosen = entries[0] || null;
  }
  return {
    supported: true,
    profiles,
    selectedProfile: chosen ? chosen.info.dir : null,
    cookiesPath: chosen ? chosen.cookiesPath : null,
    keychainService: chosen ? chosen.keychainService : "Chrome Safe Storage",
    keychainAccount: chosen ? chosen.keychainAccount : "Chrome",
  };
}

function withCopiedCookiesDb(cookiesPath, fn) {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-chrome-cookies-"));
  fs.chmodSync(tmpDir, 0o700);
  const copyPath = path.join(tmpDir, "Cookies");
  let db = null;
  let deferredCleanup = false;
  const cleanup = () => {
    try {
      if (db) db.close();
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  };
  try {
    fs.copyFileSync(cookiesPath, copyPath);
    for (const suffix of ["-wal", "-shm"]) {
      try {
        fs.copyFileSync(`${cookiesPath}${suffix}`, path.join(tmpDir, `Cookies${suffix}`));
      } catch (err) {
        if (err.code !== "ENOENT") throw err;
      }
    }
    // readBigInts prevents ERR_OUT_OF_RANGE on 64-bit microsecond expires_utc values.
    db = new DatabaseSync(copyPath, { readOnly: true, readBigInts: true });
    const result = fn(db);
    if (result && typeof result.then === "function") {
      deferredCleanup = true;
      return result.finally(cleanup);
    }
    return result;
  } finally {
    if (!deferredCleanup) cleanup();
  }
}

function chromeExpiresToUnixSec(expiresUtc) {
  const exp = Number(expiresUtc);
  if (!Number.isFinite(exp) || exp <= 0) return null;
  return exp / 1e6 - CHROME_EPOCH_OFFSET_SEC;
}

function activeCookieSite(hostKey, expiresUtc, nowSec) {
  const expiresSec = chromeExpiresToUnixSec(expiresUtc);
  if (expiresSec !== null && expiresSec <= nowSec) return null;
  const domain = normalizeCookieDomain(hostKey);
  if (!domain || isLoopbackCookieDomain(domain)) return null;
  return baseDomainOf(domain) || null;
}

function compareGoogleFirst(a, b) {
  if (a === "google.com") return -1;
  if (b === "google.com") return 1;
  return 0;
}

function isPreservedGoogleAuthCookie(site, name) {
  if (site !== "google.com") return false;
  return GOOGLE_IMPORT_AUTH_COOKIES.has(String(name || "").trim().toLowerCase());
}

function listImportableChromeSites({ platform = process.platform, homeDir = os.homedir(), profileDir } = {}) {
  const { supported, profiles, selectedProfile, cookiesPath } = resolveProfileSelection({
    platform,
    homeDir,
    profileDir,
  });
  if (!supported) {
    return { supported: false, profiles: [], selectedProfile: null, sites: [] };
  }
  if (!cookiesPath) {
    return { supported: true, profiles: [], selectedProfile: null, sites: [] };
  }

  const nowSec = Math.floor(Date.now() / 1000);
  const countsBySite = new Map();

  withCopiedCookiesDb(cookiesPath, (db) => {
    const rows = db.prepare("SELECT host_key, name, expires_utc, is_secure FROM cookies").all();
    for (const row of rows) {
      const site = activeCookieSite(row.host_key, row.expires_utc, nowSec);
      if (!site) continue;
      if (!isPreservedGoogleAuthCookie(site, row.name) && isNonAuthCookie({ name: row.name })) {
        continue;
      }
      countsBySite.set(site, (countsBySite.get(site) || 0) + 1);
    }
  });

  const sites = [];
  for (const [site, cookieCount] of countsBySite.entries()) {
    const isGoogle = site === "google.com";
    sites.push({
      site,
      label: isGoogle ? "Google & Gmail" : site,
      url: isGoogle ? "https://mail.google.com" : `https://${site}`,
      cookieCount,
      isGoogle,
    });
  }

  sites.sort(
    (a, b) => compareGoogleFirst(a.site, b.site) || b.cookieCount - a.cookieCount || a.site.localeCompare(b.site)
  );

  return { supported: true, profiles, selectedProfile, sites };
}

function deriveMacChromeAesKey(password) {
  if (typeof password !== "string" || password.length === 0) {
    throw new Error("Chrome Safe Storage password must be a non-empty string.");
  }
  return crypto.pbkdf2Sync(
    Buffer.from(password, "utf8"),
    CHROME_AES_SALT,
    CHROME_AES_ITERATIONS,
    CHROME_AES_KEY_LENGTH,
    "sha1"
  );
}

function toBuffer(value) {
  if (Buffer.isBuffer(value)) return value;
  if (ArrayBuffer.isView(value)) {
    return Buffer.from(value.buffer, value.byteOffset, value.byteLength);
  }
  if (value instanceof ArrayBuffer) return Buffer.from(value);
  return null;
}

function decryptChromeCookieValue({ encryptedValue, value, hostKey, metaVersion, aesKey }) {
  if (typeof value === "string" && value.length > 0) {
    return value;
  }
  const buf = toBuffer(encryptedValue);
  if (!buf || buf.length < 3 || buf.subarray(0, 3).toString("utf8") !== "v10") {
    return null;
  }
  if (!Buffer.isBuffer(aesKey) || aesKey.length !== CHROME_AES_KEY_LENGTH) {
    throw new Error("Invalid Chrome AES key.");
  }
  const ciphertext = buf.subarray(3);
  if (ciphertext.length === 0 || ciphertext.length % 16 !== 0) {
    return null;
  }
  let plaintext;
  try {
    const decipher = crypto.createDecipheriv("aes-128-cbc", aesKey, CHROME_AES_IV);
    plaintext = Buffer.concat([decipher.update(ciphertext), decipher.final()]);
  } catch {
    return null;
  }
  if (Number(metaVersion) >= 24 && plaintext.length >= 32) {
    const expectedHash = crypto.createHash("sha256").update(String(hostKey || ""), "utf8").digest();
    if (!crypto.timingSafeEqual(plaintext.subarray(0, 32), expectedHash)) {
      return null;
    }
    plaintext = plaintext.subarray(32);
  }
  return plaintext.toString("utf8");
}

function classifyKeychainError(err, stderr) {
  const stderrText = String(stderr || (err && err.stderr) || "");
  const combined = `${stderrText}\n${(err && err.message) || ""}`;
  const code = err && err.code;

  if (
    code === 128 ||
    /user interaction is not allowed|cancel(?:l?ed)?|denied/i.test(combined)
  ) {
    const denied = new Error("macOS Keychain access was cancelled. Nothing was imported.");
    denied.code = "keychain_denied";
    return denied;
  }
  if (code === 44 || /could not be found/i.test(combined)) {
    const missing = new Error("Google Chrome's Keychain entry (Chrome Safe Storage) was not found.");
    missing.code = "keychain_not_found";
    return missing;
  }
  if (err && (err.killed || err.signal === "SIGTERM")) {
    const timedOut = new Error("macOS Keychain access timed out. Nothing was imported.");
    timedOut.code = "keychain_timeout";
    return timedOut;
  }
  const failed = new Error("Could not read Chrome's encryption key from macOS Keychain.");
  failed.code = "keychain_error";
  return failed;
}

function readChromeKeychainPassword({
  execFileImpl = execFile,
  keychainService = "Chrome Safe Storage",
  keychainAccount = "Chrome",
} = {}) {
  return new Promise((resolve, reject) => {
    execFileImpl(
      "/usr/bin/security",
      ["find-generic-password", "-w", "-s", keychainService, "-a", keychainAccount],
      { timeout: KEYCHAIN_TIMEOUT_MS, encoding: "utf8" },
      (err, stdout, stderr) => {
        if (err) {
          reject(classifyKeychainError(err, stderr));
          return;
        }
        const password = String(stdout || "").replace(/\r?\n$/, "");
        if (!password) {
          const emptyErr = new Error(`macOS Keychain returned an empty ${keychainService} password.`);
          emptyErr.code = "keychain_empty";
          reject(emptyErr);
          return;
        }
        resolve(password);
      }
    );
  });
}

function buildElectronCookieDetails(row, decryptedValue, nowSec) {
  const hostKey = String(row.host_key || "");
  const cleanHost = hostKey.replace(/^\.+/, "");
  const name = String(row.name || "");
  const isHostCookie = name.startsWith("__Host-");
  const rawPath = typeof row.path === "string" && row.path.length > 0
    ? (row.path.startsWith("/") ? row.path : `/${row.path}`)
    : "/";
  const cookiePath = isHostCookie ? "/" : rawPath;
  const secure = isHostCookie ? true : Boolean(row.is_secure);
  const url = `${secure ? "https://" : "http://"}${cleanHost}${cookiePath}`;

  /** @type {Electron.CookiesSetDetails} */
  const details = {
    url,
    name,
    value: decryptedValue,
    path: cookiePath,
    secure,
    httpOnly: Boolean(row.is_httponly),
    sameSite: mapChromeSameSite(row.samesite),
  };

  if (!isHostCookie && hostKey.startsWith(".")) {
    details.domain = hostKey;
  }

  const expiresSec = chromeExpiresToUnixSec(row.expires_utc);
  if (expiresSec !== null) {
    const expirationDate = Math.floor(expiresSec);
    if (expirationDate > nowSec) {
      details.expirationDate = expirationDate;
    }
  }

  return details;
}

function readMetaVersion(db) {
  try {
    const row = db.prepare("SELECT value FROM meta WHERE key = 'version'").get();
    return row ? Number(row.value) || 0 : 0;
  } catch {
    return 0;
  }
}

async function importChromeSites({
  session,
  sites,
  profileDir,
  platform = process.platform,
  homeDir = os.homedir(),
  execFileImpl = execFile,
} = {}) {
  if (platform !== "darwin") {
    throw new Error("Chrome login import is only supported on macOS.");
  }
  if (!session || !session.cookies || typeof session.cookies.set !== "function") {
    throw new Error("Browser pane session does not support setting cookies.");
  }
  if (!Array.isArray(sites) || sites.length === 0 || !sites.every((s) => typeof s === "string")) {
    throw new Error("Select at least one site to import from Chrome.");
  }
  const selectedSet = new Set(
    sites.map((s) => baseDomainOf(normalizeCookieDomain(s))).filter(Boolean)
  );
  if (selectedSet.size === 0) {
    throw new Error("Select at least one valid site to import from Chrome.");
  }

  const { cookiesPath, keychainService, keychainAccount } = resolveProfileSelection({ platform, homeDir, profileDir });
  if (!cookiesPath) {
    throw new Error("No browser profile with saved cookies was found on this Mac.");
  }

  const password = await readChromeKeychainPassword({ execFileImpl, keychainService, keychainAccount });
  const aesKey = deriveMacChromeAesKey(password);
  const nowSec = Math.floor(Date.now() / 1000);

  let skippedCookies = 0;
  const cookiesToImport = withCopiedCookiesDb(cookiesPath, (db) => {
    const metaVersion = readMetaVersion(db);
    const rows = db
      .prepare(
        "SELECT host_key, name, value, encrypted_value, path, expires_utc, is_secure, is_httponly, samesite FROM cookies"
      )
      .all();

    const prepared = [];
    for (const row of rows) {
      const site = activeCookieSite(row.host_key, row.expires_utc, nowSec);
      if (!site || !selectedSet.has(site)) continue;

      const decryptedValue = decryptChromeCookieValue({
        encryptedValue: row.encrypted_value,
        value: row.value,
        hostKey: row.host_key,
        metaVersion,
        aesKey,
      });
      if (decryptedValue === null || decryptedValue === "") {
        skippedCookies += 1;
        continue;
      }
      prepared.push({
        site,
        details: buildElectronCookieDetails(row, decryptedValue, nowSec),
      });
    }
    return prepared;
  });

  let importedCookies = 0;
  const importedSiteSet = new Set();

  for (const { site, details } of cookiesToImport) {
    try {
      await session.cookies.set(details);
      importedCookies += 1;
      importedSiteSet.add(site);
    } catch {
      skippedCookies += 1;
    }
  }

  if (typeof session.cookies.flushStore === "function") {
    await session.cookies.flushStore();
  }

  const importedSites = [...importedSiteSet].sort(
    (a, b) => compareGoogleFirst(a, b) || a.localeCompare(b)
  );

  return {
    ok: true,
    importedSites,
    importedCookies,
    skippedCookies,
    hasGoogle: importedSiteSet.has("google.com"),
  };
}

module.exports = {
  CHROME_EPOCH_OFFSET_SEC,
  decryptChromeCookieValue,
  deriveMacChromeAesKey,
  importChromeSites,
  listChromeProfiles,
  listImportableChromeSites,
  mapChromeSameSite,
  readChromeKeychainPassword,
  withCopiedCookiesDb,
};
