// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A ~/.gaia GAIA can't write to gets a dialog naming the folder, not the
// generic "GAIA crashed" one, and an install log that won't open is logged
// and skipped instead of crashing the app (#11184).

"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

const WEBUI = path.resolve(__dirname, "../../src/gaia/apps/webui");
const SAFETY_NET_PATH = path.join(WEBUI, "main-safety-net.cjs");
const INSTALLER_PATH = path.join(WEBUI, "services", "backend-installer.cjs");

let tmpDir;
beforeEach(() => {
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-11184-"));
});
afterEach(() => {
  fs.rmSync(tmpDir, { recursive: true, force: true });
});

describe("gaiaDirWriteError", () => {
  test("a writable home creates .gaia and leaves no probe file behind", () => {
    const { gaiaDirWriteError } = require(SAFETY_NET_PATH);
    expect(gaiaDirWriteError(() => tmpDir)).toBeNull();
    expect(fs.readdirSync(path.join(tmpDir, ".gaia"))).toEqual([]);
  });

  test("a .gaia that can't hold files is reported", () => {
    const { gaiaDirWriteError } = require(SAFETY_NET_PATH);
    fs.writeFileSync(path.join(tmpDir, ".gaia"), "not a folder");
    const err = gaiaDirWriteError(() => tmpDir);
    expect(err).not.toBeNull();
    expect(err.code).toBeTruthy();
  });
});

describe("showGaiaDirNotWritable", () => {
  test("names the folder and the fix, then exits with an error", () => {
    const { showGaiaDirNotWritable } = require(SAFETY_NET_PATH);
    const dialogModule = { showMessageBoxSync: jest.fn(() => 0) };
    const appModule = { exit: jest.fn() };
    const error = Object.assign(new Error("EPERM: operation not permitted"), { code: "EPERM" });

    showGaiaDirNotWritable({ error, dialogModule, appModule, locale: "en-US", homedirFn: () => tmpDir });

    const opts = dialogModule.showMessageBoxSync.mock.calls[0][0];
    expect(opts.title).toBe("GAIA can't start");
    expect(opts.message).toContain(path.join(tmpDir, ".gaia"));
    expect(opts.detail).toMatch(/permission/i);
    expect(opts.detail).toMatch(/start GAIA again/);
    expect(opts.detail).toContain("EPERM");
    expect(opts.buttons).toEqual(["Quit"]);
    expect(appModule.exit).toHaveBeenCalledWith(1);
  });

  test("a German OS gets the dialog in German, with the folder and error kept", () => {
    const { showGaiaDirNotWritable } = require(SAFETY_NET_PATH);
    const dialogModule = { showMessageBoxSync: jest.fn(() => 0) };
    const appModule = { exit: jest.fn() };
    const error = Object.assign(new Error("EPERM: operation not permitted"), { code: "EPERM" });

    showGaiaDirNotWritable({ error, dialogModule, appModule, locale: "de-DE", homedirFn: () => tmpDir });

    const opts = dialogModule.showMessageBoxSync.mock.calls[0][0];
    expect(opts.title).toBe("GAIA kann nicht starten");
    expect(opts.message).toContain(path.join(tmpDir, ".gaia"));
    expect(opts.detail).toMatch(/Berechtigung/);
    expect(opts.detail).toContain("EPERM");
    expect(opts.buttons).toEqual(["Beenden"]);
  });

  test("an Arabic OS keeps the folder and error left-to-right", () => {
    const { showGaiaDirNotWritable } = require(SAFETY_NET_PATH);
    const dialogModule = { showMessageBoxSync: jest.fn(() => 0) };
    const appModule = { exit: jest.fn() };

    showGaiaDirNotWritable({ error: new Error("EPERM"), dialogModule, appModule, locale: "ar-EG", homedirFn: () => tmpDir });

    const opts = dialogModule.showMessageBoxSync.mock.calls[0][0];
    expect(opts.title).toBe("تعذّر تشغيل GAIA");
    expect(opts.message).toContain(`⁨${path.join(tmpDir, ".gaia")}⁩`);
    expect(opts.detail).toContain("⁨EPERM⁩");
  });

  test.each([
    ["es-419", "GAIA no puede iniciarse"],
    ["pt-BR", "O GAIA não pode iniciar"],
    ["fr-FR", "GAIA can't start"],
    [undefined, "GAIA can't start"],
  ])("%s gets the title %s", (locale, title) => {
    const { gaiaDirNoticeText } = require(SAFETY_NET_PATH);
    expect(gaiaDirNoticeText(locale).title).toBe(title);
  });

  test("every language has every string the English table has", () => {
    const { gaiaDirNoticeText } = require(SAFETY_NET_PATH);
    const en = gaiaDirNoticeText("en");
    for (const code of ["de", "es", "pt", "ar"]) {
      const other = gaiaDirNoticeText(code);
      expect(other).not.toBe(en);
      expect(Object.keys(other).sort()).toEqual(Object.keys(en).sort());
      for (const key of Object.keys(en)) expect(typeof other[key]).toBe(typeof en[key]);
      expect(other.message("/x/.gaia")).toContain("/x/.gaia");
      expect(other.detail("EACCES")).toContain("EACCES");
    }
  });

  test("still exits when the dialog itself fails", () => {
    const { showGaiaDirNotWritable } = require(SAFETY_NET_PATH);
    const dialogModule = {
      showMessageBoxSync: jest.fn(() => {
        throw new Error("no display");
      }),
    };
    const appModule = { exit: jest.fn() };
    showGaiaDirNotWritable({ error: new Error("EPERM"), dialogModule, appModule, homedirFn: () => tmpDir });
    expect(appModule.exit).toHaveBeenCalledWith(1);
  });
});

describe("main.cjs checks ~/.gaia before any other start-up work", () => {
  test("the check runs first in app.whenReady", () => {
    const main = fs.readFileSync(path.join(WEBUI, "main.cjs"), "utf8");
    const body = main.slice(main.indexOf("app.whenReady().then(async () => {"));
    const check = body.indexOf("gaiaDirWriteError()");
    expect(check).toBeGreaterThan(-1);
    expect(check).toBeLessThan(body.indexOf("if (_inSafeMode)"));
    expect(check).toBeLessThan(body.indexOf("createWindow()"));
    expect(body.slice(check, body.indexOf("if (_inSafeMode)"))).toMatch(/locale: app\.getLocale\(\)/);
  });
});

describe("backend installer log", () => {
  test("a log file that won't open is skipped, not thrown", async () => {
    // setup.js points os.homedir() at a fresh test home for each file.
    const logPath = path.join(os.homedir(), ".gaia", "electron-install.log");
    const errors = jest.spyOn(console, "error").mockImplementation(() => {});
    jest.spyOn(console, "log").mockImplementation(() => {});
    try {
      // A folder where the log file goes: the open fails asynchronously, like EPERM.
      fs.mkdirSync(logPath, { recursive: true });
      let installer;
      jest.isolateModules(() => {
        installer = require(INSTALLER_PATH);
      });
      expect(installer.getLogPath()).toBe(logPath);

      installer.openLog();
      await new Promise((r) => setTimeout(r, 200));

      expect(errors.mock.calls.some((c) => String(c[0]).includes("Could not write log"))).toBe(true);
      expect(() => installer.log("still running")).not.toThrow();
      installer.closeLog();
    } finally {
      fs.rmSync(logPath, { recursive: true, force: true });
      jest.restoreAllMocks();
    }
  });
});
