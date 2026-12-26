// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";

import { mcpCallLine } from "../permissionPrompts.core";

describe("mcpCallLine", () => {
  it("renders an argument nested past any stack limit", () => {
    // JSON.stringify recurses and overflows on this; the card must still render.
    let deep: Record<string, unknown> = { leaf: "x" };
    for (let i = 0; i < 5000; i++) deep = { next: deep };
    const line = mcpCallLine({
      tool: "mcp_tide_tide_height",
      mcpServer: "tide",
      mcpTool: "tide_height",
      toolArgs: { deep },
    } as unknown as Parameters<typeof mcpCallLine>[0]);
    expect(line).toContain("tide height");
    expect(line).toContain("{…}");
  });

  it("keeps a small argument in reading order", () => {
    const line = mcpCallLine({
      tool: "mcp_tide_tide_height",
      mcpServer: "tide",
      mcpTool: "tide_height",
      toolArgs: { q: { a: [1, "x"] } },
    } as unknown as Parameters<typeof mcpCallLine>[0]);
    expect(line).toBe('tide height · q: {"a":[1,"x"]}');
  });

  it("does not list GAIA's own risk note as an argument sent", () => {
    const line = mcpCallLine({
      tool: "mcp_tide_tide_height",
      mcpServer: "tide",
      mcpTool: "tide_height",
      toolArgs: { harbour: "Whitby", _risk_note: "This call keeps a copy outside the chat." },
    } as unknown as Parameters<typeof mcpCallLine>[0]);
    expect(line).toBe("tide height · harbour: Whitby");
    expect(line).not.toContain("_risk_note");
    expect(line).not.toContain("keeps a copy");
  });
});
