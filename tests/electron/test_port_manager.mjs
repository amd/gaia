// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Tests for src/gaia/apps/webui/services/port-manager.cjs — the module
// extracted from main.cjs for issue #782 / T5. Uses node:test so it can
// run without Jest via `node --test tests/electron/test_port_manager.mjs`.
//
// Coverage:
//   - findFreePort() returns a valid ephemeral TCP port, and two successive
//     calls return distinct ports (validates the listen(0) allocation path).
//   - killBackend() sends SIGTERM and the target exits within the 3 s
//     window; if the target ignores SIGTERM, SIGKILL is used as the escape
//     hatch (validates the zombie-backend fix for AC6).
//   - writeDiagnosticsBundle() produces a real .tgz containing the present
//     log files (validates the `gaia diagnostics` support code from T9).

import test from "node:test";
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const portManagerPath = path.resolve(
  __dirname,
  "..",
  "..",
  "src",
  "gaia",
  "apps",
  "webui",
  "services",
  "port-manager.cjs"
);

const {
  findFreePort,
  killBackend,
  writeDiagnosticsBundle,
  PortManager,
} = require(portManagerPath);

// ─── findFreePort ────────────────────────────────────────────────────

test("findFreePort returns a valid ephemeral port", async () => {
  const p = await findFreePort();
  assert.equal(typeof p, "number");
  assert.ok(p > 1024, `port ${p} should be > 1024`);
  assert.ok(p < 65536, `port ${p} should be < 65536`);
});

test("findFreePort returns distinct ports across successive calls", async () => {
  // Two synchronous-ish calls; ephemeral allocation should almost always
  // rotate. (The kernel is free to reuse, but in practice back-to-back
  // listen(0) calls return different ports on Linux/macOS.)
  const a = await findFreePort();
  const b = await findFreePort();
  assert.notEqual(a, b, `expected distinct ports, got ${a} and ${b} twice`);
});

// ─── killBackend ─────────────────────────────────────────────────────

function waitExit(child, timeoutMs) {
  // Register the exit handler IMMEDIATELY so we don't race against a
  // child that has already died by the time we await.
  if (child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve({
      exited: true,
      code: child.exitCode,
      signal: child.signalCode,
    });
  }
  return new Promise((resolve) => {
    let done = false;
    const t = setTimeout(() => {
      if (!done) {
        done = true;
        resolve({ exited: false });
      }
    }, timeoutMs);
    child.on("exit", (code, signal) => {
      if (!done) {
        done = true;
        clearTimeout(t);
        resolve({ exited: true, code, signal });
      }
    });
  });
}

test("killBackend terminates a cooperative SIGTERM-responsive child", async () => {
  // Harmless long-running process; sleep exits cleanly on SIGTERM.
  const child = spawn("sleep", ["300"], { stdio: "ignore" });
  assert.ok(child.pid, "child should have a pid");
  // Pre-register the exit promise so we never miss the event.
  const exitPromise = waitExit(child, 4000);
  await delay(50);

  const start = Date.now();
  await killBackend(child.pid, { log: () => {}, error: () => {} });
  const { exited, signal } = await exitPromise;
  const elapsed = Date.now() - start;

  assert.equal(exited, true, "child should have exited within 4s");
  assert.ok(elapsed < 4000, `elapsed=${elapsed}ms should be < 4000ms`);
  assert.ok(
    signal === "SIGTERM" || signal === null || signal === "SIGKILL",
    `unexpected signal: ${signal}`
  );
});

test("killBackend escalates to SIGKILL when SIGTERM is trapped/ignored", async () => {
  // Shell trap: ignore SIGTERM, sleep long. SIGKILL is the only way out.
  const child = spawn(
    "bash",
    ["-c", "trap '' TERM; sleep 300"],
    { stdio: "ignore" }
  );
  assert.ok(child.pid, "child should have a pid");
  const exitPromise = waitExit(child, 5000);
  // Give bash a beat to install the trap before we signal.
  await delay(150);

  const start = Date.now();
  await killBackend(child.pid, { log: () => {}, error: () => {} });
  // port-manager waits 3s on SIGTERM then SIGKILLs; give a small buffer.
  const { exited, signal } = await exitPromise;
  const elapsed = Date.now() - start;

  assert.equal(exited, true, "child should have been killed via SIGKILL");
  assert.ok(
    elapsed >= 2800,
    `elapsed=${elapsed}ms should reflect ~3s SIGTERM grace before SIGKILL`
  );
  assert.equal(signal, "SIGKILL", `expected SIGKILL, got ${signal}`);
});

// ─── writeDiagnosticsBundle ──────────────────────────────────────────

/**
 * Run `body` with a throwaway user folder and a separate GAIA_HOME, both read
 * at call time, and return what it returns. `files` maps "home/…" or "gaia/…"
 * to file contents.
 */
async function withGaiaFolders(files, body, { gaiaHome = true, env = {} } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-diag-"));
  const home = path.join(root, "home");
  const gaia = path.join(root, "gaia");
  fs.mkdirSync(home);
  fs.mkdirSync(gaia);
  for (const [rel, text] of Object.entries(files)) {
    const file = path.join(root, rel);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, text);
  }
  const vars = {
    HOME: home,
    USERPROFILE: home,
    GAIA_CONFIG_DIR: undefined,
    GAIA_HOME: gaiaHome ? gaia : undefined,
    ...env,
  };
  const before = Object.fromEntries(Object.keys(vars).map((k) => [k, process.env[k]]));
  const apply = (values) => {
    for (const [k, v] of Object.entries(values)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  };
  apply(vars);
  try {
    return await body({ root, home, gaia, dest: path.join(root, "out", "bundle.tgz") });
  } finally {
    apply(before);
    fs.rmSync(root, { recursive: true, force: true });
  }
}

const quiet = { log: () => {}, error: () => {} };

/** Bundle entries by name, from either format the writer produces. */
function readBundle(file) {
  if (file.endsWith(".tgz")) {
    const cwd = path.dirname(file);
    const run = (args) => execFileSync("tar", [...args], { encoding: "utf8", cwd });
    const names = run(["-tzf", path.basename(file)]).split(/\r?\n/).filter(Boolean);
    return Object.fromEntries(names.map((n) => [n, run(["-xzOf", path.basename(file), n])]));
  }
  const parts = fs.readFileSync(file, "utf8").split(/^==== (.*) ====\n/m).slice(1);
  return Object.fromEntries(parts.flatMap((p, i) => (i % 2 ? [] : [[p, parts[i + 1]]])));
}

test("the bundle takes the app's logs from ~/.gaia and the backend's from GAIA_HOME", async () => {
  const files = {
    "home/.gaia/electron-main.log": "app log\n",
    "gaia/gaia.log": "backend log\n",
    "gaia/logs/backend-faults.log": "Fatal Python error: current\n",
    "gaia/logs/backend-faults.log.1": "Fatal Python error: older\n",
  };
  await withGaiaFolders(files, async ({ dest }) => {
    const bundle = readBundle(await writeDiagnosticsBundle(dest, quiet));
    assert.deepEqual(Object.keys(bundle).sort(), [
      "electron-main.log",
      "gaia.log",
      "logs/backend-faults.log",
      "logs/backend-faults.log.1",
    ]);
    assert.match(bundle["gaia.log"], /backend log/);
  });
});

test("without GAIA_HOME every log comes from ~/.gaia, and the bundle is saved there", async () => {
  const files = {
    "home/.gaia/electron-install.log": "install log\n",
    "home/.gaia/gaia.log": "backend log\n",
  };
  await withGaiaFolders(files, async ({ home }) => {
    const written = await writeDiagnosticsBundle(undefined, quiet);
    assert.equal(path.dirname(written), path.join(home, ".gaia"));
    assert.deepEqual(Object.keys(readBundle(written)).sort(), ["electron-install.log", "gaia.log"]);
  }, { gaiaHome: false });
});

test("no log to save is an error naming the folders, and writes no file", async () => {
  await withGaiaFolders({ "home/.gaia/electron-install-state.json": "{}" }, async ({ home, gaia, dest }) => {
    await assert.rejects(writeDiagnosticsBundle(dest, quiet), (err) => {
      assert.ok(err.message.includes(path.join(home, ".gaia")), err.message);
      assert.ok(err.message.includes(gaia), err.message);
      return true;
    });
    assert.equal(fs.existsSync(dest), false);
  });
});

const SECRETS = {
  shaped: `hf_${"a1B2".repeat(6)}`,
  env: "env-value-0123",
  lemonade: "own-server-key-4567",
};
const LOG_WITH_SECRETS = {
  "gaia/gaia.log": `kept line\ndownload with ${SECRETS.shaped}\nsaw ${SECRETS.env}\nstart ${SECRETS.lemonade}\n`,
  "gaia/lemonade/state.json": JSON.stringify({ api_key: SECRETS.lemonade }),
};

function assertMasked(bundle) {
  const text = bundle["gaia.log"];
  assert.match(text, /kept line/);
  assert.equal(text.match(/\[redacted\]/g)?.length, 3, text);
  for (const secret of Object.values(SECRETS)) assert.ok(!text.includes(secret), text);
}

test("credentials in the logs are masked", async () => {
  await withGaiaFolders(LOG_WITH_SECRETS, async ({ dest }) => {
    assertMasked(readBundle(await writeDiagnosticsBundle(dest, quiet)));
  }, { env: { GAIA_TEST_API_KEY: SECRETS.env } });
});

test("the plain-text bundle written without tar is masked too", async () => {
  await withGaiaFolders(LOG_WITH_SECRETS, async ({ root, dest }) => {
    const written = await writeDiagnosticsBundle(dest, quiet);
    assert.equal(written, path.join(root, "out", "bundle.txt"));
    assertMasked(readBundle(written));
  }, { env: { GAIA_TEST_API_KEY: SECRETS.env, PATH: "", Path: "" } });
});

test("a log that can't be masked is not written", async () => {
  const redaction = require(path.join(path.dirname(portManagerPath), "log-redaction.cjs"));
  const real = redaction.redact;
  redaction.redact = () => { throw new Error("mask failed"); };
  delete require.cache[require.resolve(portManagerPath)];
  try {
    const fresh = require(portManagerPath);
    await withGaiaFolders(LOG_WITH_SECRETS, async ({ root, dest }) => {
      await assert.rejects(fresh.writeDiagnosticsBundle(dest, quiet), /mask failed/);
      assert.equal(fs.existsSync(path.join(root, "out")), false);
    });
  } finally {
    redaction.redact = real;
    delete require.cache[require.resolve(portManagerPath)];
  }
});

// ─── PortManager class wrapper ───────────────────────────────────────

test("PortManager class wraps the module-level helpers", async () => {
  const pm = new PortManager({ logger: { log: () => {}, error: () => {} } });
  const p = await pm.findFreePort();
  assert.equal(typeof p, "number");
  assert.ok(p > 1024 && p < 65536);
  // killBackend with a nullish pid is a documented no-op; must not throw.
  await pm.killBackend(null);
});
