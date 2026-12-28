// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Use the UI's installed parser as an independent labeler. Never import,
// run or transpile the archived application or any plugins from it.
"use strict";
const fs = require("node:fs");
const { createRequire } = require("node:module");
const path = require("node:path");
const fromUI = createRequire(
  path.resolve(__dirname, "../../src/gaia/apps/webui/package.json")
);
const { parse } = fromUI("@babel/parser");
const functions = new Set([
  "FunctionDeclaration", "FunctionExpression", "ArrowFunctionExpression", "ClassMethod",
]);
const loops = new Set(["ForOfStatement", "ForInStatement", "ForStatement"]);
const comparisons = new Set(["<", ">", "<=", ">="]);

function inspect(node, labels, found) {
  if (!node || typeof node !== "object") return;
  const here = functions.has(node.type) ? new Set() : labels;
  if (here) {
    if (node.type === "BinaryExpression" && comparisons.has(node.operator))
      here.add("limits");
    if (node.type === "LogicalExpression" && node.operator === "||")
      here.add("missing");
    if (loops.has(node.type)) here.add("scan");
    if (
      ["CallExpression", "OptionalCallExpression"].includes(node.type) &&
      !node.callee.computed &&
      ["sort", "toSorted"].includes(node.callee.property?.name)
    ) here.add("sort");
  }
  for (const [key, child] of Object.entries(node)) {
    if (key === "loc" || key === "extra") continue;
    if (Array.isArray(child)) {
      for (const item of child) inspect(item, here, found);
    } else if (child && child.type) {
      inspect(child, here, found);
    }
  }
  if (here !== labels) {
    found(node, [...here]);
    if (labels) for (const tag of here) labels.add(tag);
  }
}

const samples = [];
for (const [name, text] of JSON.parse(fs.readFileSync(0, "utf8"))) {
  const plugins = [["typescript", { dts: name.endsWith(".d.ts") }], "decorators"];
  if (name.endsWith(".tsx")) plugins.push("jsx");
  let ast;
  try {
    ast = parse(text, { sourceType: "module", sourceFilename: name, plugins });
  } catch (e) {
    throw new Error("Cannot label " + name + ": " + e.message);
  }
  inspect(ast.program, null, (node, tags) => {
    const fragment = text.slice(node.start, node.end);
    const bytes = Buffer.byteLength(fragment);
    if (bytes >= 120 && bytes <= 3500)
      samples.push([name, node.loc.start.line, fragment, tags]);
  });
}
process.stdout.write(JSON.stringify(samples));
