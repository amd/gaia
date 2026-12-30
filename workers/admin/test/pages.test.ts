// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { renderEvalsPage } from "../src/evalspage";
import { renderFeedbackPage } from "../src/feedbackpage";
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
    ["evals", renderEvalsPage()],
    ["feedback", renderFeedbackPage("amd/gaia")],
  ];

  it.each(pages)("%s page script parses", (_name, html) => {
    expect(() => new Function(scriptOf(html))).not.toThrow();
  });

  it.each(pages)("%s page has no unfilled placeholders", (_name, html) => {
    expect(html).not.toMatch(/__[A-Z_]+__/);
  });
});

describe("feedback page escaping", () => {
  const script = scriptOf(renderFeedbackPage("amd/gaia"));
  const esc = new Function(`${/function esc\(s\)\{[^\n]*/.exec(script)?.[0] ?? ""}; return esc;`)() as (s: string) => string;

  it("escapes what a sender wrote before it reaches HTML or an attribute", () => {
    for (const hostile of ['<img src=x onerror=alert(1)>', '"><script>alert(1)</script>', "3f2b8c1e\"onmouseover=\"alert(1)"]) {
      const out = esc(hostile);
      expect(out).not.toMatch(/[<>"]/);
    }
    expect(esc('"><script>')).toBe("&quot;&gt;&lt;script&gt;");
  });

  it("cuts a long message for the GitHub draft without splitting an emoji", () => {
    const from = script.indexOf("// By code point"), to = script.indexOf("function drawDetail");
    const link = new Function(`var REPO='amd/gaia',KLAB={none:'x'},plural=function(n,w){return n+' '+w;};${script.slice(from, to)}; return issueLink;`)() as (r: object) => string;
    const at80 = new URL(link({ id: 1, message: "x".repeat(79) + "😀 tail" }));
    expect(at80.searchParams.get("title")).toBe("x".repeat(79) + "😀");
    expect(new URL(link({ id: 1, message: "😀".repeat(7000) })).searchParams.get("body")).toBe("😀".repeat(6000));
  });

  it("shows attached images from their own route and only links documents, with names escaped", () => {
    const from = script.indexOf("function sizeText"), to = script.indexOf("function issueLink");
    const list = new Function("esc", `${script.slice(from, to)}; return fileList;`)(esc) as (r: object) => string;
    const html = list({ id: 7, files: [{ id: 1, name: '"><script>.png', kind: "png", size: 2000 }, { id: 2, name: "a.pdf", kind: "pdf", size: 5 }] });
    expect(html).toContain('<img src="/admin/api/feedback/7/files/1"');
    expect(html).not.toContain("<script>");
    expect(html).toContain('href="/admin/api/feedback/7/files/2" download');
    expect(html.match(/<img/g)).toHaveLength(1);
    expect(html).not.toMatch(/<(iframe|embed|object)/);
  });

  it("never puts a sender's text or email into the page without esc()", () => {
    for (const field of ["message", "email", "note", "issue_url", "model", "harness", "surface", "app_version", "transcript", "logs", "system", "updated_by"]) {
      expect(script, `r.${field} concatenated raw`).not.toMatch(new RegExp(`'\\+r\\.${field}\\b`));
    }
    // An address may legally hold ? and &, which would add a bcc or a body to the reply.
    expect(script).toContain("mailto:'+encodeURIComponent(r.email)+'");
    expect(script).toContain("'+esc(r.message)+'");
  });
});
