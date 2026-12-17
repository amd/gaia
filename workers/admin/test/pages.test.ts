// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { renderAlertsPage } from "../src/alertspage";
import { renderEvalsPage } from "../src/evalspage";
import { renderGrowthPage } from "../src/growthpage";
import { renderCiPage, renderDevelopersPage, renderUsersPage } from "../src/page";
import { runPage } from "./client";

/** The client script of a page; a syntax error there leaves the page blank in the browser. */
const scriptOf = (html: string) => html.split("<script>").pop()!.split("</script>")[0]!;

describe("page scripts", () => {
  const pages: [string, string][] = [
    ["users", renderUsersPage()],
    ["growth", renderGrowthPage([["alice", "alice-work"], ["bob"]])],
    ["developers", renderDevelopersPage({ people: [["alice", "alice-work"], ["bob"]], source: "dashboard", updatedAt: "2026-10-29T00:00:00Z", updatedBy: "a</script>@x" }, "amd/gaia")],
    ["ci", renderCiPage()],
    ["evals", renderEvalsPage("amd/gaia")],
    ["alerts", renderAlertsPage(30)],
  ];

  it.each(pages)("%s page script parses", (_name, html) => {
    expect(() => new Function(scriptOf(html))).not.toThrow();
  });

  it.each(pages)("%s page has no unfilled placeholders", (_name, html) => {
    expect(html).not.toMatch(/__[A-Z_]+__/);
  });

  it("links eval runs to the configured repository, and refuses one that is not owner/name", () => {
    const html = renderEvalsPage("someone/fork");
    expect(html).toContain("var GH='https://github.com/'+\"someone/fork\";");
    expect(html).not.toContain("github.com/amd/gaia");
    expect(() => renderEvalsPage("</script>")).toThrow(/owner\/name/);
  });

  it("shows a carded alert in the page's bar once the window or filters differ from what the alert measured", () => {
    const bar = (html: string, search: string, key = "x") => {
      const p = runPage(html, search);
      const page = p<string>("PAGE");
      p<Record<string, unknown>>("D").alerts = { windowDays: 30, open: [{ key, page, card: true, severity: "bad", title: "carded", detail: "", href: "#", mutedUntil: null }] };
      p("drawPageAlerts()");
      return p.el("alerts-here").innerHTML;
    };
    const dev = renderDevelopersPage({ people: [], source: "deploy", updatedAt: null, updatedBy: null }, "amd/gaia");
    expect(bar(renderCiPage(), "?range=30")).toBe("");
    expect(bar(renderCiPage(), "?range=7")).toContain("carded");
    expect(bar(dev, "?range=30&exclude=")).toBe("");
    expect(bar(dev, "?range=30&exclude=&bots=0")).toContain("carded");
    expect(bar(dev, "?range=30&exclude=alice")).toContain("carded");
    const evals = renderEvalsPage("amd/gaia");
    expect(bar(evals, "?range=30", "evals.regressions:agent")).toBe("");
    expect(bar(evals, "?range=30&suite=pcevals", "evals.regressions:agent")).toContain("carded");
    expect(bar(evals, "?range=30&trig=pr", "evals.regressions:agent")).toContain("carded");
    expect(bar(evals, "?range=30&tier=full", "evals.regressions:agent")).toContain("carded");
  });

  it.each(pages)("%s page gets the shared cut-offs and the alert count", (_name, html) => {
    // The cards score against TH; without it every page script stops at its first KPI.
    expect(scriptOf(html)).toMatch(/^var TH=\{"releaseAgeDays"/);
    expect(html).toContain('id="bell-n"');
  });
});
