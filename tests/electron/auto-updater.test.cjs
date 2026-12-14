// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Tests for auto-updater version-rollback additions (issue #1336).
 *
 * Covers:
 *   - listReleases(): reads the atom feed, filters, maps and marks isCurrent/isPinned
 *   - listReleases(): surfaces a structured error on fetch failure
 *   - installVersion(): setFeedURL with generic/tag path, pin persist, checkForUpdates
 *   - pin gating: init() sets autoDownload=false when a pin is present
 *   - clearPin(): autoDownload back to the autoUpdate setting, allowDowngrade=false, forward feed
 *   - updateMode: "ask" by default; Update now downloads; restart asks first; skip
 *   - getState() includes currentVersion and pinnedVersion
 *   - IPC handlers: invoked with bad input, they reject without side effects
 *
 * electron-updater is mapped via moduleNameMapper in package.json to
 * mocks/electron-updater.js — a module-level singleton MockAutoUpdater.
 * Tests reset its state in beforeEach.
 */

"use strict";

const os = require("os");
const path = require("path");
const fs = require("fs");

const electronMock = require("electron");

// init() requires the restart check main.cjs passes; these tests never reach it.
const INIT_OPTIONS = { confirmRestart: async () => true };

// The mock is provided by moduleNameMapper → mocks/electron-updater.js.
// Grab the singleton so we can inspect/reset it per test.
const { autoUpdater: mockAutoUpdaterInstance } = require("electron-updater");
const {
  fetchedUrls,
  httpResponse,
  manifestName,
  refuseFetch,
  release,
  serveReleases,
} = require("./_helpers/github-releases.cjs");

// ── Helpers ──────────────────────────────────────────────────────────────────

let tmpHome;

beforeEach(() => {
  tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-test-"));
  jest.spyOn(os, "homedir").mockReturnValue(tmpHome);
  jest.clearAllMocks();
  mockAutoUpdaterInstance.removeAllListeners();
  mockAutoUpdaterInstance.autoDownload = true;
  mockAutoUpdaterInstance.allowDowngrade = false;
  mockAutoUpdaterInstance._feedURL = null;
  delete process.env.GAIA_DISABLE_UPDATE;
  delete process.env.FLATPAK_ID;
  delete process.env.GAIA_UPDATE_PRERELEASE;
  delete process.env.GAIA_UPDATE_FEED_URL;
  refuseFetch();
});

afterEach(() => {
  // destroy() clears init()'s check timers — leaked, they keep Jest alive.
  for (const m of loadedModules) {
    try {
      m.destroy();
    } catch {}
  }
  loadedModules = [];
  try {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  } catch {}
});

let loadedModules = [];

function loadModule() {
  let m;
  jest.isolateModules(() => {
    m = require("../../src/gaia/apps/webui/services/auto-updater.cjs");
  });
  loadedModules.push(m);
  return m;
}

function makeMockWindow() {
  const win = new electronMock.BrowserWindow();
  win.isDestroyed = jest.fn(() => false);
  return win;
}

// A check that finds a release, the way electron-updater reports one.
async function offerRelease() {
  mockAutoUpdaterInstance.emit("update-available", { version: "0.20.0" });
  return null;
}

function writeUpdateConfig(cfg) {
  const dir = path.join(tmpHome, ".gaia");
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, "update-config.json"), JSON.stringify(cfg));
}

function readUpdateConfig() {
  return JSON.parse(
    fs.readFileSync(path.join(tmpHome, ".gaia", "update-config.json"), "utf8")
  );
}

// ── Tests: listReleases ────────────────────────────────────────────────────────

describe("listReleases()", () => {
  // listReleases is a pure async function that uses global fetch and app.getVersion()
  // It works even outside of init() context.

  test("returns releases newest-first with isCurrent marking", async () => {
    const mod = loadModule();

    // Newest first, as the feed lists them. The mapped result must preserve
    // that order index-for-index.
    const orderedVersions = ["0.21.0", "0.20.0", "0.19.0", "0.18.0"];
    serveReleases(orderedVersions.map((v) => release(`v${v}`)));
    electronMock.app.getVersion = jest.fn(() => "0.21.0");

    const result = await mod.listReleases();
    expect(Array.isArray(result)).toBe(true);
    expect(result.length).toBe(orderedVersions.length);

    // Newest-first order preserved index-for-index.
    expect(result.map((r) => r.version)).toEqual(orderedVersions);

    // isCurrent marks only the running version.
    expect(result[0].tag).toBe("v0.21.0");
    expect(result[0].isCurrent).toBe(true);
    expect(result.slice(1).every((r) => r.isCurrent === false)).toBe(true);
  });

  test("checks at most 8 releases at once", async () => {
    const mod = loadModule();
    const versions = Array.from({ length: 20 }, (_, i) => `v0.${40 - i}.0`);
    serveReleases(versions.map((v) => release(v)));
    const served = global.fetch;
    let inFlight = 0;
    let most = 0;
    global.fetch = jest.fn(async (url, options) => {
      if (!String(url).includes("/releases/download/")) return served(url, options);
      inFlight += 1;
      most = Math.max(most, inFlight);
      await new Promise((resolve) => setTimeout(resolve, 5));
      inFlight -= 1;
      return served(url, options);
    });
    electronMock.app.getVersion = jest.fn(() => "0.21.0");

    const result = await mod.listReleases();
    expect(result.map((r) => r.tag)).toEqual(versions.slice(0, 10));
    expect(most).toBe(8);
  });

  test("leaves out tags that aren't app releases", async () => {
    // Opted in, or the "-" in the tag would hide it as a candidate.
    process.env.GAIA_UPDATE_PRERELEASE = "1";
    const mod = loadModule();
    serveReleases([release("agent-pkg-gaia-v0.3.3"), release("v0.21.0")]);
    electronMock.app.getVersion = jest.fn(() => "0.20.0");

    const result = await mod.listReleases();
    expect(result.map((r) => r.tag)).toEqual(["v0.21.0"]);
  });

  test("filters out prereleases when not opted in", async () => {
    const mod = loadModule();
    delete process.env.GAIA_UPDATE_PRERELEASE;

    serveReleases([release("v0.22.0-rc1"), release("v0.21.0")]);
    electronMock.app.getVersion = jest.fn(() => "0.20.0");

    const result = await mod.listReleases();
    expect(result.map((r) => r.tag)).toEqual(["v0.21.0"]);
  });

  test("leaves out a release this platform can't install", async () => {
    const mod = loadModule();
    serveReleases([release("v0.22.0", { installer: false }), release("v0.21.0")]);
    electronMock.app.getVersion = jest.fn(() => "0.20.0");

    const result = await mod.listReleases();
    expect(result.map((r) => r.tag)).toEqual(["v0.21.0"]);
  });

  test("surfaces a structured error object (not []) on fetch failure", async () => {
    const mod = loadModule();

    global.fetch = jest.fn().mockRejectedValue(new Error("ENOTFOUND"));

    const result = await mod.listReleases();
    // Must NOT return an empty array — must surface the error
    expect(Array.isArray(result)).toBe(false);
    expect(result).toHaveProperty("error");
    expect(typeof result.error).toBe("string");
    expect(result.error.toLowerCase()).toContain("github");
  });

  test("surfaces a structured error on non-200 response", async () => {
    const mod = loadModule();

    serveReleases([], { respond: () => httpResponse(403) });

    const result = await mod.listReleases();
    expect(Array.isArray(result)).toBe(false);
    expect(result).toHaveProperty("error");
  });

  test("a 500 on one release's manifest is an error, not a shorter list", async () => {
    const mod = loadModule();
    serveReleases([release("v0.22.0"), release("v0.21.0")], {
      respond: (url) => (url.endsWith(`/v0.21.0/${manifestName()}`) ? httpResponse(500) : undefined),
    });

    const result = await mod.listReleases();
    expect(result.error).toMatch(/HTTP 500/);
  });

  test("maps release fields correctly", async () => {
    const mod = loadModule();

    serveReleases([release("v0.21.0", { published: "2026-06-01T00:00:00Z" })]);
    electronMock.app.getVersion = jest.fn(() => "0.19.0");

    const result = await mod.listReleases();
    expect(Array.isArray(result)).toBe(true);
    const r = result.find((x) => x.tag === "v0.21.0");
    expect(r).toBeDefined();
    expect(r.tag).toBe("v0.21.0");
    expect(r.version).toBe("0.21.0");
    expect(r.date).toBe("2026-06-01T00:00:00Z");
    expect(r.notesUrl).toBe("https://github.com/amd/gaia/releases/tag/v0.21.0");
    expect(r.isCurrent).toBe(false);
    expect(typeof r.isPinned).toBe("boolean");
  });

  test("caps the list to the 10 most-recent installable releases", async () => {
    const mod = loadModule();

    // 15 installable releases, newest-first.
    const versions = Array.from({ length: 15 }, (_, i) => `0.${30 - i}.0`);
    serveReleases(versions.map((v) => release(`v${v}`)));
    electronMock.app.getVersion = jest.fn(() => "0.30.0");

    const result = await mod.listReleases();
    expect(Array.isArray(result)).toBe(true);
    // Display cap: only the 10 newest are returned; older remain reachable
    // via the "browse all on GitHub" link in the picker.
    expect(result.length).toBe(10);
    expect(result.map((r) => r.version)).toEqual(versions.slice(0, 10));
  });

  test("reads further feed pages, so a run of candidates can't hide older finals", async () => {
    const mod = loadModule();
    const candidates = Array.from({ length: 10 }, (_, i) => release(`v0.26.0-rc${10 - i}`));
    const finals = Array.from({ length: 12 }, (_, i) => release(`v0.25.${11 - i}`));
    serveReleases([...candidates, ...finals]);
    electronMock.app.getVersion = jest.fn(() => "0.25.0");

    const result = await mod.listReleases();

    expect(fetchedUrls()).toContain(
      "https://github.com/amd/gaia/releases.atom?after=v0.26.0-rc1"
    );
    expect(fetchedUrls().filter((url) => url.includes(".atom"))).toHaveLength(3);
    expect(result.map((r) => r.tag)).toEqual(finals.slice(0, 10).map((r) => r.tag));
  });
});

// ── Tests: installVersion ──────────────────────────────────────────────────────

describe("installVersion()", () => {
  test("sets allowDowngrade=true, calls setFeedURL with generic provider pointing to tag folder", async () => {
    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    const checkSpy = jest
      .spyOn(mockAutoUpdaterInstance, "checkForUpdates")
      .mockImplementation(offerRelease);

    await mod.installVersion("v0.20.0");

    expect(mockAutoUpdaterInstance.allowDowngrade).toBe(true);
    expect(mockAutoUpdaterInstance._feedURL).not.toBeNull();
    expect(mockAutoUpdaterInstance._feedURL.provider).toBe("generic");
    expect(mockAutoUpdaterInstance._feedURL.url).toContain("/releases/download/v0.20.0/");
    expect(checkSpy).toHaveBeenCalled();
  });

  test("persists the pin to ~/.gaia/update-config.json", async () => {
    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockImplementation(offerRelease);

    await mod.installVersion("v0.20.0");

    const configPath = path.join(tmpHome, ".gaia", "update-config.json");
    expect(fs.existsSync(configPath)).toBe(true);
    const config = JSON.parse(fs.readFileSync(configPath, "utf8"));
    expect(config.pinnedVersion).toBe("v0.20.0");
  });

  test("aborts (throws) and does NOT touch the feed/check when the pin write fails", async () => {
    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    // Reset feed state captured during init() so we can assert it stays put.
    mockAutoUpdaterInstance._feedURL = null;
    mockAutoUpdaterInstance.allowDowngrade = false;

    const checkSpy = jest
      .spyOn(mockAutoUpdaterInstance, "checkForUpdates")
      .mockResolvedValue(null);
    const setFeedSpy = jest.spyOn(mockAutoUpdaterInstance, "setFeedURL");

    // Force the pin write to fail.
    const writeSpy = jest
      .spyOn(fs, "writeFileSync")
      .mockImplementation(() => {
        throw new Error("EACCES: permission denied");
      });

    await expect(mod.installVersion("v0.20.0")).rejects.toThrow(
      /Failed to persist version pin — rollback aborted/
    );

    // The download/feed must NOT have been touched — AC2 stays intact.
    expect(setFeedSpy).not.toHaveBeenCalled();
    expect(checkSpy).not.toHaveBeenCalled();
    expect(mockAutoUpdaterInstance.allowDowngrade).toBe(false);
    expect(mockAutoUpdaterInstance._feedURL).toBeNull();

    writeSpy.mockRestore();
  });

  test("throws a busy error when a check is already in progress", async () => {
    // A configured feed so checkForUpdates() reaches electron-updater without
    // a GitHub lookup.
    process.env.GAIA_UPDATE_FEED_URL = "https://updates.example.com/gaia";
    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    // Hold checkForUpdates open so the module-level guard stays set while we
    // fire a second (rollback) check.
    let release;
    const gate = new Promise((resolve) => {
      release = resolve;
    });
    jest
      .spyOn(mockAutoUpdaterInstance, "checkForUpdates")
      .mockImplementation(() => gate);

    // Start a normal check (does not await) so checkInProgress flips true.
    const firstCheck = mod.checkForUpdates();

    await expect(mod.installVersion("v0.20.0")).rejects.toThrow(
      /already in progress/i
    );

    // Let the first check finish to avoid a dangling promise.
    release(null);
    await firstCheck;
  });
});

// ── Tests: pin gating at init ─────────────────────────────────────────────────

describe("pin gating", () => {
  test("init() sets autoDownload=false when a pin exists in update-config.json", () => {
    // Write a pin file before loading
    const gaiaDirPath = path.join(tmpHome, ".gaia");
    fs.mkdirSync(gaiaDirPath, { recursive: true });
    fs.writeFileSync(
      path.join(gaiaDirPath, "update-config.json"),
      JSON.stringify({ pinnedVersion: "v0.20.0" })
    );

    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    expect(mockAutoUpdaterInstance.autoDownload).toBe(false);
  });

  test("with nothing saved, updates download by themselves but never install unasked", () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mod.getState()).toMatchObject({ updateMode: "ask", skippedVersion: null, includePrereleases: false });
    expect(mockAutoUpdaterInstance.autoDownload).toBe(true);
    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(false);
    expect(mockAutoUpdaterInstance.allowPrerelease).toBe(false);
  });

  test("automatic downloads and installs on quit", () => {
    writeUpdateConfig({ autoUpdate: true });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mod.getState().updateMode).toBe("auto");
    expect(mockAutoUpdaterInstance.autoDownload).toBe(true);
    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(true);
  });

  test("manual downloads nothing by itself", () => {
    writeUpdateConfig({ updateMode: "manual", autoUpdate: false });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mod.getState().updateMode).toBe("manual");
    expect(mockAutoUpdaterInstance.autoDownload).toBe(false);
    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(false);
  });

  // The Terminal UI reads and writes only autoUpdate.
  test.each([
    ["turned on in the Terminal UI over manual", { updateMode: "manual", autoUpdate: true }, "auto"],
    ["turned off in the Terminal UI", { updateMode: "auto", autoUpdate: false }, "ask"],
    ["turned off in the Terminal UI with manual saved", { updateMode: "manual", autoUpdate: false }, "manual"],
    ["off from before the modes existed", { autoUpdate: false }, "ask"],
    ["a mode this version doesn't know", { updateMode: "nightly" }, "ask"],
  ])("auto-update %s reads as the right mode", (_label, saved, mode) => {
    writeUpdateConfig(saved);
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mod.getState().updateMode).toBe(mode);
  });

  test("a pin keeps autoDownload off even with autoUpdate saved", () => {
    writeUpdateConfig({ autoUpdate: true, pinnedVersion: "v0.20.0" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mockAutoUpdaterInstance.autoDownload).toBe(false);
  });
});

// ── Tests: auto-update preference and "Update now" ────────────────────────────

describe("installVersion with auto-update and failures", () => {
  test("with auto-update on, the exact version downloads once, not twice", async () => {
    writeUpdateConfig({ autoUpdate: true });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    let autoDownloadDuringCheck;
    jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockImplementation(async () => {
      autoDownloadDuringCheck = mockAutoUpdaterInstance.autoDownload;
      return offerRelease();
    });
    const downloadSpy = jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate");

    await mod.installVersion("v0.20.0");

    expect(autoDownloadDuringCheck).toBe(false);
    expect(downloadSpy).toHaveBeenCalledTimes(1);
  });

  test("a release with no installer leaves the app unpinned", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockResolvedValue(null);

    await expect(mod.installVersion("v0.20.0")).rejects.toThrow(/no installer.*not paused/s);
    expect(mod.getState().pinnedVersion).toBeNull();
    expect(readUpdateConfig().pinnedVersion).toBeNull();
  });

  test("a failed download keeps the earlier pin, not the new one", async () => {
    writeUpdateConfig({ pinnedVersion: "v0.19.0" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockImplementation(offerRelease);
    jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate").mockRejectedValueOnce(new Error("net down"));

    await expect(mod.installVersion("v0.20.0")).rejects.toThrow(/net down.*Still pinned to v0\.19\.0/s);
    expect(mod.getState().pinnedVersion).toBe("v0.19.0");
    expect(readUpdateConfig().pinnedVersion).toBe("v0.19.0");
    expect(mockAutoUpdaterInstance._feedURL).toEqual({
      provider: "generic",
      url: "https://github.com/amd/gaia/releases/download/v0.19.0/",
      useMultipleRangeRequest: false,
    });
  });
});

describe("setUpdateMode / downloadUpdate / restart", () => {
  test("set-mode persists the choice, mirrors it for the Terminal UI, and keeps other keys", async () => {
    writeUpdateConfig({ feedUrl: "https://updates.example.com/gaia" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    const state = await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "auto");

    expect(state.updateMode).toBe("auto");
    expect(mockAutoUpdaterInstance.autoDownload).toBe(true);
    expect(readUpdateConfig()).toEqual({
      feedUrl: "https://updates.example.com/gaia",
      updateMode: "auto",
      autoUpdate: true,
    });

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "manual");
    expect(readUpdateConfig()).toMatchObject({ updateMode: "manual", autoUpdate: false });
    await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "ask");
    expect(readUpdateConfig()).toMatchObject({ updateMode: "ask", autoUpdate: false });
  });

  test.each([["yes"], [true], [undefined]])("set-mode rejects %p without writing", async (mode) => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    await expect(electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", mode)).rejects.toThrow(
      /one of ask, auto, manual/
    );
    expect(fs.existsSync(pinFilePath())).toBe(false);
    expect(mod.getState().updateMode).toBe("ask");
  });

  test("choosing to be asked while an update is offered downloads it, and a quit still won't install it", async () => {
    writeUpdateConfig({ updateMode: "manual" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const downloadSpy = jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate");
    serveReleases([]);
    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "ask");

    expect(downloadSpy).toHaveBeenCalledTimes(1);
    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(false);
  });

  test.each([["available"], ["downloading"]])(
    "changing the mode while an update is %s starts no second check",
    async (status) => {
      writeUpdateConfig({ updateMode: "manual" });
      const mod = loadModule();
      mod.init(makeMockWindow(), INIT_OPTIONS);
      const checkSpy = jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockResolvedValue(null);
      // The download stays in flight, as a real one would.
      jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate").mockImplementation(async () => {
        mockAutoUpdaterInstance.emit("download-progress", { percent: 5 });
        return [];
      });
      serveReleases([]);
      mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });
      if (status === "downloading") mockAutoUpdaterInstance.emit("download-progress", { percent: 5 });

      const state = await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "ask");

      expect(state.status).toBe("downloading");
      expect(checkSpy).not.toHaveBeenCalled();
    }
  );

  test("choosing a mode that downloads doesn't download past a pin", async () => {
    writeUpdateConfig({ updateMode: "manual", pinnedVersion: "v0.25.0" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const downloadSpy = jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate");
    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });

    await mod.setUpdateMode("auto");

    expect(downloadSpy).not.toHaveBeenCalled();
    expect(mockAutoUpdaterInstance.autoDownload).toBe(false);
  });

  test("in manual, a found update is offered, not downloaded", async () => {
    writeUpdateConfig({ updateMode: "manual" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const downloadSpy = jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate");

    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });

    expect(mod.getState()).toMatchObject({ status: "available", version: "0.26.0" });
    expect(downloadSpy).not.toHaveBeenCalled();
  });

  test("download (Update now) downloads the offered update", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const downloadSpy = jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate");
    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });

    const state = await electronMock.ipcMain.simulateInvoke("gaia:update:download");

    expect(downloadSpy).toHaveBeenCalledTimes(1);
    expect(state.status).toBe("downloading");
  });

  test("download with nothing offered fails loudly", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    await expect(electronMock.ipcMain.simulateInvoke("gaia:update:download")).rejects.toThrow(
      /No update is waiting/
    );
  });

  test("turning auto-update on while an update is offered starts the download", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const downloadSpy = jest.spyOn(mockAutoUpdaterInstance, "downloadUpdate");
    serveReleases([]);
    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "auto");

    expect(downloadSpy).toHaveBeenCalledTimes(1);
  });

  test("a refusal reaches the window with its code, for the UI to translate", async () => {
    const statfs = jest
      .spyOn(fs.promises, "statfs")
      .mockResolvedValue({ bavail: 100, bsize: 1024 * 1024 });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    mockAutoUpdaterInstance.emit("update-downloaded", { version: "0.26.0" });
    await new Promise((r) => setImmediate(r));

    const err = await electronMock.ipcMain.simulateInvoke("gaia:update:restart").catch((e) => e);
    const coded = JSON.parse(err.message.slice(err.message.indexOf("{")));
    expect(coded).toMatchObject({ code: "diskSpace", params: { need: "1 GB", free: "100 MB" } });
    expect(coded.message).toMatch(/needs about 1 GB free/);
    statfs.mockRestore();
  });

  test("restart with nothing downloaded fails loudly", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const quitSpy = jest.spyOn(mockAutoUpdaterInstance, "quitAndInstall");

    await expect(electronMock.ipcMain.simulateInvoke("gaia:update:restart")).rejects.toThrow(
      /No downloaded update/
    );
    expect(quitSpy).not.toHaveBeenCalled();
  });

  test("restart installs a downloaded update, and asks about running work first", async () => {
    const confirmRestart = jest.fn().mockResolvedValue(false);
    const mod = loadModule();
    mod.init(makeMockWindow(), { confirmRestart });
    const quitSpy = jest.spyOn(mockAutoUpdaterInstance, "quitAndInstall");
    mockAutoUpdaterInstance.emit("update-downloaded", { version: "0.26.0" });
    await new Promise((r) => setImmediate(r));
    expect(mod.getState().status).toBe("downloaded");

    await electronMock.ipcMain.simulateInvoke("gaia:update:restart");
    expect(quitSpy).not.toHaveBeenCalled();

    confirmRestart.mockResolvedValue(true);
    await electronMock.ipcMain.simulateInvoke("gaia:update:restart");
    expect(quitSpy).toHaveBeenCalledWith(true, true);
  });
});

describe("release candidates (setIncludePrereleases)", () => {
  const rc = release("v0.27.0-rc1");
  const final = release("v0.26.0");

  test("off by default, and RCs stay out of the version list", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    serveReleases([rc, final]);

    expect(mod.getState().includePrereleases).toBe(false);
    expect(mockAutoUpdaterInstance.allowPrerelease).toBe(false);
    const tags = (await mod.listReleases()).map((r) => r.tag);
    expect(tags).toEqual(["v0.26.0"]);
  });

  test("turning it on needs no auto-update, saves it, and lets RCs through", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    serveReleases([rc, final]);

    const state = await electronMock.ipcMain.simulateInvoke(
      "gaia:update:set-include-prereleases",
      true
    );

    expect(state.includePrereleases).toBe(true);
    expect(state.updateMode).toBe("ask");
    expect(mockAutoUpdaterInstance.allowPrerelease).toBe(true);
    // A channel, not an install trigger: nothing installs unasked.
    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(false);
    expect(readUpdateConfig()).toEqual({ includePrereleases: true });
    const tags = (await mod.listReleases()).map((r) => r.tag);
    expect(tags).toEqual(["v0.27.0-rc1", "v0.26.0"]);
  });

  test("turning it on checks at once, so the newest candidate shows up", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const checkSpy = jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockResolvedValue(null);
    serveReleases([rc, final]);

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-include-prereleases", true);

    expect(checkSpy).toHaveBeenCalledTimes(1);
    expect(mockAutoUpdaterInstance._feedURL.url).toContain("/download/v0.27.0-rc1/");
  });

  test("turning it off changes the setting and starts no check", async () => {
    writeUpdateConfig({ includePrereleases: true });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const checkSpy = jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockResolvedValue(null);
    serveReleases([rc, final]);

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-include-prereleases", false);

    expect(checkSpy).not.toHaveBeenCalled();
    expect(global.fetch).not.toHaveBeenCalled();
  });

  test("turning auto-update on checks at once; turning it off doesn't", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const checkSpy = jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates").mockResolvedValue(null);
    serveReleases([final]);

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "auto");
    expect(checkSpy).toHaveBeenCalledTimes(1);

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "manual");
    expect(checkSpy).toHaveBeenCalledTimes(1);
  });

  test("turning auto-update off keeps the release-candidate channel", async () => {
    writeUpdateConfig({ autoUpdate: true, includePrereleases: true });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    expect(mockAutoUpdaterInstance.allowPrerelease).toBe(true);

    await electronMock.ipcMain.simulateInvoke("gaia:update:set-mode", "manual");

    expect(mockAutoUpdaterInstance.autoDownload).toBe(false);
    expect(mockAutoUpdaterInstance.allowPrerelease).toBe(true);
    expect(readUpdateConfig().includePrereleases).toBe(true);
  });

  test("a release-candidate build lists candidates without opting in", async () => {
    jest.spyOn(electronMock.app, "getVersion").mockReturnValue("0.26.1-rc.2");
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    serveReleases([rc, final]);

    expect(mod.getState().includePrereleases).toBe(false);
    expect(mockAutoUpdaterInstance.allowPrerelease).toBe(true);
    const tags = (await mod.listReleases()).map((r) => r.tag);
    expect(tags).toEqual(["v0.27.0-rc1", "v0.26.0"]);
  });

  test("a non-boolean is refused without writing", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    await expect(
      electronMock.ipcMain.simulateInvoke("gaia:update:set-include-prereleases", "yes")
    ).rejects.toThrow(/expects true or false/);
    expect(fs.existsSync(pinFilePath())).toBe(false);
  });
});

// ── Tests: skipping an offered update ─────────────────────────────────────────

describe("skipUpdate()", () => {
  const skip = () => electronMock.ipcMain.simulateInvoke("gaia:update:skip");

  test("saves the offered version and keeps offering it", async () => {
    writeUpdateConfig({ feedUrl: "https://updates.example.com/gaia" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });

    const state = await skip();

    expect(state).toMatchObject({ status: "available", version: "0.26.0", skippedVersion: "0.26.0" });
    expect(readUpdateConfig()).toEqual({
      feedUrl: "https://updates.example.com/gaia",
      skippedVersion: "0.26.0",
    });
  });

  test("a skipped version that isn't text is ignored", () => {
    writeUpdateConfig({ skippedVersion: 1 });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mod.getState().skippedVersion).toBeNull();
  });

  test("is remembered by the next launch", () => {
    writeUpdateConfig({ skippedVersion: "0.26.0" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mod.getState().skippedVersion).toBe("0.26.0");
  });

  test("a skipped download the user had asked for no longer installs on quit", async () => {
    writeUpdateConfig({ updateMode: "manual" });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });
    await mod.downloadUpdate();
    mockAutoUpdaterInstance.emit("update-downloaded", { version: "0.26.0" });
    await new Promise((r) => setImmediate(r));
    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(true);

    await skip();

    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(false);
    expect(mod.installsOnQuit()).toBe(false);
    expect(mod.getState().status).toBe("downloaded");
  });

  test("in automatic, a quit still installs a skipped update", async () => {
    writeUpdateConfig({ autoUpdate: true });
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    mockAutoUpdaterInstance.emit("update-downloaded", { version: "0.26.0" });
    await new Promise((r) => setImmediate(r));

    await skip();

    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(true);
  });

  test("with nothing on offer fails loudly and saves nothing", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    await expect(skip()).rejects.toThrow(/No update is on offer to skip/);
    expect(fs.existsSync(pinFilePath())).toBe(false);
  });

  test("a skip that can't be saved says so and is not shown as skipped", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    mockAutoUpdaterInstance.emit("update-available", { version: "0.26.0" });
    fs.mkdirSync(path.dirname(pinFilePath()), { recursive: true });
    fs.writeFileSync(pinFilePath(), "{not json");

    await expect(skip()).rejects.toThrow(/Couldn't save the skipped version/);
    expect(mod.getState().skippedVersion).toBeNull();
  });
});

// ── Tests: clearPin ────────────────────────────────────────────────────────────

describe("clearPin()", () => {
  test("returns autoDownload to the update mode's, allowDowngrade=false, restores the R2 forward feed, clears pin file", () => {
    // A configured R2 forward feed is what resume restores to (#1724).
    process.env.GAIA_UPDATE_FEED_URL = "https://updates.example.com/gaia";

    // Write a pin
    const gaiaDirPath = path.join(tmpHome, ".gaia");
    fs.mkdirSync(gaiaDirPath, { recursive: true });
    fs.writeFileSync(
      path.join(gaiaDirPath, "update-config.json"),
      JSON.stringify({ pinnedVersion: "v0.20.0" })
    );

    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    // Confirm pin is active
    expect(mockAutoUpdaterInstance.autoDownload).toBe(false);

    mod.clearPin();

    expect(mockAutoUpdaterInstance.autoDownload).toBe(true);
    expect(mockAutoUpdaterInstance.autoInstallOnAppQuit).toBe(false);
    expect(mockAutoUpdaterInstance.allowDowngrade).toBe(false);
    // Feed should be restored to the generic R2 forward channel.
    expect(mockAutoUpdaterInstance._feedURL).not.toBeNull();
    expect(mockAutoUpdaterInstance._feedURL.provider).toBe("generic");
    expect(mockAutoUpdaterInstance._feedURL.url).toBe(
      "https://updates.example.com/gaia"
    );
    expect(mockAutoUpdaterInstance._feedURL.channel).toBe("latest");

    // Pin file should be cleared (feedUrl, if any, preserved).
    const configPath = path.join(gaiaDirPath, "update-config.json");
    const config = JSON.parse(fs.readFileSync(configPath, "utf8"));
    expect(config.pinnedVersion).toBeNull();
  });
});

// ── Tests: getState additions ──────────────────────────────────────────────────

describe("getState() extended state", () => {
  test("includes currentVersion and pinnedVersion fields", () => {
    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    const state = mod.getState();
    expect(state).toHaveProperty("currentVersion");
    expect(state).toHaveProperty("pinnedVersion");
  });

  test("pinnedVersion reflects a persisted pin", () => {
    const gaiaDirPath = path.join(tmpHome, ".gaia");
    fs.mkdirSync(gaiaDirPath, { recursive: true });
    fs.writeFileSync(
      path.join(gaiaDirPath, "update-config.json"),
      JSON.stringify({ pinnedVersion: "v0.20.0" })
    );

    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    const state = mod.getState();
    expect(state.pinnedVersion).toBe("v0.20.0");
  });

  test("with GAIA_DISABLE_UPDATE=1, Settings gets the version and the disabled status", async () => {
    process.env.GAIA_DISABLE_UPDATE = "1";
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    const state = await electronMock.ipcMain.simulateInvoke("gaia:update:get-status");
    expect(state.status).toBe(mod.STATES.DISABLED);
    expect(state.disabledReason).toBe("env");
    expect(state.currentVersion).toBe(electronMock.app.getVersion());
    expect(electronMock.ipcMain._handlers.has("gaia:update:check")).toBe(false);

    mod.destroy();
    expect(electronMock.ipcMain._handlers.has("gaia:update:get-status")).toBe(false);
  });

  test("a Flatpak never updates itself, and Settings is told that is why", async () => {
    process.env.FLATPAK_ID = "ai.amd.gaia";
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    const state = await electronMock.ipcMain.simulateInvoke("gaia:update:get-status");
    expect(state.status).toBe(mod.STATES.DISABLED);
    expect(state.disabledReason).toBe("flatpak");
    expect(state.currentVersion).toBe(electronMock.app.getVersion());
    expect(electronMock.ipcMain._handlers.has("gaia:update:check")).toBe(false);
    expect(mockAutoUpdaterInstance.checkForUpdates).not.toHaveBeenCalled();
  });
});

// ── Tests: IPC handler registration ───────────────────────────────────────────

describe("IPC handler registration", () => {
  test("removes every update IPC handler on destroy", () => {
    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);
    mod.destroy();

    expect(electronMock.ipcMain._handlers.has("gaia:update:get-status")).toBe(false);
    expect(electronMock.ipcMain._handlers.has("gaia:update:check")).toBe(false);
    expect(electronMock.ipcMain._handlers.has("gaia:update:list-releases")).toBe(false);
    expect(electronMock.ipcMain._handlers.has("gaia:update:install-version")).toBe(false);
    expect(electronMock.ipcMain._handlers.has("gaia:update:resume")).toBe(false);
  });
});

// ── Tests: resume IPC handler ──────────────────────────────────────────────────

describe("gaia:update:resume IPC", () => {
  test("resume handler calls clearPin and returns updated state", async () => {
    const gaiaDirPath = path.join(tmpHome, ".gaia");
    fs.mkdirSync(gaiaDirPath, { recursive: true });
    fs.writeFileSync(
      path.join(gaiaDirPath, "update-config.json"),
      JSON.stringify({ pinnedVersion: "v0.20.0" })
    );

    const mod = loadModule();
    const win = makeMockWindow();
    mod.init(win, INIT_OPTIONS);

    const result = await electronMock.ipcMain.simulateInvoke("gaia:update:resume");
    expect(result).toHaveProperty("pinnedVersion", null);
    expect(mockAutoUpdaterInstance.autoDownload).toBe(true);
  });
});

// ── Tests: IPC handlers invoked from the renderer ─────────────────────────────

function invoke(channel, ...args) {
  return electronMock.ipcMain.simulateInvoke(channel, ...args);
}

function pinFilePath() {
  return path.join(tmpHome, ".gaia", "update-config.json");
}

describe("gaia:update:install-version IPC tag validation", () => {
  let checkSpy;
  let setFeedSpy;

  beforeEach(() => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    mockAutoUpdaterInstance._feedURL = null;
    mockAutoUpdaterInstance.allowDowngrade = false;
    checkSpy = jest
      .spyOn(mockAutoUpdaterInstance, "checkForUpdates")
      .mockImplementation(offerRelease);
    setFeedSpy = jest.spyOn(mockAutoUpdaterInstance, "setFeedURL");
  });

  test.each([
    ["path traversal", "v0.20.0/../../../evil"],
    ["leading traversal", "../v0.20.0"],
    ["missing v prefix", "0.20.0"],
    ["missing patch", "v0.20"],
    ["four components", "v0.20.0.1"],
    ["channel name", "latest"],
    ["trailing newline", "v0.20.0\n"],
    ["trailing space", "v0.20.0 "],
    ["slash in suffix", "v0.20.0-rc/1"],
    ["query string", "v0.20.0?x=1"],
    ["absolute URL", "https://evil.example/v0.20.0"],
    ["empty string", ""],
    ["null", null],
    ["undefined", undefined],
    ["number", 20],
    ["object", { tag: "v0.20.0" }],
    ["array", ["v0.20.0"]],
  ])("rejects a malformed tag (%s) without pinning or touching the feed", async (_label, tag) => {
    await expect(invoke("gaia:update:install-version", tag)).rejects.toThrow(
      /Invalid release tag/
    );

    expect(setFeedSpy).not.toHaveBeenCalled();
    expect(checkSpy).not.toHaveBeenCalled();
    expect(mockAutoUpdaterInstance.allowDowngrade).toBe(false);
    expect(fs.existsSync(pinFilePath())).toBe(false);
    const status = await invoke("gaia:update:get-status");
    expect(status.pinnedVersion).toBeNull();
  });

  test("accepts a prerelease tag and points the feed at that release folder", async () => {
    const state = await invoke("gaia:update:install-version", "v0.21.0-rc.1");

    expect(state.pinnedVersion).toBe("v0.21.0-rc.1");
    expect(mockAutoUpdaterInstance._feedURL).toEqual({
      provider: "generic",
      url: "https://github.com/amd/gaia/releases/download/v0.21.0-rc.1/",
      useMultipleRangeRequest: false,
    });
    expect(checkSpy).toHaveBeenCalledTimes(1);
  });

  test("a rejected tag does not clear an existing pin", async () => {
    await invoke("gaia:update:install-version", "v0.20.0");
    await expect(invoke("gaia:update:install-version", "v0.19.0/..")).rejects.toThrow(
      /Invalid release tag/
    );

    const status = await invoke("gaia:update:get-status");
    expect(status.pinnedVersion).toBe("v0.20.0");
    expect(JSON.parse(fs.readFileSync(pinFilePath(), "utf8")).pinnedVersion).toBe(
      "v0.20.0"
    );
  });
});

describe("gaia:update:check IPC", () => {
  test("with no feed configured, says so when no release has an update for this platform", async () => {
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const checkSpy = jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates");
    serveReleases([]);

    const state = await invoke("gaia:update:check");

    expect(state.status).toBe("no-channel");
    expect(state.error).toMatch(/download an installer/);
    expect(checkSpy).not.toHaveBeenCalled();
  });

  test("a failing check surfaces the error in the returned state", async () => {
    process.env.GAIA_UPDATE_FEED_URL = "https://updates.example.com/gaia";
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    jest
      .spyOn(mockAutoUpdaterInstance, "checkForUpdates")
      .mockRejectedValue(new Error("net::ERR_NAME_NOT_RESOLVED"));

    const state = await invoke("gaia:update:check");

    expect(state.status).toBe("error");
    expect(state.error).toMatch(/ERR_NAME_NOT_RESOLVED/);
  });
});

describe("update-config.json problems are reported, not hidden", () => {
  test("an unreadable file is shown as an error and nothing downloads by itself", () => {
    const dir = path.join(tmpHome, ".gaia");
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, "update-config.json"), "{not json");
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    expect(mockAutoUpdaterInstance.autoDownload).toBe(false);
    expect(mod.getState().updateMode).toBe("manual");
    expect(mod.getState().configError).toMatch(/update-config\.json cannot be read/);
  });
});

describe("saving a setting never wipes update-config.json", () => {
  function writeRaw(text) {
    const dir = path.join(tmpHome, ".gaia");
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, "update-config.json"), text);
  }

  test.each([
    ["broken JSON", '{"feedUrl": "https://r2.example/gaia", "tuiPinnedVersion": "v0.25.0",'],
    ["a JSON list", "[1, 2]"],
    ["JSON null", "null"],
  ])("a file holding %s is refused and left as it was", async (_label, text) => {
    writeRaw(text);
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);

    await expect(mod.setUpdateMode("auto")).rejects.toThrow(/cannot be read|does not hold a settings object/);
    await expect(mod.setIncludePrereleases(true)).rejects.toThrow(/fix the file by hand or delete it/);
    expect(fs.readFileSync(pinFilePath(), "utf8")).toBe(text);
    expect(mod.getState().updateMode).toBe("manual");
    expect(fs.existsSync(`${pinFilePath()}.tmp`)).toBe(false);
  });

  test("a rollback is refused before it starts when the file is broken", async () => {
    writeRaw("{oops");
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const checkSpy = jest.spyOn(mockAutoUpdaterInstance, "checkForUpdates");

    await expect(mod.installVersion("v0.20.0")).rejects.toThrow(/cannot be read/);
    expect(checkSpy).not.toHaveBeenCalled();
    expect(fs.readFileSync(pinFilePath(), "utf8")).toBe("{oops");
  });

  test("a valid file keeps every key it doesn't own, and is replaced whole", async () => {
    writeRaw(JSON.stringify({ feedUrl: "https://r2.example/gaia", tuiPinnedVersion: "v0.25.0" }));
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const renameSpy = jest.spyOn(fs, "renameSync");

    await mod.setIncludePrereleases(true);

    expect(JSON.parse(fs.readFileSync(pinFilePath(), "utf8"))).toEqual({
      feedUrl: "https://r2.example/gaia",
      tuiPinnedVersion: "v0.25.0",
      includePrereleases: true,
    });
    const tmp = `${pinFilePath()}.${process.pid}.tmp`;
    expect(renameSpy).toHaveBeenCalledWith(tmp, pinFilePath());
    expect(fs.existsSync(tmp)).toBe(false);
    expect(fs.existsSync(`${pinFilePath()}.lock`)).toBe(false);
    renameSpy.mockRestore();
  });

  test("a failed write leaves the old file intact", async () => {
    const original = JSON.stringify({ feedUrl: "https://r2.example/gaia" });
    writeRaw(original);
    const mod = loadModule();
    mod.init(makeMockWindow(), INIT_OPTIONS);
    const renameSpy = jest.spyOn(fs, "renameSync").mockImplementation(() => {
      throw new Error("EPERM: file in use");
    });

    await expect(mod.setUpdateMode("auto")).rejects.toThrow(/EPERM/);
    expect(fs.readFileSync(pinFilePath(), "utf8")).toBe(original);
    renameSpy.mockRestore();
  });
});

describe("listReleases says which way GitHub failed", () => {
  test("a timeout says GitHub didn't answer", async () => {
    const mod = loadModule();
    global.fetch = jest.fn().mockRejectedValue(Object.assign(new Error("The operation was aborted due to timeout"), { name: "TimeoutError" }));
    const result = await mod.listReleases();
    expect(result.error).toMatch(/GitHub didn't answer within 20 seconds/);
  });

  test.each([
    ["an HTML page", "<!DOCTYPE html><html>Sign in</html>"],
    ["a JSON error", '{"message":"Not Found"}'],
  ])("%s instead of a feed is not called a connection problem", async (_label, body) => {
    const mod = loadModule();
    serveReleases([], { respond: () => httpResponse(200, body) });
    const result = await mod.listReleases();
    expect(result.error).toMatch(/GitHub sent a response GAIA couldn't read/);
    expect(result.error).not.toMatch(/connection/);
  });
});

describe("listReleases() on a release candidate", () => {
  test("marks the running candidate current, whose tag has no dot", async () => {
    const mod = require("../../src/gaia/apps/webui/services/auto-updater.cjs");
    serveReleases([release("v0.25.4-rc3"), release("v0.25.4-rc2")]);
    electronMock.app.getVersion = jest.fn(() => "0.25.4-rc.2");
    process.env.GAIA_UPDATE_PRERELEASE = "1";
    const result = await mod.listReleases();
    delete process.env.GAIA_UPDATE_PRERELEASE;
    expect(result.map((r) => [r.tag, r.isCurrent])).toEqual([
      ["v0.25.4-rc3", false],
      ["v0.25.4-rc2", true],
    ]);
  });
});
