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

  it("never puts a sender's text, email or ID into the page without esc()", () => {
    for (const field of ["message", "email", "feedback_id", "note", "issue_url", "model", "harness", "surface", "locale", "app_version", "transcript", "logs", "system", "updated_by"]) {
      expect(script, `r.${field} concatenated raw`).not.toMatch(new RegExp(`'\\+r\\.${field}\\b`));
    }
    expect(script).not.toMatch(/'\+P\.sender\b/);
    expect(script).toContain("esc(r.feedback_id)");
    expect(script).toContain("esc(P.sender)");
    expect(script).toContain("'+esc(r.message)+'");
  });
});
