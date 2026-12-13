// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Run a service a vm-loaded module requires in that module's own sandbox, so
// the stand-ins the test gives it (os, path, process) apply there too.

const fs = require("fs");
const path = require("path");
const vm = require("vm");

/** The exports of `file`, run with `sandbox`'s require, process and console. */
function runInSandbox(file, sandbox) {
  const module = { exports: {} };
  const context = { ...sandbox, module, exports: module.exports, __dirname: path.dirname(file) };
  vm.runInNewContext(fs.readFileSync(file, "utf8"), context, { filename: file });
  return module.exports;
}

module.exports = { runInSandbox };
