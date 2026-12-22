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
    // A card shows the newest shown run's harness and model, so it covers only that agent's alert.
    const withFocus = (key: string) => {
      const p = runPage(evals, "?range=30");
      const D = p<Record<string, unknown>>("D");
      D.evals = { focus: { harness: "gaiapy", agent_model: "m", hardware: "Strix Halo" } };
      D.alerts = { windowDays: 30, open: [{ key, page: "evals", card: true, severity: "bad", title: "carded", detail: "", href: "#", mutedUntil: null }] };
      p("drawPageAlerts()");
      return p.el("alerts-here").innerHTML;
    };
    expect(withFocus("evals.nightly@gaiapy|m|Strix Halo:agent")).toBe("");
    expect(withFocus("evals.nightly@gaiacpp|m|Strix Halo:agent")).toContain("carded");
  });

  it("leaves another page's alert bar working while an eval alert that belongs to a card is open", () => {
    const p = runPage(renderCiPage(), "?range=30");
    p<Record<string, unknown>>("D").alerts = {
      windowDays: 30,
      open: [
        { key: "evals.nightly@gaiapy|m|Strix Halo:agent", page: "evals", card: true, severity: "bad", title: "eval", detail: "", href: "#", mutedUntil: null },
        { key: "data.collect", page: "data", card: false, severity: "bad", title: "collection", detail: "", href: "#", mutedUntil: null },
      ],
    };
    p("drawPageAlerts()");
    expect(p.el("alerts-here").innerHTML).toContain("collection");
    expect(p.el("alerts-here").innerHTML).not.toContain("eval<");
  });

  it("fills the eval headline cards from the newest shown run's harness and model", () => {
    const p = runPage(renderEvalsPage("amd/gaia"), "?range=30");
    const at = new Date(Date.now() - 86_400_000).toISOString();
    const r = (id: number, harness: string, passRate: number) => ({ run_id: id, harness, agent_model: "m", hardware: "Strix Halo", kind: "Nightly", tierLabel: "full", created_at: at, passRate, passed: passRate * 10, scenarios: 10, skipped: 0, infra: 0, workflow: "Agent Eval", is_tag: 0, ref: "main", sha: "abcdef0" + id });
    const runs = [r(1, "gaiacpp", 0.3), r(2, "gaiapy", 0.9)];
    p<Record<string, unknown>>("D").evals = { allRuns: runs, runs, focus: { harness: "gaiapy", agent_model: "m", hardware: "Strix Halo" }, lastMeasuredAt: at, baselines: [], issues: [], medianScenarioSeconds: null };
    p("drawKpis(D.evals.runs)");
    const ov = p.el("ov").innerHTML;
    expect(ov).toContain("90.0%");
    expect(ov).not.toContain("30.0%");
  });

  it.each(pages)("%s page gets the shared cut-offs and the alert count", (_name, html) => {
    // The cards score against TH; without it every page script stops at its first KPI.
    expect(scriptOf(html)).toMatch(/^var TH=\{"releaseAgeDays"/);
    expect(html).toContain('id="bell-n"');
  });
});

describe("page layout", () => {
  it("names the problems and folds the healthy numbers into a count", () => {
    const p = runPage(renderCiPage(), "?range=30");
    p("ATTN=[{key:'a',label:'Slow',value:'9 h',lv:'bad',why:''},{key:'b',label:'Fine',value:'1',lv:'good',why:''}];drawAttention()");
    const bar = p.el("attn").innerHTML;
    expect(bar).toContain("Needs attention");
    expect(bar.indexOf("Slow")).toBeLessThan(bar.indexOf("<details"));
    expect(bar).toContain("<summary>1 going well</summary>");
  });

  it("says nothing about health when no number could be scored", () => {
    const p = runPage(renderCiPage(), "?range=30");
    p("ATTN=[];drawAttention()");
    expect(p.el("attn").innerHTML).toBe("");
  });

  it("folds a long collector message, escaped, and leaves a short one alone", () => {
    const p = runPage(renderCiPage(), "?range=30");
    expect(p<string>("folded('ok <b>')")).toBe("ok &lt;b&gt;");
    const long = p<string>("folded('37 runs could not be read by the nightly collection of results: '+'<i>HTTP 403</i> '.repeat(40))");
    expect(long).toContain("Show full message");
    expect(long).not.toContain("<i>");
    expect(long.indexOf("HTTP 403")).toBeGreaterThan(long.indexOf("</summary>"));
  });

  it("puts one fact on each line and leaves release names as written", () => {
    const p = runPage(renderCiPage(), "?range=30");
    expect(p<string>("facts('v0.28.1 · full')")).toBe('<div class="l">v0.28.1</div><div class="l">Full</div>');
  });

  it("shows a message, not empty axes, when every bar is zero", () => {
    const p = runPage(renderCiPage(), "?range=30");
    p("chart('outcomes',{keys:['2026-12-01'],gran:'day',type:'bar',series:[{name:'Passed',color:'red',vals:[0]}]})");
    expect(p.el("outcomes").innerHTML).toContain("Nothing in this range.");
  });

  it("links every section from the top of the page", () => {
    for (const html of [renderUsersPage(), renderGrowthPage([]), renderCiPage(), renderEvalsPage("amd/gaia")]) {
      const links = [...html.matchAll(/href="#(s-[^"]+)"/g)].map((m) => m[1]);
      expect(links.length).toBeGreaterThan(1);
      for (const id of links) expect(html).toContain(`id="${id}"`);
    }
  });
});
