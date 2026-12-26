import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ALERT_PAGES,
  RULES,
  alertsPayload,
  checkAlerts,
  ciFindings,
  developerFindings,
  evaluate,
  growthFindings,
  notify,
  reconcile,
  saveMute,
  saveRuleOption,
  webhookBody,
  webhookConfig,
  type AlertRow,
  type Evaluation,
  type Finding,
} from "../src/alerts";
import { renderAlertsPage } from "../src/alertspage";
import { renderEvalsPage } from "../src/evalspage";
import worker from "../src/index";
import { renderGrowthPage } from "../src/growthpage";
import { renderCiPage, renderDevelopersPage } from "../src/page";
import { TH } from "../src/thresholds";
import { runPage } from "./client";
import { memoryD1 } from "./d1";

const NOW = new Date("2026-11-18T12:00:00Z");
const DAY = 86_400_000;
const ago = (days: number) => new Date(NOW.getTime() - days * DAY).toISOString();
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});
afterEach(() => vi.useRealTimers());

const log = (db: D1Database, source: string, ok: number, hoursAgo: number, detail = "ok") =>
  db.prepare("INSERT INTO collect_log (finished_at, source, ok, detail) VALUES (?, ?, ?, ?)").bind(new Date(NOW.getTime() - hoursAgo * 3_600_000).toISOString(), source, ok, detail).run();
const finding = (over: Partial<Finding> = {}): Finding => ({ rule: "ci.pass-rate", key: "ci.pass-rate", page: "ci", severity: "warn", title: "Pass rate on main is 85%", detail: "17 of 20 runs.", href: "/admin/ci#k-k-pass", ...over });
const ev = (findings: Finding[], checked = ALERT_PAGES): Evaluation => ({ findings, checked: [...checked], errors: [] });
const rows = async (db: D1Database) => (await db.prepare("SELECT * FROM alerts ORDER BY id").all<AlertRow>()).results;
const ok = () => new Response("ok", { status: 200 });

describe("the rule catalogue", () => {
  it("lists each rule once, on a page this configuration shows, and none for the Evals page it switched off", () => {
    const ids = RULES.map((r) => r.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ALERT_PAGES).not.toContain("evals");
    for (const r of RULES) expect(ALERT_PAGES).toContain(r.page);
    expect(ids.filter((id) => id.startsWith("evals.") || id === "collect.behind")).toEqual([]);
    // The example config has a registry and a test workflow, so their rules are on.
    expect(ids).toEqual(expect.arrayContaining(["users.package-downloads", "ci.tests"]));
  });

  it("states the same cut-offs the cards use", () => {
    expect(RULES.find((r) => r.id === "users.release-age")!.what).toContain(`after ${TH.releaseAgeDays.good}, red after ${TH.releaseAgeDays.warn}`);
    expect(RULES.find((r) => r.id === "ci.pass-rate")!.what).toContain("Amber below 90%, red below 80%");
  });
});

describe("evaluate", () => {
  it("finds nothing and fails nowhere on an empty database", async () => {
    expect(await evaluate({ DB: memoryD1() }, NOW.getTime())).toEqual({ findings: [], checked: ALERT_PAGES, errors: [] });
  });

  it("raises failing and stale sources, counts a source that never succeeded from its last attempt, and ignores sources this project does not collect", async () => {
    const db = memoryD1();
    await log(db, "releases", 1, 1);
    await log(db, "runs", 1, 30);
    await log(db, "runs", 0, 1, "HTTP 500 from GitHub");
    await log(db, "issues", 1, 50);
    await log(db, "commits", 0, 40, "HTTP 401");
    await log(db, "code stats", 1, 1); // the old name of code-stats
    await log(db, "coverage", 0, 1, "not a source here");
    await log(db, "alerts", 0, 1, "the check reports itself");
    const data = (await evaluate({ DB: db }, NOW.getTime())).findings.filter((f) => f.page === "data");
    expect(data.map((f) => f.key).sort()).toEqual(["collect.failed:commits", "collect.failed:runs", "collect.stale"]);
    const stale = data.find((f) => f.key === "collect.stale")!;
    expect(stale.title).toBe("Not collected recently: commits, issues");
    expect(stale.detail).toContain("No successful collection of issues since");
    expect(stale.detail).toContain("Never collected successfully: commits.");
    expect(stale.href).toBe("/admin/alerts#sources");
  });

  it("says collection has stopped when nothing at all was tried for 36 hours", async () => {
    const db = memoryD1();
    for (const s of ["releases", "issues", "runs"]) await log(db, s, 1, 40);
    const stale = (await evaluate({ DB: db }, NOW.getTime())).findings.find((f) => f.rule === "collect.stale")!;
    expect(stale.title).toBe("Collection has stopped");
    expect(stale.detail).toContain("cron trigger");
  });

  it("reports a group that cannot be checked as an error, not as nothing found, and leaves its open alerts alone", async () => {
    const db = memoryD1();
    await reconcile(db, ev([finding({ rule: "growth.stars", key: "growth.stars", page: "growth" }), finding({ rule: "collect.failed", key: "collect.failed:runs", page: "data" })]), NOW.getTime());
    const env = { DB: db, MAINTAINER_LOGINS: "not a login!" };
    await expect(checkAlerts(env, async () => ok(), NOW.getTime())).rejects.toThrow(/growth: MAINTAINER_LOGINS has entries that are not GitHub logins/);
    const after = await rows(db);
    expect(after.find((a) => a.key === "growth.stars")!.resolved_at).toBeNull();
    // Data was checked and no longer finds the failure, so that one closes.
    expect(after.find((a) => a.key === "collect.failed:runs")!.resolved_at).not.toBeNull();
    const check = await db.prepare("SELECT ok, detail FROM alert_checks").first<{ ok: number; detail: string }>();
    expect(check!.ok).toBe(0);
    expect(check!.detail).toMatch(/Could not check: growth: .* \| developers: /);
  });
});

describe("one rule per page", () => {
  it("users: an old release and release files no rule recognises", async () => {
    const db = memoryD1();
    await db.prepare("INSERT INTO releases (tag, published_at, prerelease, html_url) VALUES ('v1.0.0', ?, 0, 'https://x')").bind(ago(70)).run();
    for (const [asset, n] of [["app.exe", 10], ["mystery.bin", 3]] as const) {
      await db.prepare("INSERT INTO asset_snapshots (day, tag, asset, downloads) VALUES (?, 'v1.0.0', ?, ?)").bind(ago(0).slice(0, 10), asset, n).run();
    }
    const users = (await evaluate({ DB: db }, NOW.getTime())).findings.filter((f) => f.page === "users");
    expect(users.map((f) => [f.key, f.severity])).toEqual([["users.release-age", "bad"], ["users.unclassified", "warn"]]);
    expect(users[0]!.title).toBe("70 days since the last release");
    expect(users[1]!.detail).toContain("3 with no OS and 3 with no product");
    expect(users[1]!.detail).toContain("OS_RULES or PRODUCT_RULES in src/config.ts");
  });

  it("ci: a workflow failing its last three build runs, and the pass rate it drags down", async () => {
    const db = memoryD1();
    const runs: [string, number][] = [["success", 6], ["success", 5], ["success", 4], ["failure", 3], ["failure", 2], ["failure", 1]];
    for (const [i, [c, d]] of runs.entries()) {
      await db
        .prepare("INSERT INTO workflow_runs (id, workflow, branch, event, status, conclusion, head_sha, run_attempt, created_at, duration_s) VALUES (?, 'Build', 'main', 'push', 'completed', ?, ?, 1, ?, 60)")
        .bind(i + 1, c, `sha${i}`, ago(d))
        .run();
    }
    // A pull-request run is not a build of main.
    await db.prepare("INSERT INTO workflow_runs (id, workflow, branch, event, status, conclusion, head_sha, run_attempt, created_at, duration_s) VALUES (99, 'Build', 'feature', 'pull_request', 'completed', 'success', 'x', 1, ?, 60)").bind(ago(0.5)).run();
    const ci = (await evaluate({ DB: db }, NOW.getTime())).findings.filter((f) => f.page === "ci");
    expect(Object.fromEntries(ci.map((f) => [f.key, f.severity]))).toEqual({ "ci.pass-rate": "bad", "ci.workflows-below": "warn", "ci.workflow-broken:Build": "bad" });
    expect(ci.find((f) => f.rule === "ci.workflow-broken")!.href).toBe("/admin/ci?wf=Build#outcomes");
  });

  const growth = (over: Record<string, unknown> = {}) => ({
    from: "2026-10-19",
    days: 30,
    notCollected: { issues: null, commits: null },
    forkCheck: { listed: 100, github: 100 },
    current: { starGrowth: 0.01, starRate30: 0.01, stars: 10, forkGrowth: 0.04, forkRate30: 0.04, forks: 4, active: 12, newContributors: 6, externalShare: 0.3, prsMerged: 20, busFactor: 1 },
    previous: { forkGrowth: 0.04, active: 12 },
    newcomers: { rate: 0.3, cohort: 12, returned: 4 },
    downloads: null,
    ...over,
  });

  it("growth: star growth under its target, and a bus factor of one, against TARGETS", () => {
    expect(growthFindings(growth()).map((f) => [f.key, f.severity])).toEqual([["growth.stars", "bad"], ["growth.bus-factor", "warn"]]);
  });

  it("growth: nothing about people when commits were never collected", () => {
    const found = growthFindings(growth({ notCollected: { issues: null, commits: { empty: true, reason: "Commits have not been collected yet." } } }));
    expect(found.map((f) => f.key)).toEqual(["growth.stars"]);
  });

  const summary = (over: Record<string, unknown> = {}) => ({
    prsOpened: 20, prsMerged: 5, issuesOpened: 10, issuesClosed: 12, openIssues: 100, openPrs: 5, staleOpenPrs: 0, commits: 50, contributors: 10,
    medianDaysToMerge: 0.5, p90DaysToMerge: 1, medianDaysToClose: 60, p90DaysToClose: 300, ...over,
  });

  it("developers: too few PRs merged, and no time-to-close alarm while issues close faster than they open", () => {
    const found = developerFindings({ summary: summary(), previous: summary({ openIssues: 100, contributors: 10, prsMerged: 5 }), notCollected: { issues: null, commits: null } });
    expect(found.map((f) => [f.key, f.severity])).toEqual([["dev.merged", "bad"]]);
    expect(found[0]!.href).toBe("/admin/developers#k-k-merged");
  });

  it("developers: no issue or PR rule when issues were never collected", () => {
    expect(developerFindings({ summary: summary(), previous: null, notCollected: { issues: { empty: true, reason: "x" }, commits: null } })).toEqual([]);
  });
});

describe("reconcile", () => {
  it("opens an alert, keeps one row while the condition holds, and closes it when a check no longer finds it", async () => {
    const db = memoryD1();
    const t0 = NOW.getTime();
    expect((await reconcile(db, ev([finding()]), t0)).opened).toHaveLength(1);
    const c1 = await reconcile(db, ev([finding({ severity: "bad", detail: "15 of 20 runs." })]), t0 + DAY);
    expect(c1.opened).toHaveLength(0);
    expect(c1.escalated.map((a) => a.key)).toEqual(["ci.pass-rate"]);
    let [row] = await rows(db);
    expect([row!.severity, row!.detail, row!.first_seen, row!.last_seen]).toEqual(["bad", "15 of 20 runs.", new Date(t0).toISOString(), new Date(t0 + DAY).toISOString()]);
    // A check that did not reach the CI page leaves its alerts as they were.
    expect((await reconcile(db, ev([], ["data"]), t0 + 2 * DAY)).resolved).toHaveLength(0);
    expect((await reconcile(db, ev([]), t0 + 3 * DAY)).resolved.map((a) => a.key)).toEqual(["ci.pass-rate"]);
    [row] = await rows(db);
    expect(row!.resolved_at).toBe(new Date(t0 + 3 * DAY).toISOString());
    // The same condition coming back is a new occurrence.
    await reconcile(db, ev([finding()]), t0 + 4 * DAY);
    expect((await rows(db)).map((a) => a.resolved_at == null)).toEqual([false, true]);
  });

  it("updates, rather than duplicates, an alert another check opened in the meantime", async () => {
    const db = memoryD1();
    await reconcile(db, ev([finding()]), NOW.getTime());
    // This check read the open alerts before the other one stored its own.
    let raced = 0;
    const stale = {
      ...db,
      prepare: (sql: string) =>
        sql === "SELECT * FROM alerts WHERE resolved_at IS NULL" ? { all: async () => (raced++, { results: [] }) } : db.prepare(sql),
      batch: db.batch,
    } as unknown as D1Database;
    await reconcile(stale, ev([finding({ detail: "newer" })]), NOW.getTime() + 60_000);
    expect(raced).toBe(1);
    const all = await rows(db);
    expect(all).toHaveLength(1);
    expect([all[0]!.detail, all[0]!.last_seen]).toEqual(["newer", new Date(NOW.getTime() + 60_000).toISOString()]);
  });

  it("closes the alerts of a rule turned off, even where the check did not run, and ignores what it finds", async () => {
    const db = memoryD1();
    await reconcile(db, ev([finding()]), NOW.getTime());
    await saveRuleOption(db, "ci.pass-rate", false, true, "alice@example.com");
    const c = await reconcile(db, ev([finding()], ["data"]), NOW.getTime() + DAY);
    expect([c.opened.length, c.resolved.length]).toEqual([0, 1]);
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alerts WHERE resolved_at IS NULL").first()).toEqual({ n: 0 });
  });

  it("closes alerts of a rule this configuration no longer has", async () => {
    const db = memoryD1();
    await db.prepare("INSERT INTO alerts (key, rule, page, severity, title, detail, href, first_seen, last_seen) VALUES ('evals.stale:x', 'evals.stale', 'evals', 'warn', 't', 'd', '/admin/evals', ?, ?)").bind(ago(1), ago(1)).run();
    expect((await reconcile(db, ev([]), NOW.getTime())).resolved.map((a) => a.key)).toEqual(["evals.stale:x"]);
  });

  it("refuses options for a rule it does not have, including one of a switched-off page", async () => {
    await expect(saveRuleOption(memoryD1(), "ci.nope", true, true, "a@x")).rejects.toThrow(/Unknown alert rule "ci.nope"/);
    await expect(saveRuleOption(memoryD1(), "evals.stale", true, true, "a@x")).rejects.toThrow(/Unknown alert rule/);
  });

  it("clears a mute when its alert resolves, so the condition coming back is seen", async () => {
    const db = memoryD1();
    await reconcile(db, ev([finding()]), NOW.getTime());
    await saveMute(db, "ci.pass-rate", 7, "alice@example.com", NOW);
    expect(((await alertsPayload({ DB: db }, NOW.getTime())).open as { mutedUntil: string }[])[0]!.mutedUntil).toBe(ago(-7));
    await reconcile(db, ev([]), NOW.getTime() + DAY);
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alert_mutes").first()).toEqual({ n: 0 });
    await expect(saveMute(db, "ci.pass-rate", 7, "a@x", NOW)).rejects.toThrow(/No open alert has the key/);
    await expect(saveMute(db, "ci.pass-rate", 91, "a@x", NOW)).rejects.toThrow(/0 \(unmute\) to 90/);
  });
});

describe("the webhook", () => {
  const hook = { ALERT_WEBHOOK_URL: "https://hooks.example/abc", ALERT_WEBHOOK_FORMAT: "slack", ADMIN_URL: "https://dash.example/admin/" };

  it("is off when no address is set, and an error when set halfway", () => {
    expect(webhookConfig({ DB: memoryD1() })).toBeNull();
    expect(webhookConfig({ DB: memoryD1(), ...hook })).toEqual({ url: "https://hooks.example/abc", format: "slack", adminUrl: "https://dash.example/admin" });
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_URL: "http://hooks.example" })).toThrow(/must be one valid https:\/\/ address/);
    for (const bad of ["https://hooks.example/a b", "https://"]) {
      expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_URL: bad })).toThrow(/^ALERT_WEBHOOK_URL must be one valid https:\/\/ address\. Set it again with `npx wrangler secret put ALERT_WEBHOOK_URL`\.$/);
    }
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_FORMAT: "" })).toThrow(/ALERT_WEBHOOK_FORMAT is not; set it to one of slack, discord, json/);
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_FORMAT: "teams" })).toThrow(/ALERT_WEBHOOK_FORMAT is "teams"/);
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ADMIN_URL: "" })).toThrow(/ADMIN_URL is not an https:\/\/ address/);
  });

  const row = (i: number, over: Partial<AlertRow> = {}): AlertRow => ({ ...finding({ key: `k${i}`, severity: "bad", detail: "x".repeat(300) }), id: i, first_seen: ago(1), last_seen: ago(0), resolved_at: null, notified_at: null, ...over });

  it("sends Slack text, Discord content cut to fit with a count of the rest, and JSON with links into the dashboard", () => {
    expect(Object.keys(webhookBody("slack", "https://dash.example/admin", [row(1)], []))).toEqual(["text"]);
    const discord = webhookBody("discord", "https://dash.example/admin", Array.from({ length: 30 }, (_, i) => row(i)), [row(99)]).content as string;
    expect(discord.length).toBeLessThanOrEqual(2000);
    expect(discord).toMatch(/^Example dashboard: 30 new red alerts, 1 resolved\n/);
    expect(discord).toMatch(/… and \d+ more\nhttps:\/\/dash\.example\/admin\/alerts$/);
    const json = webhookBody("json", "https://dash.example/admin", [row(1)], [row(2, { resolved_at: ago(0) })]) as { opened: { url: string }[]; resolved: unknown[]; url: string };
    expect(json.opened[0]!.url).toBe("https://dash.example/admin/ci#k-k-pass");
    expect([json.resolved.length, json.url]).toEqual([1, "https://dash.example/admin/alerts"]);
  });

  it("keeps the webhook address out of every error when the send itself fails", async () => {
    const db = memoryD1();
    const env = { DB: db, ...hook };
    await reconcile(db, ev([finding({ severity: "bad" })]), NOW.getTime());
    const down = async (u: string) => {
      throw new TypeError(`fetch failed: ${u}`);
    };
    const err = await notify(env, down, NOW.getTime()).catch((e: Error) => e.message);
    expect(err).toMatch(/could not be reached \(TypeError\)/);
    expect(err).not.toContain("hooks.example");
    await log(db, "stars", 0, 1, "boom");
    await expect(checkAlerts(env, down, NOW.getTime())).rejects.toThrow(/could not be reached/);
    expect(JSON.stringify(await alertsPayload(env, NOW.getTime()))).not.toContain("hooks.example");
    expect((await rows(db)).every((a) => a.notified_at == null)).toBe(true);
  });

  it("retries a failed send of an opening and of a resolution at the next check, and never sends amber, muted or notify-off alerts", async () => {
    const db = memoryD1();
    const env = { DB: db, ...hook };
    await reconcile(db, ev([finding({ severity: "bad" }), finding({ key: "ci.time", rule: "ci.time" }), finding({ key: "ci.flaky", rule: "ci.flaky", severity: "bad" }), finding({ key: "ci.tests", rule: "ci.tests", severity: "bad" })]), NOW.getTime());
    await saveMute(db, "ci.flaky", 7, "a@x", NOW);
    await saveRuleOption(db, "ci.tests", true, false, "a@x");
    const bodies: string[] = [];
    const down = async (_u: string, i?: RequestInit) => (bodies.push(String(i?.body)), new Response("", { status: 500 }));
    const up = async (_u: string, i?: RequestInit) => (bodies.push(String(i?.body)), ok());
    await expect(notify(env, down, NOW.getTime())).rejects.toThrow(/answered HTTP 500/);
    expect((await rows(db)).every((a) => a.notified_at == null)).toBe(true);
    expect(await notify(env, up, NOW.getTime())).toBe("sent 1 new and 0 resolved");
    expect(JSON.parse(bodies.at(-1)!).text).toContain("CI: Pass rate on main is 85%");
    expect(await notify(env, up, NOW.getTime())).toBe("nothing to send");
    await reconcile(db, ev([]), NOW.getTime() + DAY);
    await expect(notify(env, down, NOW.getTime() + DAY)).rejects.toThrow(/HTTP 500/);
    expect((await rows(db)).find((a) => a.key === "ci.pass-rate")!.resolve_notified_at).toBeNull();
    // Only the one whose opening was sent gets a resolution.
    expect(await notify(env, up, NOW.getTime() + DAY)).toBe("sent 0 new and 1 resolved");
    expect(JSON.parse(bodies.at(-1)!).text).toContain("✅ Resolved: CI: Pass rate on main is 85%");
    expect(await notify(env, up, NOW.getTime() + DAY)).toBe("nothing to send");
  });

  it("gives up on a webhook that never answers, and sends again at the next check", async () => {
    const db = memoryD1();
    await reconcile(db, ev([finding({ severity: "bad" })]), NOW.getTime());
    const limit = vi.spyOn(AbortSignal, "timeout").mockReturnValue(AbortSignal.abort(new DOMException("too slow", "TimeoutError")));
    const silent = (_u: string, init?: RequestInit) =>
      new Promise<Response>((_, reject) => {
        if (init?.signal?.aborted) reject(init.signal.reason);
      });
    await expect(notify({ DB: db, ...hook }, silent, NOW.getTime())).rejects.toThrow(/could not be reached \(TimeoutError\)/);
    expect(limit).toHaveBeenCalledWith(15_000);
    limit.mockRestore();
    expect((await rows(db)).every((a) => a.notified_at == null)).toBe(true);
  });

  it("sends an open alert again when a newer run takes its place, and drops the old run's mute", async () => {
    const db = memoryD1();
    const env = { DB: db, ...hook };
    const up = async () => ok();
    const reg = (run: string) => finding({ severity: "bad", subject: run });
    await reconcile(db, ev([reg("41")]), NOW.getTime());
    expect(await notify(env, up, NOW.getTime())).toBe("sent 1 new and 0 resolved");
    await saveMute(db, "ci.pass-rate", 7, "a@x", NOW);
    await reconcile(db, ev([reg("41")]), NOW.getTime() + DAY);
    expect(await notify(env, up, NOW.getTime() + DAY)).toBe("nothing to send");
    await reconcile(db, ev([reg("42")]), NOW.getTime() + 2 * DAY);
    expect(await notify(env, up, NOW.getTime() + 2 * DAY)).toBe("sent 1 new and 0 resolved");
  });

  it("closes a rule turned off without telling the channel it was fixed, and marks sends wider than D1 binds", async () => {
    const db = memoryD1();
    const widest: number[] = [];
    const real = db.prepare.bind(db);
    const counting = { ...db, batch: db.batch.bind(db), prepare: (sql: string) => {
      const s = real(sql);
      return { ...s, bind: (...v: unknown[]) => (widest.push(v.length), s.bind(...v)) };
    } } as unknown as D1Database;
    const env = { DB: counting, ...hook };
    await reconcile(db, ev(Array.from({ length: 150 }, (_, i) => finding({ key: `ci.pass-rate:${i}`, severity: "bad" }))), NOW.getTime());
    expect(await notify(env, async () => ok(), NOW.getTime())).toBe("sent 150 new and 0 resolved");
    expect(Math.max(...widest)).toBeLessThanOrEqual(100);
    await saveRuleOption(db, "ci.pass-rate", false, true, "a@x");
    await reconcile(db, ev([]), NOW.getTime() + DAY);
    expect(await notify(env, async () => ok(), NOW.getTime() + DAY)).toBe("nothing to send");
  });

  it("fails the check when the webhook is set halfway, after storing the alerts", async () => {
    const db = memoryD1();
    await log(db, "runs", 0, 1, "HTTP 500");
    await expect(checkAlerts({ DB: db, ALERT_WEBHOOK_URL: "https://hooks.example/abc" }, async () => ok(), NOW.getTime())).rejects.toThrow(/webhook: ALERT_WEBHOOK_URL is set but ALERT_WEBHOOK_FORMAT/);
    expect((await rows(db)).map((a) => a.key)).toEqual(["collect.failed:runs"]);
    expect(await db.prepare("SELECT ok FROM alert_checks").first()).toEqual({ ok: 0 });
  });
});

describe("alert endpoints", () => {
  const dev = { ACCESS_TEAM_DOMAIN: "", ACCESS_AUD: "", ADMIN_DEV_NO_AUTH: "1" };
  const call = (db: D1Database, path: string, init: RequestInit = {}, env: Record<string, string> = dev, ctx?: unknown) =>
    worker.fetch(new Request(`http://localhost:8787/admin${path}`, init), { DB: db, ...env } as never, ctx as never);
  const post = (body: unknown, headers: Record<string, string> = { "x-admin-action": "alerts" }) => ({ method: "POST", headers, body: JSON.stringify(body) });

  it("lists open alerts, the rules and the webhook state", async () => {
    const res = await call(memoryD1(), "/api/alerts");
    expect(res.status).toBe(200);
    const body = (await res.json()) as { open: unknown[]; rules: { id: string }[]; check: unknown; stale: boolean; webhook: unknown };
    expect([body.open, body.check, body.stale, body.webhook]).toEqual([[], null, true, { on: false, format: null, error: null }]);
    expect(body.rules.map((r) => r.id)).toEqual(RULES.map((r) => r.id));
  });

  it("refuses a change without the action header or from another site", async () => {
    const db = memoryD1();
    expect((await call(db, "/api/alerts/check", post({}, {}))).status).toBe(403);
    expect((await call(db, "/api/alerts/check", post({}, { "x-admin-action": "alerts", origin: "https://evil.example" }))).status).toBe(403);
    expect((await call(db, "/api/alerts/rule", post({ rule: "ci.pass-rate", enabled: false, notify: true }, { "x-admin-action": "collect" }))).status).toBe(403);
  });

  it("runs a check on request and saves rule options for a signed-in person", async () => {
    const db = memoryD1();
    const res = await call(db, "/api/alerts/check", post({}));
    expect([res.status, await res.text()]).toEqual([200, "0 red and 0 amber open; 0 opened, 0 resolved; webhook: no webhook set"]);
    expect((await call(db, "/api/alerts/rule", post({ rule: "ci.pass-rate", enabled: false, notify: true }))).status).toBe(200);
    expect(await db.prepare("SELECT enabled, updated_by FROM alert_rules").first()).toEqual({ enabled: 0, updated_by: "dev@localhost" });
    expect((await call(db, "/api/alerts/rule", post({ rule: "ci.pass-rate" }))).status).toBe(400);
    const unknown = await call(db, "/api/alerts/rule", post({ rule: "ci.nope", enabled: true, notify: true }));
    expect([unknown.status, await unknown.text()]).toEqual([400, expect.stringContaining('Unknown alert rule "ci.nope"')]);
    expect((await call(db, "/api/alerts/mute", post({ key: "ci.pass-rate", days: 7 }))).status).toBe(400);
    expect((await call(db, "/api/alerts/nope", post({}))).status).toBe(404);
  });

  it("lets a service token run a check but not change options", async () => {
    const db = memoryD1();
    const access = { ACCESS_TEAM_DOMAIN: "team.cloudflareaccess.com", ACCESS_AUD: "aud" };
    const ctx = { access: { aud: "aud", getIdentity: async () => undefined } };
    expect((await call(db, "/api/alerts/check", post({}), access, ctx)).status).toBe(200);
    const res = await call(db, "/api/alerts/mute", post({ key: "x", days: 7 }), access, ctx);
    expect([res.status, await res.text()]).toEqual([403, expect.stringContaining("sign in as a person")]);
  });

  it("serves the Alerts page", async () => {
    const res = await call(memoryD1(), "/alerts");
    expect(res.status).toBe(200);
    expect(await res.text()).toContain('id="check"');
  });
});

describe("alerts on the pages", () => {
  const open = (over: Record<string, unknown>) => ({ ...finding(), mutedUntil: null, card: false, ...over });
  const payload = (list: unknown[], over: Record<string, unknown> = {}) => ({ open: list, windowDays: 30, stale: false, check: { finished_at: ago(0), ok: 1, detail: "" }, ...over });

  it("counts open alerts beside the Alerts tab, muted ones left out, and says when it cannot", () => {
    const p = runPage(renderCiPage());
    const D = p<Record<string, unknown>>("D");
    D.alerts = payload([open({ severity: "bad" }), open({ key: "b" }), open({ key: "c", mutedUntil: ago(-1) })]);
    p("drawBell()");
    expect([p.el("bell-n").textContent, p.el("bell-n").className]).toEqual(["2", "bell-n bad"]);
    D.alerts = payload([], { stale: true });
    p("drawBell()");
    expect(p.el("bell-n").textContent).toBe("!");
    D.alerts = null;
    p("loadAlerts.err='HTTP 500'");
    p("drawBell()");
    expect(p.el("bell-n").textContent).toBe("?");
  });

  it("lists this page's alerts and data alerts that no card already shows", () => {
    const p = runPage(renderCiPage());
    p<Record<string, unknown>>("D").alerts = payload([
      open({ card: true, title: "carded" }),
      open({ rule: "ci.workflow-broken", key: "ci.workflow-broken:Build", severity: "bad", title: "Build has failed", href: "/admin/ci?wf=Build#outcomes" }),
      open({ rule: "collect.failed", key: "collect.failed:runs", page: "data", title: "Data source failing: runs" }),
      open({ rule: "users.unclassified", key: "users.unclassified", page: "users", title: "elsewhere" }),
    ]);
    p("drawPageAlerts()");
    const h = p.el("alerts-here").innerHTML;
    expect(h).toContain("Build has failed");
    expect(h).toContain("Data source failing: runs");
    expect(h).not.toContain("carded");
    expect(h).not.toContain("elsewhere");
    expect(h).toContain('href="/admin/alerts"');
  });

  it("shows a carded alert in the bar once the page's window or filters differ from what the alert measured", () => {
    const carded = [open({ card: true, title: "carded" })];
    const bar = (html: string, search: string, tweak = "") => {
      const p = runPage(html, search);
      p<Record<string, unknown>>("D").alerts = payload(carded.map((a) => ({ ...a, page: p<string>("PAGE") })));
      if (tweak) p(tweak);
      p("drawPageAlerts()");
      return p.el("alerts-here").innerHTML;
    };
    expect(bar(renderCiPage(), "?range=30")).not.toContain("carded");
    expect(bar(renderCiPage(), "?range=7")).toContain("carded");
    expect(bar(renderDevelopersPage(), "?range=30")).not.toContain("carded");
    expect(bar(renderDevelopersPage(), "?range=30&bots=1")).toContain("carded");
    expect(bar(renderDevelopersPage(), "?range=30&exclude=alice")).toContain("carded");
    const evalsAlert = "D.evals={suite:'unit'};D.alerts.open[0].key='evals.regressions:unit'";
    expect(bar(renderEvalsPage(), "?range=30", evalsAlert)).not.toContain("carded");
    expect(bar(renderEvalsPage(), "?range=30&trig=pr", evalsAlert)).toContain("carded");
    expect(bar(renderEvalsPage(), "?range=30&tier=full", evalsAlert)).toContain("carded");
  });

  it("on Evals, counts a card as covering only the suite it shows", () => {
    const p = runPage(renderEvalsPage());
    const D = p<Record<string, unknown>>("D");
    D.evals = { suite: "unit" };
    D.alerts = payload([
      open({ rule: "evals.regressions", key: "evals.regressions:unit", page: "evals", card: true, title: "unit regressed" }),
      open({ rule: "evals.regressions", key: "evals.regressions:e2e", page: "evals", card: true, title: "e2e regressed" }),
    ]);
    p("drawPageAlerts()");
    expect(p.el("alerts-here").innerHTML).not.toContain("unit regressed");
    expect(p.el("alerts-here").innerHTML).toContain("e2e regressed");
  });

  it("draws the Alerts page from the payload, with links to the configured pages only", () => {
    const p = runPage(renderAlertsPage());
    p<Record<string, unknown>>("D").alerts = {
      ...payload([open({ severity: "bad" })]),
      resolved: [],
      rules: RULES.map((r) => ({ ...r, enabled: true, notify: true })),
      webhook: { on: false, format: null, error: null },
      staleHours: 36,
      sources: [{ source: "runs", finished_at: ago(0), ok: 0, detail: "HTTP 500" }],
    };
    p("draw()");
    expect(p.el("open").innerHTML).toContain("Pass rate on main is 85%");
    expect(p.el("rules").innerHTML).toContain('href="/admin/ci"');
    expect(p.el("rules").innerHTML).not.toContain("/admin/evals");
    expect(p.el("sources-t").innerHTML).toContain("Failed: HTTP 500");
  });
});

describe("each card and its alert agree", () => {
  /** Levels the page's own cards gave, by card id, amber and red only. */
  const cardLevels = (p: ReturnType<typeof runPage>, keys: string[]) => {
    p("ATTN=[]");
    p("drawKpis()");
    const attn = p<{ key: string; lv: string }[]>("ATTN");
    return Object.fromEntries(attn.filter((a) => keys.includes(a.key) && (a.lv === "bad" || a.lv === "warn")).map((a) => [a.key, a.lv]));
  };
  const cardRules = new Set(RULES.filter((r) => r.card).map((r) => r.id));
  const alertLevels = (found: Finding[]) => Object.fromEntries(found.filter((f) => cardRules.has(f.rule)).map((f) => [/#k-(.+)$/.exec(f.href)![1]!, f.severity]));

  const devSummary = (over: Record<string, unknown> = {}) => ({
    prsOpened: 20, prsMerged: 14, issuesOpened: 20, issuesClosed: 19, openIssues: 100, openPrs: 20, staleOpenPrs: 1, commits: 80, contributors: 12,
    medianDaysToMerge: 0.5, p90DaysToMerge: 2, medianDaysToClose: 5, p90DaysToClose: 40, ...over,
  });
  const devCases: [string, Record<string, unknown>][] = [
    ["healthy", { summary: devSummary(), previous: devSummary() }],
    ["everything off", { summary: devSummary({ prsOpened: 30, prsMerged: 12, issuesClosed: 10, openIssues: 130, staleOpenPrs: 8, contributors: 4, medianDaysToMerge: 5, p90DaysToMerge: 9, medianDaysToClose: 40, p90DaysToClose: 200 }), previous: devSummary({ prsMerged: 30 }) }],
    ["pace only", { summary: devSummary({ prsMerged: 16, prsOpened: 18 }), previous: devSummary({ prsMerged: 40 }) }],
    ["slow close while closing keeps up", { summary: devSummary({ issuesClosed: 25, medianDaysToClose: 40, p90DaysToClose: 300 }), previous: devSummary() }],
    ["too few to score", { summary: devSummary({ prsOpened: 5, prsMerged: 1, issuesOpened: 4, issuesClosed: 0, openPrs: 3, staleOpenPrs: 3 }), previous: devSummary({ openIssues: 5, contributors: 3, prsMerged: 4 }) }],
    ["no previous window", { summary: devSummary({ prsMerged: 5 }), previous: null }],
    ["issues not collected", { summary: devSummary({ prsMerged: 1 }), previous: devSummary(), notCollected: { issues: { empty: true, reason: "x" }, commits: null } }],
  ];
  it.each(devCases)("developers: %s", (name, m) => {
    const momentum = { window: { since: "2026-10-19T12:00:00Z", until: "2026-11-18T12:00:00Z" }, notCollected: { issues: null, commits: null }, people: [], ...m };
    const p = runPage(renderDevelopersPage());
    p<Record<string, unknown>>("D").momentum = momentum;
    const cards = cardLevels(p, ["k-merged", "k-closed", "k-open", "k-prs", "k-commits", "k-ttm", "k-ttc"]);
    expect(cards).toEqual(alertLevels(developerFindings(momentum)));
    if (name === "everything off") expect(Object.keys(cards).sort()).toEqual(["k-closed", "k-commits", "k-merged", "k-open", "k-prs", "k-ttc", "k-ttm"]);
  });

  const growthOf = (c: Record<string, unknown> = {}, over: Record<string, unknown> = {}) => ({
    from: "2026-10-19", through: "2026-11-17", days: 30,
    notCollected: { issues: null, commits: null },
    forkCheck: { listed: 100, github: 100 },
    current: { starGrowth: 0.05, starRate30: 0.05, stars: 50, forkGrowth: 0.04, forkRate30: 0.04, forks: 4, active: 20, newContributors: 12, externalShare: 0.5, prsMerged: 40, busFactor: 4, ...c },
    previous: { forkGrowth: 0.04, active: 20 },
    newcomers: { rate: 0.4, cohort: 20, returned: 8 },
    downloads: { packages: { total: 1000, previous: 900, growth: 0.11, first: "2026-01-01", through: "2026-11-17" }, installs: { total: 500, previous: 600, growth: -0.17, first: "2026-01-01", through: "2026-11-17" } },
    ...over,
  });
  const growthCases: [string, Record<string, unknown>][] = [
    ["healthy", growthOf()],
    ["everything low", growthOf({ starRate30: 0.001, forkRate30: 0.001, active: 10, newContributors: 1, externalShare: 0.05, busFactor: 1 }, { newcomers: { rate: 0.05, cohort: 20, returned: 1 }, downloads: { packages: { total: 100, previous: 900, growth: -0.89, first: "2026-01-01", through: "2026-11-17" }, installs: { total: 0, previous: 0, growth: null, first: null, through: null } } })],
    ["forks counted twice", growthOf({ forkRate30: 0.001, forkGrowth: 0.5 }, { forkCheck: { listed: 200, github: 100 } })],
    ["a short window", growthOf({ starRate30: 0.001 }, { days: 14 })],
    ["commits not collected", growthOf({ busFactor: 1, active: 30 }, { notCollected: { issues: null, commits: { empty: true, reason: "x" } } })],
  ];
  it.each(growthCases)("growth: %s", (name, g) => {
    const p = runPage(renderGrowthPage());
    p<Record<string, unknown>>("D").growth = g;
    const cards = cardLevels(p, ["g-stars", "g-forks", "g-active", "g-new", "g-pkg", "g-inst", "g-ret", "g-ext", "g-bus"]);
    expect(cards).toEqual(alertLevels(growthFindings(g)));
    if (name === "everything low") expect(Object.keys(cards).sort()).toEqual(["g-active", "g-bus", "g-ext", "g-forks", "g-new", "g-pkg", "g-ret", "g-stars"]);
  });

  const wf = (workflow: string, passed: number, failed: number) => ({ workflow, passed, failed, passRate: passed + failed ? passed / (passed + failed) : null });
  const ciOf = (workflows: unknown[], commits = 40, flakyCommits = 0) => ({ coverage: { first: "2026-01-01", through: "2026-11-17" }, main: { workflows, commits, flakyCommits }, branches: [], workflows: [] });
  const testsOf = (rows: unknown[]) => ({ rows });
  const timeOf = (cur: number, prev: number | null) => ({ current: [{ workflow: "Build", seconds: cur }], previous: prev == null ? null : [{ workflow: "Build", seconds: prev }] });
  const ciCases: [string, unknown, unknown, unknown][] = [
    ["healthy", ciOf([wf("Build", 40, 1), wf("Lint", 20, 0)]), testsOf([{ day: "2026-11-01", total: 100, failed: 0, errors: 0 }, { day: "2026-11-17", total: 101, failed: 0, errors: 0 }]), timeOf(1000, 1000)],
    ["everything off", ciOf([wf("Build", 10, 10), wf("Lint", 4, 2), wf("Docs", 2, 8), wf("E2E", 1, 9)], 40, 4), testsOf([{ day: "2026-11-01", total: 100, failed: 0, errors: 0 }, { day: "2026-11-17", total: 101, failed: 2, errors: 0 }]), timeOf(2000, 1000)],
    ["tests shrinking", ciOf([wf("Build", 40, 1)]), testsOf([{ day: "2026-11-01", total: 100, failed: 0, errors: 0 }, { day: "2026-11-17", total: 90, failed: 0, errors: 0 }]), timeOf(1200, 1000)],
    ["too few runs", ciOf([wf("Build", 2, 2)], 5, 3), testsOf([]), timeOf(1000, null)],
  ];
  it.each(ciCases)("ci: %s", (name, ci, tests, ct) => {
    const p = runPage(renderCiPage());
    Object.assign(p<Record<string, unknown>>("D"), { ci, tests, citime: ct });
    const cards = cardLevels(p, ["k-pass", "k-below", "k-flaky", "k-tests", "k-time"]);
    expect(cards).toEqual(alertLevels(ciFindings(ci, tests, ct)));
    if (name === "everything off") expect(Object.keys(cards).sort()).toEqual(["k-below", "k-flaky", "k-pass", "k-tests", "k-time"]);
  });
});
