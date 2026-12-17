// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

const crypto = require("crypto");
const childProcess = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { EventEmitter } = require("events");
const { DatabaseSync } = require("node:sqlite");
const { BrowserWindow, ipcMain } = require("electron");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const {
  CHROME_EPOCH_OFFSET_SEC,
  countImportableHistory,
  decryptChromeCookieValue,
  deriveMacChromeAesKey,
  importChromeSites,
  isSensitiveHistoryUrl,
  listChromeProfiles,
  listImportableChromeSites,
  mapChromeSameSite,
  readChromeKeychainPassword,
  readImportableHistory,
  withCopiedCookiesDb,
  withCopiedSqliteDb,
} = require(path.join(WEBUI, "services/browser-pane/chrome-cookie-import.cjs"));
const { PaneHost } = require(path.join(WEBUI, "services/browser-pane/pane-host.cjs"));
const { isNoiseCookieDomain } = require(path.join(WEBUI, "services/browser-pane/cookie-sites.cjs"));
const {
  CHANNELS,
  createBrowserPaneService,
  fileHistoryStore,
  fileImportStatusStore,
} = require(path.join(WEBUI, "services/browser-pane/ipc.cjs"));

const KEYCHAIN_PASSWORD = "super-secret-chrome-safe-storage-pass";
const AES_IV = Buffer.alloc(16, 0x20);

function chromeTimestampUs(unixSeconds) {
  return BigInt(Math.floor(unixSeconds) + CHROME_EPOCH_OFFSET_SEC) * 1000000n;
}

function encryptV10Cookie({ plaintext, hostKey, metaVersion = 24, password = KEYCHAIN_PASSWORD }) {
  const aesKey = deriveMacChromeAesKey(password);
  const valueBuf = Buffer.from(plaintext, "utf8");
  const payload =
    Number(metaVersion) >= 24
      ? Buffer.concat([crypto.createHash("sha256").update(hostKey, "utf8").digest(), valueBuf])
      : valueBuf;
  const cipher = crypto.createCipheriv("aes-128-cbc", aesKey, AES_IV);
  const ciphertext = Buffer.concat([cipher.update(payload), cipher.final()]);
  return Buffer.concat([Buffer.from("v10", "utf8"), ciphertext]);
}

function insertChromeCookie(db, cookie) {
  const insert = db.prepare(`
    INSERT INTO cookies (
      creation_utc, host_key, top_frame_site_key, name, value, encrypted_value,
      path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires,
      is_persistent, priority, samesite, source_scheme, source_port,
      last_update_utc, source_type, has_cross_site_ancestor
    ) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, 2, 443, ?, 0, 0)
  `);
  const nowUs = chromeTimestampUs(Math.floor(Date.now() / 1000));
  const expiresUs =
    cookie.expiresUtc !== undefined
      ? cookie.expiresUtc
      : chromeTimestampUs(Math.floor(Date.now() / 1000) + 86400 * 30);
  const enc = cookie.encryptedValue !== undefined ? cookie.encryptedValue : Buffer.alloc(0);
  insert.run(
    nowUs,
    cookie.hostKey,
    cookie.name,
    cookie.value || "",
    enc,
    cookie.path !== undefined ? cookie.path : "/",
    expiresUs,
    cookie.isSecure !== undefined ? (cookie.isSecure ? 1 : 0) : 1,
    cookie.isHttpOnly ? 1 : 0,
    nowUs,
    expiresUs === 0n || expiresUs === 0 ? 0 : 1,
    cookie.sameSite !== undefined ? cookie.sameSite : -1,
    nowUs
  );
}

function createChromeCookiesDb(dbPath, { metaVersion = 24, cookies = [], walMode = false } = {}) {
  fs.mkdirSync(path.dirname(dbPath), { recursive: true });
  const db = new DatabaseSync(dbPath);
  if (walMode) {
    db.exec("PRAGMA journal_mode = WAL;");
  }
  db.exec(`
    CREATE TABLE meta(key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR);
    CREATE TABLE cookies(
      creation_utc INTEGER NOT NULL,
      host_key TEXT NOT NULL,
      top_frame_site_key TEXT NOT NULL,
      name TEXT NOT NULL,
      value TEXT NOT NULL,
      encrypted_value BLOB NOT NULL,
      path TEXT NOT NULL,
      expires_utc INTEGER NOT NULL,
      is_secure INTEGER NOT NULL,
      is_httponly INTEGER NOT NULL,
      last_access_utc INTEGER NOT NULL,
      has_expires INTEGER NOT NULL,
      is_persistent INTEGER NOT NULL,
      priority INTEGER NOT NULL,
      samesite INTEGER NOT NULL,
      source_scheme INTEGER NOT NULL,
      source_port INTEGER NOT NULL,
      last_update_utc INTEGER NOT NULL,
      source_type INTEGER NOT NULL,
      has_cross_site_ancestor INTEGER NOT NULL
    );
  `);
  db.prepare("INSERT INTO meta (key, value) VALUES ('version', ?)").run(String(metaVersion));

  for (const c of cookies) {
    insertChromeCookie(db, c);
  }
  return db;
}

function createChromeHistoryDb(dbPath, { urls = [], walMode = false } = {}) {
  fs.mkdirSync(path.dirname(dbPath), { recursive: true });
  const db = new DatabaseSync(dbPath);
  if (walMode) {
    db.exec("PRAGMA journal_mode = WAL;");
  }
  db.exec(`
    CREATE TABLE urls(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      url LONGVARCHAR,
      title LONGVARCHAR,
      visit_count INTEGER DEFAULT 0 NOT NULL,
      typed_count INTEGER DEFAULT 0 NOT NULL,
      last_visit_time INTEGER NOT NULL,
      hidden INTEGER DEFAULT 0 NOT NULL
    );
  `);
  const insert = db.prepare(
    "INSERT INTO urls (url, title, visit_count, typed_count, last_visit_time, hidden) VALUES (?, ?, ?, 0, ?, ?)"
  );
  for (const row of urls) {
    insert.run(
      row.url,
      row.title ?? "",
      row.visitCount ?? 1,
      row.lastVisitTime ?? chromeTimestampUs(1700000000),
      row.hidden ? 1 : 0
    );
  }
  return db;
}

function makeTempHome() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "gaia-chrome-home-"));
}

function chromeDirFor(homeDir) {
  return path.join(homeDir, "Library", "Application Support", "Google", "Chrome");
}

function makeMockSession({ failCookieNames = new Set() } = {}) {
  const ses = new EventEmitter();
  ses.setPermissionRequestHandler = jest.fn();
  ses.setPermissionCheckHandler = jest.fn();
  ses.setDevicePermissionHandler = jest.fn();
  ses.webRequest = { onBeforeRequest: jest.fn() };
  ses.clearStorageData = jest.fn(() => Promise.resolve());
  ses.clearCache = jest.fn(() => Promise.resolve());
  ses.clearAuthCache = jest.fn(() => Promise.resolve());
  const setCalls = [];
  ses.cookies = {
    get: jest.fn(() => Promise.resolve([])),
    set: jest.fn(async (details) => {
      if (failCookieNames.has(details.name)) {
        throw new Error(`Rejected cookie ${details.name}`);
      }
      setCalls.push(details);
    }),
    flushStore: jest.fn(() => Promise.resolve()),
    remove: jest.fn(() => Promise.resolve()),
  };
  return { ses, setCalls };
}

describe("mapChromeSameSite", () => {
  test.each([
    [-1, "unspecified"],
    [-1n, "unspecified"],
    [0, "no_restriction"],
    [0n, "no_restriction"],
    [1, "lax"],
    [1n, "lax"],
    [2, "strict"],
    [2n, "strict"],
    [99, "unspecified"],
    [null, "unspecified"],
    [undefined, "unspecified"],
  ])("maps %p to %s", (input, expected) => {
    expect(mapChromeSameSite(input)).toBe(expected);
  });
});

describe("listChromeProfiles", () => {
  test("returns unsupported on non-macOS platforms", () => {
    const homeDir = makeTempHome();
    try {
      expect(listChromeProfiles({ platform: "linux", homeDir })).toEqual({ supported: false, profiles: [] });
      expect(listChromeProfiles({ platform: "win32", homeDir })).toEqual({ supported: false, profiles: [] });
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("returns empty profiles when Chrome is not installed", () => {
    const homeDir = makeTempHome();
    try {
      expect(listChromeProfiles({ platform: "darwin", homeDir })).toEqual({ supported: true, profiles: [] });
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("scans Default first and reads display names from Local State", () => {
    const homeDir = makeTempHome();
    try {
      const chromeDir = chromeDirFor(homeDir);
      fs.mkdirSync(path.join(chromeDir, "Default"), { recursive: true });
      fs.mkdirSync(path.join(chromeDir, "Profile 2"), { recursive: true });
      fs.mkdirSync(path.join(chromeDir, "Profile 10"), { recursive: true });
      fs.mkdirSync(path.join(chromeDir, "Profile NoCookies"), { recursive: true });
      fs.mkdirSync(path.join(chromeDir, "System Profile"), { recursive: true });

      fs.writeFileSync(path.join(chromeDir, "Default", "Cookies"), "");
      fs.writeFileSync(path.join(chromeDir, "Profile 2", "Cookies"), "");
      fs.writeFileSync(path.join(chromeDir, "Profile 10", "Cookies"), "");
      fs.writeFileSync(path.join(chromeDir, "System Profile", "Cookies"), "");
      fs.writeFileSync(
        path.join(chromeDir, "Local State"),
        JSON.stringify({
          profile: {
            info_cache: {
              "Profile 2": { name: "Work Profile" },
              Default: { name: "Tyler Personal" },
            },
          },
        })
      );

      expect(listChromeProfiles({ platform: "darwin", homeDir })).toEqual({
        supported: true,
        profiles: [
          { dir: "Default", name: "Tyler Personal", browserName: "Google Chrome", keychainService: "Chrome Safe Storage" },
          { dir: "Profile 2", name: "Work Profile", browserName: "Google Chrome", keychainService: "Chrome Safe Storage" },
          { dir: "Profile 10", name: "Profile 10", browserName: "Google Chrome", keychainService: "Chrome Safe Storage" },
        ],
      });
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });
});

describe("listImportableChromeSites", () => {
  test("returns unsupported on non-macOS platforms", () => {
    const homeDir = makeTempHome();
    try {
      expect(listImportableChromeSites({ platform: "linux", homeDir })).toEqual({
        supported: false,
        profiles: [],
        selectedProfile: null,
        sites: [],
      });
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("groups sites, preserves Google auth cookies, pins Google & Gmail first, and never calls Keychain", () => {
    const homeDir = makeTempHome();
    const execFileSpy = jest.spyOn(childProcess, "execFile");
    try {
      const chromeDir = chromeDirFor(homeDir);
      const cookiesPath = path.join(chromeDir, "Default", "Cookies");
      const future = chromeTimestampUs(Math.floor(Date.now() / 1000) + 3600 * 24 * 365);
      const past = chromeTimestampUs(Math.floor(Date.now() / 1000) - 120);

      const googleAuthNames = [
        ["SID", ".google.com"],
        ["HSID", ".google.com"],
        ["SSID", ".google.com"],
        ["APISID", ".google.com"],
        ["SAPISID", ".google.com"],
        ["OSID", "mail.google.com"],
        ["NID", ".google.com"],
        ["__Secure-1PSID", ".google.com"],
        ["__Secure-3PSID", ".google.com"],
        ["__Secure-1PAPISID", ".google.com"],
        ["__Secure-3PAPISID", ".google.com"],
        ["__Secure-1PSIDTS", ".google.com"],
        ["__Secure-3PSIDTS", ".google.com"],
        ["__Secure-1PSIDCC", ".google.com"],
        ["__Secure-3PSIDCC", ".google.com"],
        ["LSID", "accounts.google.com"],
        ["__Host-GAPS", "accounts.google.com"],
        ["ACCOUNT_CHOOSER", "accounts.google.com"],
      ];

      const cookies = [
        ...googleAuthNames.map(([name, hostKey]) => ({
          hostKey,
          name,
          encryptedValue: Buffer.from("unreadable-without-keychain"),
          expiresUtc: future,
        })),
        { hostKey: ".google.com", name: "AEC", expiresUtc: future },
        { hostKey: ".google.com", name: "SOCS", expiresUtc: future },
        { hostKey: ".google.com", name: "OLD_SID", expiresUtc: past },
        { hostKey: ".porkbun.com", name: "pb_sess", expiresUtc: future },
        { hostKey: ".porkbun.com", name: "pb_auth", expiresUtc: future },
        { hostKey: ".porkbun.com", name: "pb_prefs", expiresUtc: 0n },
        { hostKey: ".github.com", name: "user_session", expiresUtc: future },
        { hostKey: ".github.com", name: "_octo", expiresUtc: future },
        { hostKey: "expired-only.org", name: "sess", expiresUtc: past },
        { hostKey: "localhost", name: "dev_token", expiresUtc: future },
      ];

      const db = createChromeCookiesDb(cookiesPath, { cookies });
      db.close();

      fs.writeFileSync(
        path.join(chromeDir, "Local State"),
        JSON.stringify({ profile: { info_cache: { Default: { name: "Default" } } } })
      );

      const preview = listImportableChromeSites({
        platform: "darwin",
        homeDir,
      });

      expect(execFileSpy).not.toHaveBeenCalled();
      expect(preview).toEqual({
        supported: true,
        profiles: [
          {
            dir: "Default",
            name: "Default",
            browserName: "Google Chrome",
            keychainService: "Chrome Safe Storage",
            historyCount: 0,
          },
        ],
        selectedProfile: "Default",
        historyCount: 0,
        sites: [
          {
            site: "google.com",
            label: "Google & Gmail",
            url: "https://mail.google.com",
            cookieCount: googleAuthNames.length,
            isGoogle: true,
          },
          {
            site: "porkbun.com",
            label: "porkbun.com",
            url: "https://porkbun.com",
            cookieCount: 3,
            isGoogle: false,
          },
          {
            site: "github.com",
            label: "github.com",
            url: "https://github.com",
            cookieCount: 1,
            isGoogle: false,
          },
        ],
      });
    } finally {
      execFileSpy.mockRestore();
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("copies WAL sidecar files when Chrome has uncheckpointed writes and removes temp dir", () => {
    const homeDir = makeTempHome();
    let openDb;
    try {
      const cookiesPath = path.join(chromeDirFor(homeDir), "Default", "Cookies");
      openDb = createChromeCookiesDb(cookiesPath, { walMode: true, cookies: [] });
      const future = chromeTimestampUs(Math.floor(Date.now() / 1000) + 3600);
      insertChromeCookie(openDb, {
        hostKey: ".linear.app",
        name: "lin_sess",
        encryptedValue: Buffer.from("v10"),
        expiresUtc: future,
        isHttpOnly: true,
        sameSite: 1,
      });

      expect(fs.existsSync(`${cookiesPath}-wal`)).toBe(true);

      const preview = listImportableChromeSites({ platform: "darwin", homeDir });
      expect(preview.sites).toEqual([
        {
          site: "linear.app",
          label: "linear.app",
          url: "https://linear.app",
          cookieCount: 1,
          isGoogle: false,
        },
      ]);

      const beforeTempDirs = fs.readdirSync(os.tmpdir()).filter((n) => n.startsWith("gaia-chrome-cookies-"));
      let seenTempDir = null;
      withCopiedCookiesDb(cookiesPath, (db) => {
        const rows = db.prepare("SELECT host_key FROM cookies").all();
        expect(rows).toHaveLength(1);
        const nowDirs = fs.readdirSync(os.tmpdir()).filter((n) => n.startsWith("gaia-chrome-cookies-"));
        seenTempDir = nowDirs.find((d) => !beforeTempDirs.includes(d));
        expect(seenTempDir).toBeTruthy();
        const mode = fs.statSync(path.join(os.tmpdir(), seenTempDir)).mode & 0o777;
        expect(mode).toBe(0o700);
      });
      expect(fs.existsSync(path.join(os.tmpdir(), seenTempDir))).toBe(false);
    } finally {
      if (openDb) openDb.close();
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("rejects unknown, empty, or traversal profileDir", () => {
    const homeDir = makeTempHome();
    try {
      const db = createChromeCookiesDb(path.join(chromeDirFor(homeDir), "Default", "Cookies"));
      db.close();
      expect(() => listImportableChromeSites({ platform: "darwin", homeDir, profileDir: "../etc" })).toThrow(/not found/);
      expect(() => listImportableChromeSites({ platform: "darwin", homeDir, profileDir: "" })).toThrow(/not found/);
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });
});

describe("decryptChromeCookieValue & importChromeSites", () => {
  test("decrypts v24 cookies, sets domain/host-only/__Host- cookies, skips invalid ones, and flushes store", async () => {
    const homeDir = makeTempHome();
    try {
      const cookiesPath = path.join(chromeDirFor(homeDir), "Profile 1", "Cookies");
      const nowSec = Math.floor(Date.now() / 1000);
      const futureSec = nowSec + 3600 * 24 * 90;
      const future = chromeTimestampUs(futureSec);
      const past = chromeTimestampUs(nowSec - 60);

      const cookies = [
        {
          hostKey: ".google.com",
          name: "SID",
          encryptedValue: encryptV10Cookie({ plaintext: "sid-secret-val", hostKey: ".google.com" }),
          path: "/",
          expiresUtc: future,
          isSecure: true,
          isHttpOnly: false,
          sameSite: -1,
        },
        {
          hostKey: "accounts.google.com",
          name: "LSID",
          encryptedValue: encryptV10Cookie({ plaintext: "lsid-secret-val", hostKey: "accounts.google.com" }),
          path: "/o",
          expiresUtc: future,
          isSecure: true,
          isHttpOnly: true,
          sameSite: 0,
        },
        {
          hostKey: "mail.google.com",
          name: "OSID",
          encryptedValue: encryptV10Cookie({ plaintext: "osid-secret-val", hostKey: "mail.google.com" }),
          path: "/mail",
          expiresUtc: 0n,
          isSecure: true,
          isHttpOnly: true,
          sameSite: 1,
        },
        {
          hostKey: "accounts.google.com",
          name: "__Host-GAPS",
          encryptedValue: encryptV10Cookie({ plaintext: "gaps-secret-val", hostKey: "accounts.google.com" }),
          path: "/ignored-path",
          expiresUtc: future,
          isSecure: false,
          isHttpOnly: true,
          sameSite: 2,
        },
        {
          hostKey: ".google.com",
          name: "TAMPERED_HASH",
          encryptedValue: encryptV10Cookie({ plaintext: "bad-host", hostKey: ".evil.com" }),
          expiresUtc: future,
        },
        {
          hostKey: ".google.com",
          name: "EXPIRED_SID",
          encryptedValue: encryptV10Cookie({ plaintext: "old-val", hostKey: ".google.com" }),
          expiresUtc: past,
        },
        {
          hostKey: ".google.com",
          name: "NON_V10",
          encryptedValue: Buffer.from("v11ciphertext"),
          expiresUtc: future,
        },
        {
          hostKey: ".google.com",
          name: "REJECTED_BY_ELECTRON",
          encryptedValue: encryptV10Cookie({ plaintext: "val", hostKey: ".google.com" }),
          expiresUtc: future,
        },
        {
          hostKey: ".github.com",
          name: "user_session",
          value: "plain-gh-token",
          expiresUtc: future,
          isSecure: true,
          isHttpOnly: true,
          sameSite: 1,
        },
        {
          hostKey: ".unselected.com",
          name: "other_sess",
          encryptedValue: encryptV10Cookie({ plaintext: "should-not-import", hostKey: ".unselected.com" }),
          expiresUtc: future,
        },
      ];

      const db = createChromeCookiesDb(cookiesPath, { metaVersion: 24, cookies });
      db.close();

      const execFileMock = jest.fn((_cmd, _args, _opts, cb) => cb(null, `${KEYCHAIN_PASSWORD}\n`, ""));
      const { ses, setCalls } = makeMockSession({ failCookieNames: new Set(["REJECTED_BY_ELECTRON"]) });

      const result = await importChromeSites({
        session: ses,
        sites: ["google.com", "github.com"],
        profileDir: "Profile 1",
        platform: "darwin",
        homeDir,
        execFileImpl: execFileMock,
      });

      expect(execFileMock).toHaveBeenCalledTimes(1);
      expect(execFileMock).toHaveBeenCalledWith(
        "/usr/bin/security",
        ["find-generic-password", "-w", "-s", "Chrome Safe Storage", "-a", "Chrome"],
        expect.objectContaining({ timeout: 60000 }),
        expect.any(Function)
      );

      expect(result).toEqual({
        ok: true,
        importedSites: ["google.com", "github.com"],
        importedCookies: 5,
        skippedCookies: 3,
        hasGoogle: true,
      });
      expect(ses.cookies.flushStore).toHaveBeenCalledTimes(1);

      const byName = Object.fromEntries(setCalls.map((c) => [c.name, c]));
      expect(byName.SID).toEqual({
        url: "https://google.com/",
        domain: ".google.com",
        name: "SID",
        value: "sid-secret-val",
        path: "/",
        secure: true,
        httpOnly: false,
        sameSite: "unspecified",
        expirationDate: futureSec,
      });
      expect(byName.LSID).toEqual({
        url: "https://accounts.google.com/o",
        name: "LSID",
        value: "lsid-secret-val",
        path: "/o",
        secure: true,
        httpOnly: true,
        sameSite: "no_restriction",
        expirationDate: futureSec,
      });
      expect("domain" in byName.LSID).toBe(false);

      expect(byName.OSID).toEqual({
        url: "https://mail.google.com/mail",
        name: "OSID",
        value: "osid-secret-val",
        path: "/mail",
        secure: true,
        httpOnly: true,
        sameSite: "lax",
      });
      expect("domain" in byName.OSID).toBe(false);
      expect("expirationDate" in byName.OSID).toBe(false);

      expect(byName["__Host-GAPS"]).toEqual({
        url: "https://accounts.google.com/",
        name: "__Host-GAPS",
        value: "gaps-secret-val",
        path: "/",
        secure: true,
        httpOnly: true,
        sameSite: "strict",
        expirationDate: futureSec,
      });
      expect("domain" in byName["__Host-GAPS"]).toBe(false);

      expect(byName.user_session).toEqual({
        url: "https://github.com/",
        domain: ".github.com",
        name: "user_session",
        value: "plain-gh-token",
        path: "/",
        secure: true,
        httpOnly: true,
        sameSite: "lax",
        expirationDate: futureSec,
      });
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("decrypts legacy pre-v24 cookies without 32-byte host hash prefix", () => {
    const aesKey = deriveMacChromeAesKey(KEYCHAIN_PASSWORD);
    const enc = encryptV10Cookie({ plaintext: "legacy-cookie", hostKey: ".example.com", metaVersion: 20 });
    expect(
      decryptChromeCookieValue({
        encryptedValue: enc,
        value: "",
        hostKey: ".example.com",
        metaVersion: 20,
        aesKey,
      })
    ).toBe("legacy-cookie");
  });

  test.each([
    [Object.assign(new Error("Command failed"), { code: 128 }), ""],
    [Object.assign(new Error("Command failed"), { code: 36 }), "security: SecKeychainSearchCopyNext: User interaction is not allowed."],
    [Object.assign(new Error("Command failed"), { code: 1 }), "User canceled the operation."],
    [Object.assign(new Error("Command failed"), { code: 1 }), "Access denied."],
  ])("maps Keychain cancellation %p to keychain_denied without secrets", async (err, stderr) => {
    const execFileMock = jest.fn((_cmd, _args, _opts, cb) => cb(err, KEYCHAIN_PASSWORD, stderr));
    const caught = await readChromeKeychainPassword({ execFileImpl: execFileMock }).catch((e) => e);
    expect(caught).toBeInstanceOf(Error);
    expect(caught).toMatchObject({
      code: "keychain_denied",
      message: "macOS Keychain access was cancelled. Nothing was imported.",
    });
    expect(caught.message).not.toContain(KEYCHAIN_PASSWORD);
  });

  test("maps missing Keychain entry to keychain_not_found and never prompts before validating", async () => {
    const homeDir = makeTempHome();
    try {
      const db = createChromeCookiesDb(path.join(chromeDirFor(homeDir), "Default", "Cookies"));
      db.close();
      const { ses } = makeMockSession();

      const missingExec = jest.fn((_cmd, _args, _opts, cb) =>
        cb(Object.assign(new Error("Command failed"), { code: 44 }), "", "The specified item could not be found in the keychain.")
      );
      await expect(
        importChromeSites({
          session: ses,
          sites: ["google.com"],
          platform: "darwin",
          homeDir,
          execFileImpl: missingExec,
        })
      ).rejects.toMatchObject({ code: "keychain_not_found" });

      const uncalledExec = jest.fn();
      await expect(
        importChromeSites({
          session: ses,
          sites: [],
          platform: "darwin",
          homeDir,
          execFileImpl: uncalledExec,
        })
      ).rejects.toThrow(/Select at least one site/);
      await expect(
        importChromeSites({
          session: ses,
          sites: ["google.com"],
          platform: "linux",
          homeDir,
          execFileImpl: uncalledExec,
        })
      ).rejects.toThrow(/only supported on macOS/);
      expect(uncalledExec).not.toHaveBeenCalled();
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });
});

describe("PaneHost and IPC Chrome import wiring", () => {
  test("PaneHost.importChromeLogins triggers onSignedInSitesChanged, reloads matching tabs, and recovers auth-blocked Google tabs", async () => {
    const { ses } = makeMockSession();
    const window = new BrowserWindow();
    const chromeImporter = {
      listImportableChromeSites: jest.fn(async () => ({
        supported: true,
        profiles: [{ dir: "Default", name: "Default" }],
        selectedProfile: "Default",
        sites: [{ site: "google.com", label: "Google & Gmail", url: "https://mail.google.com", cookieCount: 5, isGoogle: true }],
      })),
      importChromeSites: jest.fn(async () => ({
        ok: true,
        importedSites: ["google.com", "github.com"],
        importedCookies: 7,
        skippedCookies: 0,
        hasGoogle: true,
      })),
    };

    const host = new PaneHost({
      window,
      session: ses,
      publish: jest.fn(),
      blockedPorts: () => [],
      recentStore: { load: () => new Map(), save: jest.fn() },
      goneChats: new Set(),
      onToggleRequest: jest.fn(),
      onShowRequest: jest.fn(),
      openExternal: jest.fn(),
      onSignedInSitesChanged: jest.fn(),
      chromeImporter,
    });

    const blockedGoogleTab = host.openTab("https://accounts.google.com/v3/signin/rejected?continue=https://mail.google.com");
    const gmailTab = host.openTab("https://mail.google.com/mail/u/0/");
    const githubTab = host.openTab("https://github.com/amd/gaia");
    const otherTab = host.openTab("https://example.com/");

    host.tabs.get(blockedGoogleTab).state.notice = {
      kind: "auth-blocked",
      url: "https://accounts.google.com/v3/signin/rejected",
    };

    const preview = await host.previewChromeLogins("Default");
    expect(chromeImporter.listImportableChromeSites).toHaveBeenCalledWith({ profileDir: "Default" });
    expect(preview.sites[0].site).toBe("google.com");

    const blockedWc = host.tabs.get(blockedGoogleTab).view.webContents;
    const gmailWc = host.tabs.get(gmailTab).view.webContents;
    const githubWc = host.tabs.get(githubTab).view.webContents;
    const otherWc = host.tabs.get(otherTab).view.webContents;
    blockedWc.loadURL.mockClear();

    const res = await host.importChromeLogins(["google.com", "github.com"], "Default");
    expect(res.hasGoogle).toBe(true);
    expect(chromeImporter.importChromeSites).toHaveBeenCalledWith({
      session: ses,
      sites: ["google.com", "github.com"],
      profileDir: "Default",
    });

    expect(host.tabs.get(blockedGoogleTab).state.notice).toBeNull();
    expect(blockedWc.loadURL).toHaveBeenCalledWith("https://mail.google.com");
    expect(blockedWc.reload).not.toHaveBeenCalled();

    expect(gmailWc.reload).toHaveBeenCalledTimes(1);
    expect(githubWc.reload).toHaveBeenCalledTimes(1);
    expect(otherWc.reload).not.toHaveBeenCalled();
    expect(host.deps.onSignedInSitesChanged).toHaveBeenCalledTimes(1);

    chromeImporter.importChromeSites.mockResolvedValueOnce({
      ok: true,
      importedSites: ["github.com"],
      importedCookies: 1,
      skippedCookies: 0,
      hasGoogle: false,
    });
    host.tabs.get(blockedGoogleTab).state.notice = {
      kind: "auth-blocked",
      url: "https://accounts.google.com/v3/signin/rejected",
    };
    blockedWc.loadURL.mockClear();
    await host.importChromeLogins(["github.com"], "Default");
    expect(host.tabs.get(blockedGoogleTab).state.notice).toEqual({
      kind: "auth-blocked",
      url: "https://accounts.google.com/v3/signin/rejected",
    });
    expect(blockedWc.loadURL).not.toHaveBeenCalled();
  });

  test("IPC channels previewChromeLogins and importChromeLogins enforce sender and argument boundaries", async () => {
    const { ses } = makeMockSession();
    const window = new BrowserWindow();
    const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "pane-chrome-ipc-"));
    try {
      const service = createBrowserPaneService({
        ipcMain,
        session: ses,
        shell: { openExternal: jest.fn(() => Promise.resolve()) },
        userDataDir,
        savePathFor: (name) => path.join("/dl", name),
        blockedPorts: () => [],
        devServers: { list: () => [], stop: jest.fn() },
      });
      const host = service.attach(window);
      host.chromeImporter = {
        listImportableChromeSites: jest.fn(async () => ({
          supported: true,
          profiles: [{ dir: "Default", name: "Default" }],
          selectedProfile: "Default",
          sites: [],
        })),
        importChromeSites: jest.fn(async () => ({
          ok: true,
          importedSites: ["github.com"],
          importedCookies: 2,
          skippedCookies: 0,
          hasGoogle: false,
        })),
      };

      const invoke = (channel, sender, ...args) => ipcMain._handlers.get(channel)({ sender }, ...args);

      const preview = await invoke(CHANNELS.previewChromeLogins, window.webContents);
      expect(preview.supported).toBe(true);
      expect(host.chromeImporter.listImportableChromeSites).toHaveBeenCalledWith({});

      const imported = await invoke(CHANNELS.importChromeLogins, window.webContents, ["github.com"], "Default");
      expect(imported.importedCookies).toBe(2);

      expect(() => invoke(CHANNELS.previewChromeLogins, { send: jest.fn() })).toThrow(/Only the GAIA window/);
      expect(() => invoke(CHANNELS.previewChromeLogins, window.webContents, "")).toThrow(/profileDir must be/);
      expect(() => invoke(CHANNELS.importChromeLogins, window.webContents, [])).toThrow(/non-empty array/);
      expect(() => invoke(CHANNELS.importChromeLogins, window.webContents, ["github.com"], 42)).toThrow(/profileDir must be/);
    } finally {
      fs.rmSync(userDataDir, { recursive: true, force: true });
    }
  });

  test("prefers Chrome profiles with signed-in Google account emails over empty Default", () => {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-chrome-profile-rank-"));
    try {
      const chromeRoot = path.join(tmpHome, "Library", "Application Support", "Google", "Chrome");
      const defaultDir = path.join(chromeRoot, "Default");
      const profile1Dir = path.join(chromeRoot, "Profile 1");
      fs.mkdirSync(defaultDir, { recursive: true });
      fs.mkdirSync(profile1Dir, { recursive: true });
      fs.writeFileSync(path.join(defaultDir, "Cookies"), "");
      fs.writeFileSync(path.join(profile1Dir, "Cookies"), "");
      fs.writeFileSync(
        path.join(chromeRoot, "Local State"),
        JSON.stringify({
          profile: {
            info_cache: {
              Default: { name: "Person 1", user_name: "" },
              "Profile 1": { name: "Work", user_name: "primary@gmail.com" },
            },
          },
        }),
      );
      fs.writeFileSync(
        path.join(profile1Dir, "Preferences"),
        JSON.stringify({
          account_info: [{ email: "primary@gmail.com" }, { email: "personal@gmail.com" }],
        }),
      );

      const res = listChromeProfiles({ platform: "darwin", homeDir: tmpHome });
      expect(res.supported).toBe(true);
      expect(res.profiles.map((p) => p.dir)).toEqual(["Profile 1", "Default"]);
      expect(res.profiles[0]).toEqual({
        dir: "Profile 1",
        name: "Work",
        browserName: "Google Chrome",
        keychainService: "Chrome Safe Storage",
        emails: ["primary@gmail.com", "personal@gmail.com"],
      });
    } finally {
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  });
});

describe("Browsing history import, search, and clearing", () => {
  test("isSensitiveHistoryUrl filters auth endpoints, non-http protocols, and token query params", () => {
    expect(isSensitiveHistoryUrl("https://github.com/amd/gaia")).toBe(false);
    expect(isSensitiveHistoryUrl("http://docs.example.org/guide?page=2")).toBe(false);
    expect(isSensitiveHistoryUrl("https://example.com/author/jane")).toBe(false);

    expect(isSensitiveHistoryUrl("chrome://settings")).toBe(true);
    expect(isSensitiveHistoryUrl("file:///Users/test/secret.html")).toBe(true);
    expect(isSensitiveHistoryUrl("not a url")).toBe(true);
    expect(isSensitiveHistoryUrl("https://accounts.google.com/ServiceLogin")).toBe(true);
    expect(isSensitiveHistoryUrl("https://github.com/login")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/oauth/authorize")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/sign-in/step2")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/sign_in")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/auth/callback")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/sso")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/dashboard?token=abc")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/dashboard?ACCESS_TOKEN=xyz")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/view?api_key=123")).toBe(true);
    expect(isSensitiveHistoryUrl("https://app.example.com/view?nonce=abc")).toBe(true);
  });

  test("countImportableHistory and readImportableHistory convert 1601 timestamps, exclude hidden/sensitive rows, strip hashes, and deduplicate", () => {
    const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-history-read-"));
    try {
      const profileDirPath = path.join(tmpRoot, "Default");
      const historyPath = path.join(profileDirPath, "History");
      const db = createChromeHistoryDb(historyPath, {
        urls: [
          {
            url: "https://github.com/amd/gaia#readme",
            title: "GAIA Repo",
            visitCount: 4,
            lastVisitTime: chromeTimestampUs(1700000100),
          },
          {
            url: "https://github.com/amd/gaia#install",
            title: "",
            visitCount: 9,
            lastVisitTime: chromeTimestampUs(1700000050),
          },
          {
            url: "https://docs.python.org/3/",
            title: "Python Docs",
            visitCount: 6,
            lastVisitTime: chromeTimestampUs(1700000200),
          },
          {
            url: "https://hidden.example.com/",
            title: "Hidden",
            visitCount: 10,
            lastVisitTime: chromeTimestampUs(1700000300),
            hidden: true,
          },
          {
            url: "chrome://history",
            title: "History",
            visitCount: 2,
            lastVisitTime: chromeTimestampUs(1700000400),
          },
          {
            url: "https://accounts.google.com/signin/v2",
            title: "Google Sign-in",
            visitCount: 15,
            lastVisitTime: chromeTimestampUs(1700000500),
          },
          {
            url: "https://example.com/oauth/callback?code=secret",
            title: "OAuth",
            visitCount: 1,
            lastVisitTime: chromeTimestampUs(1700000600),
          },
          {
            url: "https://news.ycombinator.com/",
            title: "Hacker News",
            visitCount: 3,
            lastVisitTime: chromeTimestampUs(1700000010),
          },
        ],
      });
      db.close();

      expect(countImportableHistory(profileDirPath)).toBe(6);
      expect(countImportableHistory(path.join(tmpRoot, "Missing"))).toBe(0);

      const corruptDir = path.join(tmpRoot, "Corrupt");
      fs.mkdirSync(corruptDir, { recursive: true });
      fs.writeFileSync(path.join(corruptDir, "History"), "not-a-sqlite-db");
      expect(countImportableHistory(corruptDir)).toBe(0);

      const entries = readImportableHistory({ userDataDir: tmpRoot, profileDir: "Default", limit: 10 });
      expect(entries).toEqual([
        {
          url: "https://docs.python.org/3/",
          title: "Python Docs",
          visitCount: 6,
          lastVisitedAt: 1700000200 * 1000,
        },
        {
          url: "https://github.com/amd/gaia",
          title: "GAIA Repo",
          visitCount: 9,
          lastVisitedAt: 1700000100 * 1000,
        },
        {
          url: "https://news.ycombinator.com/",
          title: "Hacker News",
          visitCount: 3,
          lastVisitedAt: 1700000010 * 1000,
        },
      ]);

      const limited = readImportableHistory({ userDataDir: tmpRoot, profileDir: "Default", limit: 2 });
      expect(limited).toHaveLength(2);
      expect(limited.map((e) => e.url)).toEqual([
        "https://docs.python.org/3/",
        "https://github.com/amd/gaia",
      ]);
    } finally {
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    }
  });

  test("readImportableHistory resolves dia:Default profile and withCopiedSqliteDb reads WAL/journal sidecars", () => {
    const homeDir = makeTempHome();
    let openDb;
    try {
      const diaDefault = path.join(homeDir, "Library", "Application Support", "Dia", "User Data", "Default");
      const historyPath = path.join(diaDefault, "History");
      openDb = createChromeHistoryDb(historyPath, { walMode: true, urls: [] });
      openDb
        .prepare("INSERT INTO urls (url, title, visit_count, typed_count, last_visit_time, hidden) VALUES (?, ?, ?, 0, ?, 0)")
        .run("https://linear.app/gaia", "Linear", 7, chromeTimestampUs(1710000000));

      const entries = readImportableHistory({ homeDir, platform: "darwin", profileDir: "dia:Default" });
      expect(entries).toEqual([
        {
          url: "https://linear.app/gaia",
          title: "Linear",
          visitCount: 7,
          lastVisitedAt: 1710000000 * 1000,
        },
      ]);

      withCopiedSqliteDb(historyPath, "History", (db) => {
        const count = db.prepare("SELECT COUNT(*) AS cnt FROM urls").get();
        expect(Number(count.cnt)).toBe(1);
      });
    } finally {
      if (openDb) openDb.close();
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("listImportableChromeSites attaches historyCount to preview and selected profile without calling Keychain", () => {
    const homeDir = makeTempHome();
    const execFileSpy = jest.spyOn(childProcess, "execFile");
    try {
      const chromeDir = chromeDirFor(homeDir);
      const cookiesDb = createChromeCookiesDb(path.join(chromeDir, "Default", "Cookies"), {
        cookies: [{ hostKey: ".github.com", name: "user_session", expiresUtc: chromeTimestampUs(Math.floor(Date.now() / 1000) + 3600) }],
      });
      cookiesDb.close();

      const historyDb = createChromeHistoryDb(path.join(chromeDir, "Default", "History"), {
        urls: [
          { url: "https://github.com/", title: "GitHub", visitCount: 5 },
          { url: "https://docs.amd.com/", title: "AMD Docs", visitCount: 2 },
          { url: "chrome://extensions", title: "Extensions", visitCount: 1 },
        ],
      });
      historyDb.close();

      const preview = listImportableChromeSites({ platform: "darwin", homeDir, profileDir: "Default" });
      expect(execFileSpy).not.toHaveBeenCalled();
      expect(preview.historyCount).toBe(2);
      expect(preview.profiles[0].historyCount).toBe(2);
    } finally {
      execFileSpy.mockRestore();
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("PaneHost.importChromeLogins keeps history off by default, imports/seeds when enabled, and supports history-only import without Keychain", async () => {
    const { ses } = makeMockSession();
    const window = new BrowserWindow();
    const publish = jest.fn();
    let savedHistory = [];
    const historyStore = {
      load: () => [],
      save: jest.fn((entries) => {
        savedHistory = entries;
      }),
    };
    const recentStore = {
      load: () => new Map(),
      save: jest.fn(),
    };
    const sampleHistory = [
      { url: "https://news.ycombinator.com/", title: "HN", visitCount: 2, lastVisitedAt: 4000 },
      { url: "https://github.com/amd/gaia", title: "GAIA", visitCount: 30, lastVisitedAt: 3000 },
      { url: "https://github.com/amd/gaia/issues", title: "Issues", visitCount: 25, lastVisitedAt: 3500 },
      { url: "https://mail.google.com/mail/u/0/", title: "Gmail", visitCount: 50, lastVisitedAt: 2000 },
      { url: "https://docs.python.org/3/", title: "Python", visitCount: 12, lastVisitedAt: 1900 },
      { url: "https://react.dev/", title: "React", visitCount: 10, lastVisitedAt: 1800 },
      { url: "https://sqlite.org/", title: "SQLite", visitCount: 8, lastVisitedAt: 1700 },
      { url: "https://developer.mozilla.org/", title: "MDN", visitCount: 6, lastVisitedAt: 1600 },
    ];
    const chromeImporter = {
      listImportableChromeSites: jest.fn(async () => ({
        supported: true,
        profiles: [{ dir: "Default", name: "Default", historyCount: sampleHistory.length }],
        selectedProfile: "Default",
        historyCount: sampleHistory.length,
        sites: [{ site: "github.com", label: "github.com", url: "https://github.com", cookieCount: 1, isGoogle: false }],
      })),
      importChromeSites: jest.fn(async () => ({
        ok: true,
        importedSites: ["github.com"],
        importedCookies: 1,
        skippedCookies: 0,
        hasGoogle: false,
      })),
      readImportableHistory: jest.fn(() => sampleHistory),
    };

    const host = new PaneHost({
      window,
      session: ses,
      publish,
      blockedPorts: () => [],
      recentStore,
      historyStore,
      goneChats: new Set(),
      onToggleRequest: jest.fn(),
      onShowRequest: jest.fn(),
      openExternal: jest.fn(),
      onSignedInSitesChanged: jest.fn(),
      chromeImporter,
    });

    const cookiesOnly = await host.importChromeLogins(["github.com"], "Default");
    expect(cookiesOnly.importedHistoryCount).toBeUndefined();
    expect(chromeImporter.readImportableHistory).not.toHaveBeenCalled();
    expect(historyStore.save).not.toHaveBeenCalled();
    expect(host.state().recent).toEqual([]);

    chromeImporter.importChromeSites.mockClear();
    publish.mockClear();
    const historyOnly = await host.importChromeLogins([], "Default", { includeHistory: true });
    expect(chromeImporter.importChromeSites).not.toHaveBeenCalled();
    expect(chromeImporter.readImportableHistory).toHaveBeenCalledWith({ profileDir: "Default", limit: 500 });
    expect(historyOnly).toEqual({
      ok: true,
      importedSites: [],
      importedCookies: 0,
      skippedCookies: 0,
      hasGoogle: false,
      importedHistoryCount: sampleHistory.length,
    });
    expect(historyStore.save).toHaveBeenCalledTimes(1);
    expect(savedHistory).toHaveLength(sampleHistory.length);
    expect(savedHistory[0].url).toBe("https://news.ycombinator.com/");

    const seeded = host.state().recent;
    expect(seeded).toHaveLength(6);
    expect(seeded.map((p) => p.url)).toEqual([
      "https://mail.google.com/mail/u/0/",
      "https://github.com/amd/gaia",
      "https://docs.python.org/3/",
      "https://react.dev/",
      "https://sqlite.org/",
      "https://developer.mozilla.org/",
    ]);
    expect(recentStore.save).toHaveBeenCalled();
    expect(publish).toHaveBeenCalled();

    host.setView("chat-existing", true);
    host.remember("chat-existing", "https://custom.local/", "Custom");
    await host.importChromeLogins([], "Default", { includeHistory: true });
    expect(host.state().recent).toEqual([{ url: "https://custom.local/", title: "Custom" }]);
  });

  test("PaneHost.searchHistory ranks hostname prefix > hostname contains > URL/title and clearBrowsingData clears history", async () => {
    const { ses } = makeMockSession();
    const window = new BrowserWindow();
    const historyStore = {
      load: () => [
        { url: "https://example.com/git-guide", title: "Git Guide", visitCount: 50, lastVisitedAt: 9000 },
        { url: "https://gist.github.com/tyler", title: "Gists", visitCount: 40, lastVisitedAt: 8000 },
        { url: "https://github.com/amd/gaia", title: "GAIA", visitCount: 5, lastVisitedAt: 7000 },
        { url: "https://gitlab.com/org/proj", title: "GitLab", visitCount: 2, lastVisitedAt: 8500 },
        { url: "https://docs.example.org/manual", title: "Gitbook Manual", visitCount: 10, lastVisitedAt: 6000 },
      ],
      save: jest.fn(),
    };
    const recentStore = {
      load: () => new Map([["chat-1", [{ url: "https://github.com/amd/gaia", title: "GAIA" }, { url: "https://gitea.io/", title: "Gitea" }]]]),
      save: jest.fn(),
    };
    const host = new PaneHost({
      window,
      session: ses,
      publish: jest.fn(),
      blockedPorts: () => [],
      recentStore,
      historyStore,
      goneChats: new Set(),
      onToggleRequest: jest.fn(),
      onShowRequest: jest.fn(),
      openExternal: jest.fn(),
    });

    const matches = host.searchHistory("git", 10);
    expect(matches.map((m) => m.url)).toEqual([
      "https://github.com/amd/gaia",
      "https://gitlab.com/org/proj",
      "https://gitea.io/",
      "https://gist.github.com/tyler",
      "https://example.com/git-guide",
      "https://docs.example.org/manual",
    ]);
    expect(matches[0]).toEqual({
      url: "https://github.com/amd/gaia",
      title: "GAIA",
      visitCount: 5,
      lastVisitedAt: 7000,
    });

    expect(host.searchHistory("", 3)).toHaveLength(3);
    expect(host.searchHistory("", 99)).toHaveLength(6);

    await host.clearBrowsingData();
    expect(historyStore.save).toHaveBeenLastCalledWith([]);
    expect(host.searchHistory("")).toEqual([]);
  });

  test("fileHistoryStore encrypts with safeStorage, writes atomically with 0600 mode, caps at 500, and IPC searchHistory/importChromeLogins validate boundaries", async () => {
    const makeSafeStorage = (available = true) => ({
      isEncryptionAvailable: () => available,
      encryptString: (plain) => Buffer.from(Buffer.from(plain, "utf8").reverse()),
      decryptString: (buf) => Buffer.from(buf).reverse().toString("utf8"),
    });
    const safeStorage = makeSafeStorage(true);
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pane-history-store-"));
    try {
      const file = path.join(dir, "browser-pane-history.json");
      const store = fileHistoryStore(file, safeStorage);
      expect(store.load()).toEqual([]);

      const many = Array.from({ length: 520 }, (_, i) => ({
        url: `https://site-${i}.example/`,
        title: `Site ${i}`,
        visitCount: i + 1,
        lastVisitedAt: 1000 + i,
      }));
      store.save(many);
      const mode = fs.statSync(file).mode & 0o777;
      expect(mode).toBe(0o600);
      const rawOnDisk = fs.readFileSync(file, "utf8");
      expect(rawOnDisk).not.toContain("site-0.example");
      expect(JSON.parse(rawOnDisk)).toMatchObject({ v: 1, enc: "safeStorage", data: expect.any(String) });
      expect(store.load()).toHaveLength(500);

      // Clearing history removes the file from disk.
      store.save([]);
      expect(fs.existsSync(file)).toBe(false);

      // When OS encryption is unavailable, refuse to write plaintext history to disk.
      const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
      const noEncStore = fileHistoryStore(file, makeSafeStorage(false));
      noEncStore.save([{ url: "https://secret.example/", title: "Secret", visitCount: 1, lastVisitedAt: 100 }]);
      expect(fs.existsSync(file)).toBe(false);
      expect(errorSpy).toHaveBeenCalled();

      // Legacy plaintext history is migrated to encrypted format on load.
      fs.writeFileSync(
        file,
        JSON.stringify([{ url: "https://legacy.example/", title: "Legacy", visitCount: 2, lastVisitedAt: 200 }]),
        { mode: 0o600 }
      );
      expect(store.load()).toEqual([
        { url: "https://legacy.example/", title: "Legacy", visitCount: 2, lastVisitedAt: 200 },
      ]);
      const migratedRaw = fs.readFileSync(file, "utf8");
      expect(migratedRaw).not.toContain("legacy.example");
      expect(JSON.parse(migratedRaw)).toMatchObject({ v: 1, enc: "safeStorage" });

      fs.writeFileSync(file, "{bad json");
      expect(store.load()).toEqual([]);
      expect(errorSpy).toHaveBeenCalled();
      errorSpy.mockRestore();
      fs.unlinkSync(file);

      const { ses } = makeMockSession();
      const window = new BrowserWindow();
      const service = createBrowserPaneService({
        ipcMain,
        session: ses,
        shell: { openExternal: jest.fn(() => Promise.resolve()) },
        safeStorage,
        userDataDir: dir,
        savePathFor: (name) => path.join("/dl", name),
        blockedPorts: () => [],
        devServers: { list: () => [], stop: jest.fn() },
      });
      const host = service.attach(window);
      host.chromeImporter = {
        listImportableChromeSites: jest.fn(),
        importChromeSites: jest.fn(),
        readImportableHistory: jest.fn(() => [
          { url: "https://amd.com/", title: "AMD", visitCount: 12, lastVisitedAt: 9000 },
        ]),
      };

      const invoke = (channel, sender, ...args) => ipcMain._handlers.get(channel)({ sender }, ...args);

      const res = await invoke(CHANNELS.importChromeLogins, window.webContents, [], "Default", { includeHistory: true });
      expect(res.importedHistoryCount).toBe(1);
      expect(host.chromeImporter.importChromeSites).not.toHaveBeenCalled();
      expect(fs.readFileSync(file, "utf8")).not.toContain("https://amd.com/");
      expect(fileHistoryStore(file, safeStorage).load()).toEqual([
        { url: "https://amd.com/", title: "AMD", visitCount: 12, lastVisitedAt: 9000 },
      ]);

      expect(await invoke(CHANNELS.searchHistory, window.webContents, "amd", 5)).toEqual([
        { url: "https://amd.com/", title: "AMD", visitCount: 12, lastVisitedAt: 9000 },
      ]);
      expect(await invoke(CHANNELS.searchHistory, window.webContents)).toEqual([
        { url: "https://amd.com/", title: "AMD", visitCount: 12, lastVisitedAt: 9000 },
      ]);

      expect(() => invoke(CHANNELS.importChromeLogins, window.webContents, [], "Default", { includeHistory: false })).toThrow(/non-empty array/);
      expect(() => invoke(CHANNELS.importChromeLogins, window.webContents, [123], "Default", { includeHistory: true })).toThrow(/array of non-empty strings/);
      expect(() => invoke(CHANNELS.searchHistory, { send: jest.fn() }, "amd")).toThrow(/Only the GAIA window/);
      expect(() => invoke(CHANNELS.searchHistory, window.webContents, 123)).toThrow(/query must be a string/);
      expect(() => invoke(CHANNELS.searchHistory, window.webContents, "amd", 0)).toThrow(/positive integer/);
      expect(() => invoke(CHANNELS.searchHistory, window.webContents, "amd", 1.5)).toThrow(/positive integer/);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe("noise cookie domain filtering and signed-in site ranking", () => {
  test("isNoiseCookieDomain filters raw IP addresses and ad-tech trackers while keeping real apps", () => {
    expect(isNoiseCookieDomain("100.125.167.98")).toBe(true);
    expect(isNoiseCookieDomain(".100.125.167.98")).toBe(true);
    expect(isNoiseCookieDomain("2001:db8::1")).toBe(true);
    expect(isNoiseCookieDomain("[2001:db8::1]")).toBe(true);
    expect(isNoiseCookieDomain("0cf.io")).toBe(true);
    expect(isNoiseCookieDomain("360yield.com")).toBe(true);
    expect(isNoiseCookieDomain("33across.com")).toBe(true);
    expect(isNoiseCookieDomain("3lift.com")).toBe(true);
    expect(isNoiseCookieDomain("doubleclick.net")).toBe(true);
    expect(isNoiseCookieDomain(".cm.g.doubleclick.net")).toBe(true);
    expect(isNoiseCookieDomain("onelink.me")).toBe(true);
    expect(isNoiseCookieDomain(".apps.onelink.me")).toBe(true);
    expect(isNoiseCookieDomain("onetag-sys.com")).toBe(true);
    expect(isNoiseCookieDomain("ortb.net")).toBe(true);
    expect(isNoiseCookieDomain("otm-r.com")).toBe(true);
    expect(isNoiseCookieDomain("adform.net")).toBe(true);
    expect(isNoiseCookieDomain("adroll.com")).toBe(true);
    expect(isNoiseCookieDomain("kargo.com")).toBe(true);
    expect(isNoiseCookieDomain("mgid.com")).toBe(true);
    expect(isNoiseCookieDomain("revcontent.com")).toBe(true);
    expect(isNoiseCookieDomain("spot.im")).toBe(true);
    expect(isNoiseCookieDomain("zemanta.com")).toBe(true);

    expect(isNoiseCookieDomain("google.com")).toBe(false);
    expect(isNoiseCookieDomain(".mail.google.com")).toBe(false);
    expect(isNoiseCookieDomain("cloudflare.com")).toBe(false);
    expect(isNoiseCookieDomain("porkbun.com")).toBe(false);
    expect(isNoiseCookieDomain("x.com")).toBe(false);
  });

  test("listImportableChromeSites excludes raw IPs and ad-tech trackers while keeping real apps", () => {
    const homeDir = makeTempHome();
    try {
      const chromeDir = chromeDirFor(homeDir);
      const cookiesPath = path.join(chromeDir, "Default", "Cookies");
      const future = chromeTimestampUs(Math.floor(Date.now() / 1000) + 3600 * 24);
      const db = createChromeCookiesDb(cookiesPath, {
        cookies: [
          { hostKey: "100.125.167.98", name: "sess", expiresUtc: future },
          { hostKey: "2001:db8::1", name: "sess", expiresUtc: future },
          { hostKey: ".0cf.io", name: "uid", expiresUtc: future },
          { hostKey: ".360yield.com", name: "tuuid", expiresUtc: future },
          { hostKey: ".33across.com", name: "33x", expiresUtc: future },
          { hostKey: ".3lift.com", name: "tluid", expiresUtc: future },
          { hostKey: ".cm.g.doubleclick.net", name: "IDE", expiresUtc: future },
          { hostKey: ".google.com", name: "SID", expiresUtc: future },
          { hostKey: ".cloudflare.com", name: "cf_auth", expiresUtc: future },
          { hostKey: ".porkbun.com", name: "pb_sess", expiresUtc: future },
          { hostKey: ".x.com", name: "auth_token", expiresUtc: future },
        ],
      });
      db.close();

      const preview = listImportableChromeSites({ platform: "darwin", homeDir, profileDir: "Default" });
      expect(preview.sites.map((s) => s.site)).toEqual([
        "google.com",
        "cloudflare.com",
        "porkbun.com",
        "x.com",
      ]);
    } finally {
      fs.rmSync(homeDir, { recursive: true, force: true });
    }
  });

  test("PaneHost.listSignedInSites excludes noise domains and sorts Google, recent pages, cookie counts, and site name", async () => {
    const { ses } = makeMockSession();
    ses.cookies.get = jest.fn(async () => [
      { domain: "100.125.167.98", name: "sess" },
      { domain: "2001:db8::1", name: "sess" },
      { domain: ".0cf.io", name: "uid" },
      { domain: ".360yield.com", name: "tuuid" },
      { domain: ".33across.com", name: "33x" },
      { domain: ".3lift.com", name: "tluid" },
      { domain: ".cm.g.doubleclick.net", name: "IDE" },
      { domain: ".porkbun.com", name: "pb_sess" },
      { domain: ".alpha.org", name: "alpha_sess" },
      { domain: ".cloudflare.com", name: "cf_1" },
      { domain: ".cloudflare.com", name: "cf_2" },
      { domain: ".cloudflare.com", name: "cf_3" },
      { domain: ".x.com", name: "auth_token" },
      { domain: ".github.com", name: "user_session" },
      { domain: ".github.com", name: "dotcom_user" },
      { domain: ".google.com", name: "SID" },
    ]);

    const window = new BrowserWindow();
    const recentStore = {
      load: () =>
        new Map([
          [
            null,
            [
              { url: "https://x.com/home", title: "X" },
              { url: "https://github.com/amd/gaia", title: "GAIA" },
            ],
          ],
        ]),
      save: jest.fn(),
    };
    const host = new PaneHost({
      window,
      session: ses,
      publish: jest.fn(),
      blockedPorts: () => [],
      recentStore,
      goneChats: new Set(),
      onToggleRequest: jest.fn(),
      onShowRequest: jest.fn(),
      openExternal: jest.fn(),
    });

    const sites = await host.listSignedInSites();
    expect(sites).toEqual([
      { site: "google.com", url: "https://google.com", cookieCount: 1 },
      { site: "x.com", url: "https://x.com/home", cookieCount: 1 },
      { site: "github.com", url: "https://github.com/amd/gaia", cookieCount: 2 },
      { site: "cloudflare.com", url: "https://cloudflare.com", cookieCount: 3 },
      { site: "alpha.org", url: "https://alpha.org", cookieCount: 1 },
      { site: "porkbun.com", url: "https://porkbun.com", cookieCount: 1 },
    ]);
  });
});

describe("BrowserImportStatus persistence, IPC, and clear reset", () => {
  test("PaneHost.getImportStatus tracks preview profileName across login and history-only imports and resets on clearBrowsingData", async () => {
    const { ses } = makeMockSession();
    const window = new BrowserWindow();
    const onSignedInSitesChanged = jest.fn();
    let persistedStatus = {
      lastImportedAt: null,
      profileDir: null,
      profileName: null,
      importedSiteCount: 0,
      historyImportedCount: 0,
    };
    const importStatusStore = {
      load: () => ({ ...persistedStatus }),
      save: jest.fn((status) => {
        persistedStatus = { ...status };
      }),
    };
    const historyStore = {
      load: () => [],
      save: jest.fn(),
    };
    const chromeImporter = {
      listImportableChromeSites: jest.fn(async () => ({
        supported: true,
        profiles: [
          { dir: "dia:Default", name: "Dia - Personal", historyCount: 2 },
          { dir: "Default", name: "Google Chrome - Work", historyCount: 1 },
        ],
        selectedProfile: "dia:Default",
        historyCount: 2,
        sites: [
          { site: "google.com", label: "Google & Gmail", url: "https://mail.google.com", cookieCount: 4, isGoogle: true },
          { site: "github.com", label: "github.com", url: "https://github.com", cookieCount: 2, isGoogle: false },
        ],
      })),
      importChromeSites: jest.fn(async ({ sites }) => ({
        ok: true,
        importedSites: sites,
        importedCookies: sites.length * 2,
        skippedCookies: 0,
        hasGoogle: sites.includes("google.com"),
      })),
      readImportableHistory: jest.fn(() => [
        { url: "https://github.com/amd/gaia", title: "GAIA", visitCount: 4, lastVisitedAt: 2000 },
        { url: "https://docs.amd.com/", title: "AMD Docs", visitCount: 2, lastVisitedAt: 1000 },
      ]),
    };

    const host = new PaneHost({
      window,
      session: ses,
      publish: jest.fn(),
      blockedPorts: () => [],
      recentStore: { load: () => new Map(), save: jest.fn() },
      historyStore,
      importStatusStore,
      goneChats: new Set(),
      onToggleRequest: jest.fn(),
      onShowRequest: jest.fn(),
      openExternal: jest.fn(),
      onSignedInSitesChanged,
      chromeImporter,
    });

    expect(host.getImportStatus()).toEqual({
      lastImportedAt: null,
      profileDir: null,
      profileName: null,
      importedSiteCount: 0,
      historyImportedCount: 0,
    });

    await host.previewChromeLogins("dia:Default");
    await host.importChromeLogins(["google.com", "github.com"], "dia:Default");

    const afterCookies = host.getImportStatus();
    expect(afterCookies.lastImportedAt).toEqual(expect.any(Number));
    expect(afterCookies.profileDir).toBe("dia:Default");
    expect(afterCookies.profileName).toBe("Dia - Personal");
    expect(afterCookies.importedSiteCount).toBe(2);
    expect(afterCookies.historyImportedCount).toBe(0);
    expect(importStatusStore.save).toHaveBeenLastCalledWith(afterCookies);
    expect(onSignedInSitesChanged).toHaveBeenCalledTimes(1);

    // History-only import without a fresh preview preserves resolved profileName and triggers site refresh.
    const hostAfterRestart = new PaneHost({
      window,
      session: ses,
      publish: jest.fn(),
      blockedPorts: () => [],
      recentStore: { load: () => new Map(), save: jest.fn() },
      historyStore,
      importStatusStore,
      goneChats: new Set(),
      onToggleRequest: jest.fn(),
      onShowRequest: jest.fn(),
      openExternal: jest.fn(),
      onSignedInSitesChanged,
      chromeImporter,
    });

    await hostAfterRestart.importChromeLogins([], "dia:Default", { includeHistory: true });
    const afterHistory = hostAfterRestart.getImportStatus();
    expect(afterHistory.lastImportedAt).toEqual(expect.any(Number));
    expect(afterHistory.profileDir).toBe("dia:Default");
    expect(afterHistory.profileName).toBe("Dia - Personal");
    expect(afterHistory.importedSiteCount).toBe(2);
    expect(afterHistory.historyImportedCount).toBe(2);
    expect(onSignedInSitesChanged).toHaveBeenCalledTimes(2);

    // Switching to another profile without preview does not reuse the previous profile's display name.
    await hostAfterRestart.importChromeLogins(["github.com"], "Profile 9");
    const beforeFailure = hostAfterRestart.getImportStatus();
    expect(beforeFailure).toMatchObject({
      profileDir: "Profile 9",
      profileName: "Profile 9",
      importedSiteCount: 1,
      historyImportedCount: 2,
    });

    // A failed import leaves importStatus untouched and does not persist or broadcast a change.
    const saveCallsBeforeFail = importStatusStore.save.mock.calls.length;
    const notifyCallsBeforeFail = onSignedInSitesChanged.mock.calls.length;
    chromeImporter.importChromeSites.mockRejectedValueOnce(new Error("macOS Keychain access was cancelled."));
    await expect(hostAfterRestart.importChromeLogins(["google.com"], "dia:Default")).rejects.toThrow(/Keychain/);
    expect(hostAfterRestart.getImportStatus()).toEqual(beforeFailure);
    expect(importStatusStore.save).toHaveBeenCalledTimes(saveCallsBeforeFail);
    expect(onSignedInSitesChanged).toHaveBeenCalledTimes(notifyCallsBeforeFail);

    await hostAfterRestart.clearBrowsingData();
    const afterClear = hostAfterRestart.getImportStatus();
    expect(afterClear).toEqual({
      lastImportedAt: null,
      profileDir: null,
      profileName: null,
      importedSiteCount: 0,
      historyImportedCount: 0,
    });
    expect(importStatusStore.save).toHaveBeenLastCalledWith(afterClear);
  });

  test("fileImportStatusStore persists atomically with 0600 mode, validates fields, and wires IPC getImportStatus", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pane-import-status-"));
    try {
      const statusFile = path.join(dir, "browser-pane-import-status.json");
      const store = fileImportStatusStore(statusFile);
      expect(store.load()).toEqual({
        lastImportedAt: null,
        profileDir: null,
        profileName: null,
        importedSiteCount: 0,
        historyImportedCount: 0,
      });

      const sample = {
        lastImportedAt: 1712345678901,
        profileDir: "dia:Default",
        profileName: "Dia - Personal",
        importedSiteCount: 5,
        historyImportedCount: 120,
      };
      store.save(sample);
      expect(fs.statSync(statusFile).mode & 0o777).toBe(0o600);
      expect(fs.existsSync(`${statusFile}.tmp`)).toBe(false);
      expect(store.load()).toEqual(sample);

      fs.writeFileSync(
        statusFile,
        JSON.stringify({
          lastImportedAt: -10,
          profileDir: "",
          profileName: 42,
          importedSiteCount: "3",
          historyImportedCount: 1.5,
          extra: "ignored",
        })
      );
      expect(store.load()).toEqual({
        lastImportedAt: null,
        profileDir: null,
        profileName: null,
        importedSiteCount: 0,
        historyImportedCount: 0,
      });

      const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
      for (const bad of ["{bad json", JSON.stringify([1, 2, 3])]) {
        fs.writeFileSync(statusFile, bad);
        errorSpy.mockClear();
        expect(store.load()).toEqual({
          lastImportedAt: null,
          profileDir: null,
          profileName: null,
          importedSiteCount: 0,
          historyImportedCount: 0,
        });
        expect(errorSpy).toHaveBeenCalled();
      }
      errorSpy.mockRestore();
      fs.unlinkSync(statusFile);

      const safeStorage = {
        isEncryptionAvailable: () => true,
        encryptString: (plain) => Buffer.from(Buffer.from(plain, "utf8").reverse()),
        decryptString: (buf) => Buffer.from(buf).reverse().toString("utf8"),
      };
      const { ses } = makeMockSession();
      const window1 = new BrowserWindow();
      const service1 = createBrowserPaneService({
        ipcMain,
        session: ses,
        shell: { openExternal: jest.fn(() => Promise.resolve()) },
        safeStorage,
        userDataDir: dir,
        savePathFor: (name) => path.join("/dl", name),
        blockedPorts: () => [],
        devServers: { list: () => [], stop: jest.fn() },
      });
      const host1 = service1.attach(window1);
      host1.chromeImporter = {
        listImportableChromeSites: jest.fn(async () => ({
          supported: true,
          profiles: [{ dir: "dia:Default", name: "Dia - Personal", historyCount: 1 }],
          selectedProfile: "dia:Default",
          historyCount: 1,
          sites: [{ site: "github.com", label: "github.com", url: "https://github.com", cookieCount: 1, isGoogle: false }],
        })),
        importChromeSites: jest.fn(async () => ({
          ok: true,
          importedSites: ["github.com"],
          importedCookies: 1,
          skippedCookies: 0,
          hasGoogle: false,
        })),
        readImportableHistory: jest.fn(() => [
          { url: "https://github.com/amd/gaia", title: "GAIA", visitCount: 3, lastVisitedAt: 5000 },
        ]),
      };

      const invoke = (channel, sender, ...args) => ipcMain._handlers.get(channel)({ sender }, ...args);

      expect(() => invoke(CHANNELS.getImportStatus, { send: jest.fn() })).toThrow(/Only the GAIA window/);
      expect(await invoke(CHANNELS.getImportStatus, window1.webContents)).toEqual({
        lastImportedAt: null,
        profileDir: null,
        profileName: null,
        importedSiteCount: 0,
        historyImportedCount: 0,
      });

      await invoke(CHANNELS.previewChromeLogins, window1.webContents, "dia:Default");
      await invoke(CHANNELS.importChromeLogins, window1.webContents, ["github.com"], "dia:Default", {
        includeHistory: true,
      });

      const statusAfterImport = await invoke(CHANNELS.getImportStatus, window1.webContents);
      expect(statusAfterImport).toMatchObject({
        profileDir: "dia:Default",
        profileName: "Dia - Personal",
        importedSiteCount: 1,
        historyImportedCount: 1,
      });
      expect(statusAfterImport.lastImportedAt).toEqual(expect.any(Number));
      expect(fs.statSync(statusFile).mode & 0o777).toBe(0o600);

      // Simulate restart: a new service reading the same userDataDir restores importStatus & history.
      const window2 = new BrowserWindow();
      const service2 = createBrowserPaneService({
        ipcMain,
        session: ses,
        shell: { openExternal: jest.fn(() => Promise.resolve()) },
        safeStorage,
        userDataDir: dir,
        savePathFor: (name) => path.join("/dl", name),
        blockedPorts: () => [],
        devServers: { list: () => [], stop: jest.fn() },
      });
      service2.attach(window2);
      expect(await invoke(CHANNELS.getImportStatus, window2.webContents)).toEqual(statusAfterImport);

      await invoke(CHANNELS.clearData, window2.webContents);
      expect(await invoke(CHANNELS.getImportStatus, window2.webContents)).toEqual({
        lastImportedAt: null,
        profileDir: null,
        profileName: null,
        importedSiteCount: 0,
        historyImportedCount: 0,
      });
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  test("electron-builder.yml enables EnableCookieEncryption fuse and unpackaged runs refuse cookie import", async () => {
    const builderYml = fs.readFileSync(path.join(WEBUI, "electron-builder.yml"), "utf8");
    expect(builderYml).toMatch(/^\s*electronFuses:\s*\n(?:\s+#.*\n)*\s+enableCookieEncryption:\s*true\b/m);

    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pane-unpackaged-"));
    try {
      const safeStorage = {
        isEncryptionAvailable: () => true,
        encryptString: (plain) => Buffer.from(Buffer.from(plain, "utf8").reverse()),
        decryptString: (buf) => Buffer.from(buf).reverse().toString("utf8"),
      };
      const { ses } = makeMockSession();
      const win = new BrowserWindow();
      const service = createBrowserPaneService({
        ipcMain,
        session: ses,
        shell: { openExternal: jest.fn(() => Promise.resolve()) },
        safeStorage,
        isPackaged: false,
        userDataDir: dir,
        savePathFor: (name) => path.join("/dl", name),
        blockedPorts: () => [],
        devServers: { list: () => [], stop: jest.fn() },
      });
      const host = service.attach(win);
      host.chromeImporter = {
        listImportableChromeSites: jest.fn(),
        importChromeSites: jest.fn(),
        readImportableHistory: jest.fn(() => [
          { url: "https://amd.com/", title: "AMD", visitCount: 1, lastVisitedAt: 1000 },
        ]),
      };

      const invoke = (channel, sender, ...args) => ipcMain._handlers.get(channel)({ sender }, ...args);
      expect(() => invoke(CHANNELS.importChromeLogins, win.webContents, ["github.com"], "Default")).toThrow(
        /packaged GAIA app so cookies are stored encrypted/
      );
      expect(host.chromeImporter.importChromeSites).not.toHaveBeenCalled();

      // History-only import still works when unpackaged because safeStorage encrypts history at runtime.
      const historyRes = await invoke(CHANNELS.importChromeLogins, win.webContents, [], "Default", {
        includeHistory: true,
      });
      expect(historyRes.importedHistoryCount).toBe(1);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});
