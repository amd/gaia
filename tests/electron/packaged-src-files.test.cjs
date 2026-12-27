// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The packaged app leaves out src/, so a file the main process reads from there
// must be listed in electron-builder.yml by name, after the line that drops src/.

const fs = require("fs");
const path = require("path");

const WEBUI = path.join(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const SRC_JOIN = /path\.(?:join|resolve)\(\s*__dirname\s*,([^()]*?"src"[^()]*)\)/g;

function mainProcessFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "node_modules" ? [] : mainProcessFiles(full);
    return /\.(cjs|mjs|js)$/.test(entry.name) ? [full] : [];
  });
}

function srcFilesRead() {
  const roots = fs.readdirSync(WEBUI).filter((n) => n.endsWith(".cjs")).map((n) => path.join(WEBUI, n));
  const files = [...roots, ...mainProcessFiles(path.join(WEBUI, "services")), ...mainProcessFiles(path.join(WEBUI, "bin"))];
  return files.flatMap((file) =>
    [...fs.readFileSync(file, "utf8").matchAll(SRC_JOIN)].map((m) => {
      const parts = m[1].split(",").map((p) => p.trim().replace(/^["']|["']$/g, "")).filter(Boolean);
      return path.relative(WEBUI, path.join(path.dirname(file), ...parts)).split(path.sep).join("/");
    }),
  );
}

test("every src/ file the main process reads ships in the packaged app", () => {
  const read = srcFilesRead();
  expect(read).toContain("src/assets/gaia-eyes.png"); // the scan still finds something

  const lines = fs.readFileSync(path.join(WEBUI, "electron-builder.yml"), "utf8").split(/\r?\n/).map((l) => l.trim());
  const dropsSrc = lines.indexOf('- "!src/**/*"');
  expect(dropsSrc).toBeGreaterThan(-1);
  for (const file of read) {
    expect(fs.existsSync(path.join(WEBUI, file))).toBe(true);
    // The last matching line wins, so an entry above the exclusion does nothing.
    expect(lines.lastIndexOf(`- ${file}`)).toBeGreaterThan(dropsSrc);
  }
});
