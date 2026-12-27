// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The diagnostics file saved from the crash dialog: people attach it to public
 * bug reports, so no credential may survive in it, and it must still be saved
 * when part of GAIA's folder is damaged. Archive layout and the no-log error
 * are covered by test_port_manager.mjs.
 */

"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

jest.mock("child_process", () => {
  const actual = jest.requireActual("child_process");
  return { ...actual, execFileSync: jest.fn(actual.execFileSync) };
});
const { execFileSync } = require("child_process");
const PortManager = require("../../src/gaia/apps/webui/services/port-manager.cjs");
const {
  PLACEHOLDER_KEYS,
  REDACTED,
  envSecrets,
  redact,
} = require("../../src/gaia/apps/webui/services/log-redaction.cjs");

describe("masking a log", () => {
  it.each([
    ["a sign-in header", "Authorization: Bearer abc.def-123", `Authorization: ${REDACTED}`],
    ["a key on a command line", "lemond --api-key s3cret --port 8000", `lemond --api-key ${REDACTED} --port 8000`],
    ["a key in JSON", '{"api_key": "s3cret", "port": 1}', `{"api_key": "${REDACTED}", "port": 1}`],
    ["a sign-in code in a link", "GET /callback?code=4%2Fabc&scope=mail", `GET /callback?code=${REDACTED}&scope=mail`],
    ["a GitHub token", `push with ghp_${"a1".repeat(12)} failed`, `push with ${REDACTED} failed`],
  ])("hides %s and keeps the rest of the line", (_what, line, masked) => {
    expect(redact(line)).toBe(masked);
  });

  it("hides a known secret everywhere, even where nothing marks it as one", () => {
    expect(redact("sent plainvalue99\nand plainvalue99 again", ["plainvalue99"])).toBe(
      `sent ${REDACTED}\nand ${REDACTED} again`
    );
  });

  it("leaves an ordinary log as it was", () => {
    const log = "INFO loaded 3 tokens per step\n\nport 4200 is free\n";
    expect(redact(log)).toBe(log);
  });

  it("takes secrets only from variables named like one", () => {
    const env = { MY_API_KEY: " value-one ", HF_TOKEN: "value-two", DB_PASSWORD: "value-three", EDITOR: "notepad.exe" };
    expect(envSecrets(env)).toEqual(["value-one", "value-two", "value-three"]);
  });

  it("does not blank out stock keys and short values, which are also ordinary words", () => {
    expect(envSecrets({ A_KEY: "Lemonade", B_KEY: "on", C_KEY: "", D_KEY: undefined })).toEqual([]);
    for (const word of PLACEHOLDER_KEYS) {
      expect(redact(`starting ${word} server`, [word])).toBe(`starting ${word} server`);
    }
  });
});

describe("saving diagnostics", () => {
  const appDir = path.join(os.homedir(), ".gaia");
  let root;
  let errors;
  let manager;

  const write = (file, text) => {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, text);
  };
  const appLog = (text) => write(path.join(appDir, "electron-main.log"), text);
  const backend = (name, text) => write(path.join(process.env.GAIA_HOME, name), text);
  const dest = () => path.join(root, "out", "bundle.tgz");
  const noTar = () =>
    execFileSync.mockImplementationOnce(() => {
      throw new Error("spawn tar ENOENT");
    });
  const refuseToOpen = (name) => {
    const open = fs.openSync;
    jest.spyOn(fs, "openSync").mockImplementation((file, ...rest) => {
      if (path.basename(String(file)) === name) throw new Error("EACCES: permission denied");
      return open(file, ...rest);
    });
  };
  const save = async () => {
    noTar();
    return fs.readFileSync(await manager.writeDiagnosticsBundle(dest()), "utf8");
  };

  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-crash-diag-"));
    process.env.GAIA_HOME = path.join(root, "gaia");
    errors = [];
    manager = new PortManager({ logger: { log: () => {}, error: (line) => errors.push(line) } });
  });

  afterEach(() => {
    jest.restoreAllMocks();
    delete process.env.GAIA_HOME;
    delete process.env.GAIA_TEST_TOKEN;
    execFileSync.mockClear();
    fs.rmSync(root, { recursive: true, force: true });
    fs.rmSync(appDir, { recursive: true, force: true });
  });

  it("masks this PC's own secrets, the model server's key among them", async () => {
    process.env.GAIA_TEST_TOKEN = "from-env-0123";
    backend("lemonade/state.json", JSON.stringify({ api_key: "server-key-4567" }));
    backend("gaia.log", "kept\nsaw from-env-0123\nstarted server-key-4567\n");
    const text = await save();
    expect(text).toContain(`kept\nsaw ${REDACTED}\nstarted ${REDACTED}\n`);
    expect(text).not.toMatch(/from-env-0123|server-key-4567/);
  });

  it("still saves, and says what it could not mask, when the key file is damaged", async () => {
    backend("lemonade/state.json", '{"api_key": "serv');
    backend("gaia.log", "api_key=shaped-value\n");
    expect(await save()).toContain(`api_key=${REDACTED}`);
    expect(errors.join("\n")).toMatch(/state\.json is unreadable .*masked only by its shape/);
  });

  it("notes a log it can't read and saves the others", async () => {
    appLog("app started\n");
    backend("gaia.log", "locked\n");
    refuseToOpen("gaia.log");
    const text = await save();
    expect(text).toContain("app started");
    expect(text).toMatch(/==== gaia\.log ====\n\(could not read gaia\.log: EACCES/);
    expect(errors.join("\n")).toContain("could not read");
  });

  it("is an error, with no file left behind, when no log can be read", async () => {
    backend("gaia.log", "locked\n");
    refuseToOpen("gaia.log");
    await expect(manager.writeDiagnosticsBundle(dest())).rejects.toThrow("could not be read: gaia.log");
    expect(fs.existsSync(path.dirname(dest()))).toBe(false);
  });

  it("removes a half-written archive when tar fails, and keeps the text copy", async () => {
    appLog("app started\n");
    execFileSync.mockImplementationOnce((_cmd, args) => {
      fs.writeFileSync(args[1], "half");
      throw new Error("tar: disk full");
    });
    const written = await manager.writeDiagnosticsBundle(dest());
    expect(written).toBe(dest().replace(/\.tgz$/, ".txt"));
    expect(fs.readdirSync(path.dirname(dest()))).toEqual(["bundle.txt"]);
  });

  it("leaves no unarchived copy of the logs in the temp folder", async () => {
    appLog("app started\n");
    let staging;
    execFileSync.mockImplementationOnce((_cmd, args) => {
      staging = args[args.indexOf("-C") + 1];
      expect(fs.readFileSync(path.join(staging, "electron-main.log"), "utf8")).toBe("app started\n");
    });
    expect(await manager.writeDiagnosticsBundle(dest())).toBe(dest());
    expect(fs.existsSync(staging)).toBe(false);
  });

  it("keeps the end of a log over 50 MB, from a whole line on", async () => {
    const line = `${"x".repeat(1023)}\n`;
    backend("gaia.log", `first line\n${line.repeat(50 * 1024)}last line\n`);
    const text = await save();
    expect(text).not.toContain("first line");
    expect(text).toMatch(/^==== gaia\.log ====\nx{1023}\n/);
    expect(text.trimEnd().endsWith("last line")).toBe(true);
  }, 30000);
});
