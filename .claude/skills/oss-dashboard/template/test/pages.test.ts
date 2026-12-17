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
    ["developers", renderDevelopersPage({ people: [["alice", "alice-work"], ["bob"]], source: "dashboard", updatedAt: "2026-10-29T00:00:00Z", updatedBy: "a</script>@x" })],
    ["ci", renderCiPage()],
    ["evals", renderEvalsPage()],
    ["alerts", renderAlertsPage()],
  ];

  it.each(pages)("%s page script parses", (_name, html) => {
    expect(() => new Function(scriptOf(html))).not.toThrow();
  });

  it.each(pages)("%s page has no unfilled placeholders", (_name, html) => {
    expect(html).not.toMatch(/__[A-Z_]+__/);
  });

  it.each(pages)("%s page gets the shared cut-offs, its own name and the alert count", (name, html) => {
    // The cards score against TH and MIN; without them every page script stops at its first card.
    expect(html).toMatch(/var BASE=[^;]*,TH=\{"releaseAgeDays":\{"good":35,"warn":60,"higher":false\}[^;]*,MIN=\{"people":10/);
    expect(scriptOf(html)).toMatch(new RegExp(`^var PAGE="${name}";`));
    expect(html).toContain('id="bell-n"');
  });
});
