// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Spell-check never downloads a dictionary (services/spellcheck.cjs). */

const path = require("path");
const {
  keepSpellCheckLocal,
  localDictionaryUrl,
} = require("../../src/gaia/apps/webui/services/spellcheck.cjs");

function fakeSession() {
  const handlers = {};
  return {
    setSpellCheckerDictionaryDownloadURL: jest.fn(),
    setSpellCheckerEnabled: jest.fn(),
    on: jest.fn((event, handler) => {
      handlers[event] = handler;
    }),
    handlers,
  };
}

const DIR = path.join(__dirname, "no-such-dictionaries");

describe("keepSpellCheckLocal", () => {
  test("Linux turns spell-check off and points downloads at a local folder", () => {
    const ses = fakeSession();
    expect(keepSpellCheckLocal(ses, { platform: "linux", dictionariesDir: DIR })).toBe("off");
    expect(ses.setSpellCheckerEnabled).toHaveBeenCalledWith(false);
    const url = ses.setSpellCheckerDictionaryDownloadURL.mock.calls[0][0];
    expect(url.startsWith("file://")).toBe(true);
    expect(url.endsWith("/")).toBe(true);
    expect(url).not.toMatch(/google|gstatic|https?:/i);
  });

  test("Windows keeps its own spell-checker but never downloads one", () => {
    const ses = fakeSession();
    expect(keepSpellCheckLocal(ses, { platform: "win32", dictionariesDir: DIR })).toBe("local");
    expect(ses.setSpellCheckerEnabled).not.toHaveBeenCalled();
    expect(ses.setSpellCheckerDictionaryDownloadURL).toHaveBeenCalledWith(localDictionaryUrl(DIR));
  });

  test("macOS is left to the OS spell-checker", () => {
    const ses = fakeSession();
    expect(keepSpellCheckLocal(ses, { platform: "darwin", dictionariesDir: DIR })).toBe("os");
    expect(ses.setSpellCheckerDictionaryDownloadURL).not.toHaveBeenCalled();
    expect(ses.setSpellCheckerEnabled).not.toHaveBeenCalled();
  });

  test("a dictionary that isn't there is reported, not fetched elsewhere", () => {
    const ses = fakeSession();
    const warn = jest.fn();
    keepSpellCheckLocal(ses, { platform: "win32", dictionariesDir: DIR, warn });
    ses.handlers["spellcheck-dictionary-download-failure"]({}, "cy");
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("Spell-check is off for cy"));
  });
});

test("main.cjs applies it to the app window's session and the browser pane's", () => {
  const fs = require("fs");
  const main = fs.readFileSync(
    path.join(__dirname, "../../src/gaia/apps/webui/main.cjs"),
    "utf8",
  );
  expect(main).toMatch(
    /for \(const ses of \[session\.defaultSession, session\.fromPartition\(PANE_PARTITION\)\]\) \{\s*keepSpellCheckLocal\(/,
  );
});
