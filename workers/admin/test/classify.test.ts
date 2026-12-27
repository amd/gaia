// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { classifyAsset, isMainOrRcTag, isRcTag, META_PATTERNS } from "../src/classify";

describe("classifyAsset", () => {
  it.each([
    ["latest.yml"],
    ["latest-linux.yml"],
    ["latest-mac.yml"],
    ["gaia-agent-ui-0.25.1-x64-setup.exe.blockmap"],
    ["amd_gaia-0.25.1-py3-none-any.whl.sigstore.json"],
    ["gaia-tui-SHA256SUMS.txt"],
    ["gaia-installers-SHA256SUMS.txt"],
    ["gaia-agent-release.json"],
    ["gaia-agent.yaml"],
    ["gaiacpp-SHA256SUMS.txt"],
    ["agent_versions.gaia.json"],
    ["gaiacpp-mcp-server.json"],
  ])("treats %s as update/metadata, not an install", (name) => {
    expect(classifyAsset(name).kind).toBe("meta");
  });

  it.each([
    ["gaia-agent-ui-0.25.1-x64-setup.exe", "Windows", "Agent UI"],
    ["gaia-agent-ui-0.25.1-amd64.deb", "Linux", "Agent UI"],
    ["gaia-agent-ui-0.25.1-x86_64.AppImage", "Linux", "Agent UI"],
    ["gaia-agent-ui-0.25.1-arm64.dmg", "macOS", "Agent UI"],
    ["gaia-windows-setup.exe", "Windows", "Installer"],
    ["gaia-linux-setup.deb", "Linux", "Installer"],
    ["gaia-0.25.1-win-x64-setup.exe", "Windows", "Installer"],
    ["gaia_0.25.1_amd64.deb", "Linux", "Installer"],
    ["gaia-0.25.1.x86_64.rpm", "Linux", "Installer"],
    ["gaia-0.25.1-darwin-arm64.pkg", "macOS", "Installer"],
    ["gaia-0.26.0-darwin-x64.pkg", "macOS", "Installer"],
    ["gaia-agent-ui-0.26.0-arm64.zip", "macOS", "Agent UI"],
    ["gaia-agent-darwin-x64", "macOS", "Agents"],
    ["gaia-core-darwin-x64.tar.gz", "macOS", "Unclassified"],
    ["gaia-core-linux-x64.tar.gz", "Linux", "Unclassified"],
    ["gaia-core-win32-x64.tar.gz", "Windows", "Unclassified"],
    ["GaiaInstaller_0.20.0.zip", "Windows", "Installer"],
    ["gaia-windows-amd64.exe", "Windows", "CLI / TUI"],
    ["gaia-linux-arm64", "Linux", "CLI / TUI"],
    ["gaia-darwin-arm64", "macOS", "CLI / TUI"],
    ["gaia-cli-windows-amd64.exe", "Windows", "CLI / TUI"],
    ["gaia-cli-linux-arm64", "Linux", "CLI / TUI"],
    ["gaia-cli-darwin-amd64", "macOS", "CLI / TUI"],
    ["amd_gaia-0.25.1-py3-none-any.whl", "Cross-platform", "Python package"],
    ["amd_gaia-0.25.1.tar.gz", "Cross-platform", "Python package"],
    ["gaia-agent-linux-x64", "Linux", "Agents"],
    ["gaia-agent-win32-x64.exe", "Windows", "Agents"],
    ["gaia_agent_hello_world-0.5.0-py3-none-any.whl", "Cross-platform", "Agents"],
    ["gaiacpp-windows-x64.exe", "Windows", "Agents"],
    ["gaiacpp-windows-x64.zip", "Windows", "Agents"],
    ["gaiacpp-linux-x64", "Linux", "Agents"],
    ["gaiacpp-linux-x64.tar.gz", "Linux", "Agents"],
    ["gaiacpp-darwin-arm64", "macOS", "Agents"],
    ["gaiacpp-darwin-arm64.tar.gz", "macOS", "Agents"],
    ["gaiacpp-mcp.mcpb", "Cross-platform", "Agents"],
    ["jira-0.1.0-setup.exe", "Windows", "Agents"],
  ])("classifies %s as %s / %s", (name, os, product) => {
    expect(classifyAsset(name)).toEqual({ kind: "install", os, product });
  });

  it("flags an unknown file as Unclassified instead of guessing", () => {
    const c = classifyAsset("mystery.bin");
    expect(c).toEqual({ kind: "install", os: "Unclassified", product: "Unclassified" });
  });
});

// The website's homepage count leaves out the same files; a name in one list
// only makes the two totals disagree.
it("leaves out the same files as the website", () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const source = readFileSync(join(here, "../../../website/src/data/github.ts"), "utf8");
  const list = source.match(/const NOT_INSTALL_FILES: RegExp\[\] = \[\r?\n([\s\S]*?)\r?\n\];/);
  expect(list, "NOT_INSTALL_FILES not found in website/src/data/github.ts").not.toBeNull();
  const website = [...list![1].matchAll(/^\s*(\/.+\/[a-z]*),/gm)].map((m) => m[1]);
  expect(website).toEqual(META_PATTERNS.map(String));
});

describe("tags", () => {
  it("recognises main and RC tags, rejects sub-package tags", () => {
    expect(isMainOrRcTag("v0.25.1")).toBe(true);
    expect(isMainOrRcTag("v0.25.1-rc3")).toBe(true);
    expect(isMainOrRcTag("v0.15.4.1")).toBe(true);
    expect(isMainOrRcTag("agent-pkg-email-v0.5.0")).toBe(false);
    expect(isMainOrRcTag("v0.25.1-beta1")).toBe(false);
    expect(isRcTag("v0.25.1-rc3")).toBe(true);
    expect(isRcTag("v0.25.1")).toBe(false);
  });
});
