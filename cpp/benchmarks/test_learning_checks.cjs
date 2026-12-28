// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

"use strict";
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const test = require("node:test");

test("labels follow executable syntax in TypeScript and JSX, leaving text alone", () => {
  const code = [
    "function heading(data: Record<string, string> | null) {",
    "  return <header className=\"show\">Look for a file or sort the table before saving.</header>;",
    "}",
    "function values(data: number[]) {",
    "  // A nested arrow function and a real loop share a parent.",
    "  for (const n of data) if (n > 5) console.log(n);",
    "  return data.sort((x, y) => x - y) || [];",
    "}",
  ].join("\n");
  const rows = JSON.parse(
    execFileSync(process.execPath, [path.join(__dirname, "learning_checks.cjs")], {
      input: JSON.stringify([["samples.tsx", code]]),
      encoding: "utf8",
    })
  );
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[0].slice(0, 2), ["samples.tsx", 1]);
  assert.deepEqual(rows[0][3], []);
  assert.equal(rows[1][1], 4);
  assert.deepEqual(rows[1][3].sort(), ["limits", "missing", "scan", "sort"]);
  for (const row of rows) assert.ok(code.includes(row[2]));
});

test("declarations and decorators do not prevent labeling a real method", () => {
  const declaration = "export const option: string;";
  const implementation = [
    "class Example {",
    "  @capture read(values: number[]) {",
    "    // The declaration file and this note should not count as code.",
    "    return values.toSorted((first, second) => first - second);",
    "  }",
    "}",
  ].join("\n");
  const rows = JSON.parse(
    execFileSync(process.execPath, [path.join(__dirname, "learning_checks.cjs")], {
      input: JSON.stringify([["a.d.ts", declaration], ["b.ts", implementation]]),
      encoding: "utf8",
    })
  );
  assert.equal(rows.length, 1);
  assert.equal(rows[0][0], "b.ts");
  assert.deepEqual(rows[0][3], ["sort"]);
});
