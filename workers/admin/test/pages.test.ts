// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { renderAlertsPage } from "../src/alertspage";
import { renderEvalsPage } from "../src/evalspage";
import { renderGrowthPage } from "../src/growthpage";
import { renderCiPage, renderDevelopersPage, renderUsersPage } from "../src/page";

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

  it.each(pages)("%s page gets the shared cut-offs and the alert count", (_name, html) => {
    // The cards score against TH; without it every page script stops at its first KPI.
    expect(scriptOf(html)).toMatch(/^var TH=\{"releaseAgeDays"/);
    expect(html).toContain('id="bell-n"');
  });
});
