// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Alerts against real SQLite: what the rules find, how alerts open and close, and what is sent.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RULES, alertsPayload, checkAlerts, evaluate, notify, reconcile, saveMute, saveRuleOption, webhookBody, webhookConfig, type AlertRow, type Finding } from "../src/alerts";
import { insertMany, writeAtomic } from "../src/collector";
import { memoryD1 } from "./d1";

const auth = vi.hoisted(() => ({ who: "maintainer@amd.com" }));
vi.mock("../src/auth", async (orig) => ({ ...(await orig<typeof import("../src/auth")>()), authenticate: async () => auth.who }));
const { default: worker } = await import("../src/index");

const DAY = 86_400_000;
const NOW = new Date("2026-06-15T12:00:00.000Z");
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});
afterEach(() => {
  vi.useRealTimers();
});
const iso = (daysAgo: number) => new Date(Date.now() - daysAgo * DAY).toISOString();
const put = (db: D1Database, table: string, cols: string[], rows: unknown[][]) => writeAtomic(db, insertMany(db, table, cols, rows));
const env = (db: D1Database, over: Record<string, string> = {}) => ({ DB: db, MAINTAINER_LOGINS: "alice", ...over });
const keys = (f: Finding[]) => f.map((x) => `${x.key}=${x.severity}`).sort();
const WF = ["id", "workflow", "branch", "event", "status", "conclusion", "head_sha", "run_attempt", "created_at", "duration_s"];
const finding = (key: string, severity: "bad" | "warn" = "bad", page: Finding["page"] = "ci"): Finding => ({ rule: key.split(":")[0]!, key, page, severity, title: `T ${key}`, detail: "d", href: "/admin/ci" });
const everything = (findings: Finding[]) => ({ findings, checked: ["data", "users", "growth", "developers", "ci", "evals"] as Finding["page"][], errors: [] });

describe("the rule catalogue", () => {
  it("names each rule once and puts it on a real page", () => {
    expect(new Set(RULES.map((r) => r.id)).size).toBe(RULES.length);
    for (const r of RULES) expect(["data", "users", "growth", "developers", "ci", "evals"]).toContain(r.page);
  });
});

describe("evaluate", () => {
  it("finds nothing and fails nowhere on an empty database", async () => {
    const ev = await evaluate(env(memoryD1()));
    expect(ev.errors).toEqual([]);
    expect(ev.findings).toEqual([]);
    expect(ev.checked).toHaveLength(6);
  });

  it("reports a failing data source, and one that has not been collected for days", async () => {
    const db = memoryD1();
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [
      [iso(0.1), "releases", 1, "3 releases"],
      [iso(0.1), "stars", 0, "GitHub answered 403"],
      [iso(3), "issues", 1, "ok"],
      [iso(0.1), "alerts", 0, "never an alert about itself"],
    ]);
    const data = (await evaluate(env(db))).findings.filter((f) => f.page === "data");
    expect(keys(data)).toEqual(["collect.failed:stars=bad", "collect.stale=bad"]);
    expect(data.find((f) => f.key === "collect.stale")!.title).toBe("Not collected recently: issues");
    expect(data.find((f) => f.key === "collect.failed:stars")!.detail).toBe("GitHub answered 403");
  });

  it("says collection has stopped when nothing was even tried lately, including for a source that never worked", async () => {
    const db = memoryD1();
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(7), "stars", 0, "boom"], [iso(7), "issues", 1, "ok"]]);
    const stale = (await evaluate(env(db))).findings.find((f) => f.key === "collect.stale")!;
    expect(stale).toMatchObject({ severity: "bad", title: "Collection has stopped" });
    expect(stale.detail).toContain("Never collected successfully: stars.");
    // One fresh attempt elsewhere means the job runs; only the lagging source is named.
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(0.1), "issues", 1, "ok"]]);
    expect((await evaluate(env(db))).findings.find((f) => f.key === "collect.stale")!.title).toBe("Not collected recently: stars");
  });

  it("flags an old release and a workflow that keeps failing on main, but not one that recovered", async () => {
    const db = memoryD1();
    await put(db, "releases", ["tag", "published_at", "prerelease", "html_url"], [["v1.0.0", iso(70), 0, "u"]]);
    await put(db, "asset_snapshots", ["day", "tag", "asset", "downloads"], [[iso(1).slice(0, 10), "v1.0.0", "gaia-windows-setup.exe", 10]]);
    const runs: unknown[][] = [];
    let id = 1;
    for (let d = 1; d <= 3; d++) runs.push([id++, "Broken", "main", "push", "completed", "failure", "s" + id, 1, iso(d), 60]);
    runs.push([id++, "Recovered", "main", "push", "completed", "success", "x", 1, iso(1), 60]);
    for (let d = 2; d <= 5; d++) runs.push([id++, "Recovered", "main", "push", "completed", "failure", "s" + id, 1, iso(d), 60]);
    // Failures on a pull request say nothing about main.
    for (let d = 1; d <= 4; d++) runs.push([id++, "PrOnly", "feature", "pull_request", "completed", "failure", "s" + id, 1, iso(d), 60]);
    await put(db, "workflow_runs", WF, runs);
    const found = keys((await evaluate(env(db))).findings);
    expect(found).toContain("users.release-age=bad");
    expect(found).toContain("ci.workflow-broken:Broken=bad");
    expect(found.filter((k) => k.startsWith("ci.workflow-broken"))).toHaveLength(1);
    expect(found).toContain("ci.pass-rate=bad");
  });

  it("flags coverage under its floor", async () => {
    const db = memoryD1();
    const cols = (await db.prepare("SELECT name FROM pragma_table_info('coverage')").all<{ name: string }>()).results.map((r) => r.name);
    const base = (await db.prepare("SELECT name FROM pragma_table_info('coverage_baseline')").all<{ name: string }>()).results.map((r) => r.name);
    const row = (names: string[], v: Record<string, unknown>) => names.map((n) => (n in v ? v[n] : n.endsWith("_at") || n === "day" ? iso(1) : n === "run_id" ? 1 : "x"));
    await put(db, "coverage", cols, [row(cols, { lang: "python", area: "rag", lines: 100, covered: 70, commit_sha: "a" }), row(cols, { lang: "python", area: "llm", lines: 100, covered: 90, commit_sha: "a" })]);
    await put(db, "coverage_baseline", base, [row(base, { lang: "python", area: "rag", percent: 80, commit_sha: "b" }), row(base, { lang: "python", area: "llm", percent: 90, commit_sha: "b" })]);
    const cov = (await evaluate(env(db))).findings.filter((f) => f.rule === "ci.coverage");
    expect(cov).toHaveLength(1);
    expect(cov[0]).toMatchObject({ key: "ci.coverage:python", severity: "bad", detail: "rag 70.0% (floor 80.0%)" });
  });

  it("flags evals that went quiet, measured nothing, regressed, or failed their gate", async () => {
    const db = memoryD1();
    const RUN = ["run_id", "workflow", "event", "ref", "is_tag", "sha", "created_at", "conclusion", "tier", "agent_model", "judge_model", "minutes", "lanes", "html_url", "collected_at", "run_attempt"];
    const run = (id: number, daysAgo: number, wf: string, conclusion = "success") => [id, wf, "schedule", "main", 0, "sha" + id, iso(daysAgo), conclusion, "nightly", "m", "j", 10, 1, "u", iso(0), 1];
    await put(db, "eval_runs", RUN, [run(1, 20, "Agent Eval"), run(10, 3, "AI PC evals"), run(11, 2, "AI PC evals"), run(12, 1, "AI PC evals", "failure")]);
    await put(db, "pc_eval_runs", ["run_id", "bench_version", "tasks_fingerprint", "legs", "verdict", "enforced", "verdict_reasons"], [
      [10, "v1", "fp", 1, null, 0, null],
      [11, "v1", "fp", 1, "FAIL", 1, JSON.stringify([{ code: "STABLE_TASK_FAILED_TWICE", task: "t1" }])],
    ]);
    await put(db, "eval_scenarios", ["run_id", "category", "scenario_id", "status", "kind", "fingerprint"], [
      [1, "rag", "a", "PASS", "scenario", null],
      [10, "files", "t1", "PASS", "pc-evals", "fp"], [10, "files", "t2", "PASS", "pc-evals", "fp"],
      [11, "files", "t1", "FAIL", "pc-evals", "fp"], [11, "files", "t2", "NOT_GRADED", "pc-evals", "fp"],
    ]);
    const ev = await evaluate(env(db));
    expect(ev.errors).toEqual([]);
    const found = keys(ev.findings.filter((f) => f.page === "evals"));
    expect(found).toEqual(expect.arrayContaining([
      "evals.stale:agent=bad",
      "evals.no-results:pcevals=bad",
      "evals.regressions@|m|Strix Halo:pcevals=bad",
      "evals.gate:pcevals=bad",
      "evals.contaminated@|m|Strix Halo:pcevals=warn",
    ]));
    expect(found).not.toContain("evals.stale:pcevals=bad");
    expect(ev.findings.find((f) => f.key === "evals.gate:pcevals")!.detail).toContain("STABLE_TASK_FAILED_TWICE (t1)");
  });

  it("scores every suite's nightly as its card does, and counts runs that lost results anywhere in the window", async () => {
    const db = memoryD1();
    const RUN = ["run_id", "workflow", "event", "ref", "is_tag", "sha", "created_at", "conclusion", "tier", "agent_model", "judge_model", "minutes", "lanes", "html_url", "collected_at", "run_attempt"];
    await put(db, "eval_runs", RUN, [5, 1].map((d, i) => [10 + i, "AI PC evals", "schedule", "main", 0, "s" + i, iso(d), "success", "nightly", "m", "j", 10, 1, "u", iso(0), 1]));
    await put(db, "pc_eval_runs", ["run_id", "bench_version", "tasks_fingerprint", "legs", "enforced"], [[10, "v1", "fp", 1, 0], [11, "v1", "fp", 1, 0]]);
    await put(db, "eval_scenarios", ["run_id", "category", "scenario_id", "status", "kind", "fingerprint"], [
      [10, "files", "t1", "FAIL", "pc-evals", "fp"], [10, "files", "t2", "NOT_GRADED", "pc-evals", "fp"],
      [11, "files", "t1", "FAIL", "pc-evals", "fp"], [11, "files", "t2", "FAIL", "pc-evals", "fp"],
    ]);
    const found = keys((await evaluate(env(db))).findings.filter((f) => f.page === "evals"));
    expect(found).toContain("evals.nightly@|m|Strix Halo:pcevals=bad");
    // The older run's ungraded result still counts: the card's share is over every run shown.
    expect(found).toContain("evals.infra@|m|Strix Halo:pcevals=bad");
  });

  it("judges each harness and model on its own, including one that did not run last", async () => {
    const db = memoryD1();
    const RUN = ["run_id", "workflow", "event", "ref", "is_tag", "sha", "created_at", "conclusion", "tier", "agent_model", "harness", "judge_model", "minutes", "lanes", "html_url", "collected_at", "run_attempt"];
    const run = (id: number, daysAgo: number, harness: string) => [id, "Agent Eval", "schedule", "main", 0, "sha" + id, iso(daysAgo), "success", "full", "m", harness, "j", 10, 1, "u", iso(0), 1];
    await put(db, "eval_runs", RUN, [run(1, 3, "gaiapy"), run(2, 2, "gaiapy"), run(3, 1, "gaiacpp")]);
    await put(db, "eval_scenarios", ["run_id", "category", "scenario_id", "status", "kind"], [
      [1, "rag", "a", "PASS", "scenario"], [1, "rag", "b", "PASS", "scenario"],
      [2, "rag", "a", "FAIL", "scenario"], [2, "rag", "b", "FAIL", "scenario"],
      [3, "rag", "a", "PASS", "scenario"], [3, "rag", "b", "PASS", "scenario"],
    ]);
    const ev = await evaluate(env(db));
    expect(ev.errors).toEqual([]);
    const found = keys(ev.findings.filter((f) => f.page === "evals"));
    // gaiapy's latest run regressed against gaiapy's run before it, though gaiacpp ran after it.
    expect(found).toEqual(expect.arrayContaining(["evals.nightly@gaiapy|m|Strix Halo:agent=bad", "evals.regressions@gaiapy|m|Strix Halo:agent=bad"]));
    // gaiacpp is never compared with gaiapy's failing run.
    expect(found.filter((k) => k.includes("gaiacpp"))).toEqual([]);
    const nightly = ev.findings.find((f) => f.key === "evals.nightly@gaiapy|m|Strix Halo:agent")!;
    expect(nightly.title).toBe("Agent scenarios, gaiapy · m: nightly passed 0.0%");
    expect(nightly.href).toBe("/admin/evals?suite=agent&harness=gaiapy&model=m&run=2#k-e-nightly");
  });

  it("counts a contributor's wait from the same moment the Developers page does", async () => {
    const db = memoryD1();
    const cols = (await db.prepare("SELECT name FROM pragma_table_info('items')").all<{ name: string }>()).results.map((r) => r.name);
    const item = (v: Record<string, unknown>) => cols.map((c) => (c in v ? v[c] : c === "draft" ? 0 : null));
    await put(db, "items", cols, [item({ number: 1, kind: "pr", created_at: iso(15), assoc: "CONTRIBUTOR", author: "outsider", title: "t", state: "open" })]);
    // The issues source last worked 2 days ago and failed last night; the page then falls back to the other sources.
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(2), "issues", 1, "ok"], [iso(0.2), "issues", 0, "boom"], [iso(0.2), "commits", 1, "ok"]]);
    const ev = await evaluate(env(db));
    expect(ev.errors).toEqual([]);
    expect(keys(ev.findings)).toContain("dev.pending=bad");
  });

  it("does not call an uncollected project short of newcomers", async () => {
    const db = memoryD1();
    await put(db, "star_daily", ["day", "n"], [[iso(1).slice(0, 10), 5]]);
    expect(keys((await evaluate(env(db))).findings)).not.toContain("growth.newcomers=bad");
  });

  it("reports a page it could not check instead of calling it clean", async () => {
    const db = memoryD1();
    await db.prepare("DROP TABLE coverage").run();
    const ev = await evaluate(env(db));
    expect(ev.checked).not.toContain("ci");
    expect(ev.errors.join()).toMatch(/^ci: /);
  });
});

describe("reconcile", () => {
  const open = async (db: D1Database) => (await db.prepare("SELECT key, severity, first_seen, last_seen, resolved_at FROM alerts ORDER BY id").all<AlertRow>()).results;

  it("opens an alert once, keeps its start while it holds, and closes it when the rule stops finding it", async () => {
    const db = memoryD1();
    const t0 = NOW.getTime();
    expect((await reconcile(db, everything([finding("ci.flaky", "warn")]), t0)).opened).toHaveLength(1);
    const again = await reconcile(db, everything([finding("ci.flaky", "bad")]), t0 + DAY);
    expect(again.opened).toHaveLength(0);
    expect(again.escalated.map((a) => a.key)).toEqual(["ci.flaky"]);
    expect(await open(db)).toEqual([{ key: "ci.flaky", severity: "bad", first_seen: new Date(t0).toISOString(), last_seen: new Date(t0 + DAY).toISOString(), resolved_at: null }]);
    expect((await reconcile(db, everything([]), t0 + 2 * DAY)).resolved.map((a) => a.key)).toEqual(["ci.flaky"]);
    // The same condition coming back is a new alert, with its own start.
    await reconcile(db, everything([finding("ci.flaky")]), t0 + 3 * DAY);
    expect((await open(db)).map((a) => [a.first_seen, a.resolved_at])).toEqual([
      [new Date(t0).toISOString(), new Date(t0 + 2 * DAY).toISOString()],
      [new Date(t0 + 3 * DAY).toISOString(), null],
    ]);
  });

  it("survives two checks overlapping: the second updates what the first opened", async () => {
    const db = memoryD1();
    const stale = everything([finding("ci.flaky", "warn")]);
    // Both checks read "nothing open" before either writes; replay that by opening the row behind the second one's back.
    const realAll = db.prepare.bind(db);
    let raced = false;
    const racing = { ...db, prepare: (sql: string) => {
      const s = realAll(sql);
      if (!raced && sql.startsWith("SELECT * FROM alerts WHERE resolved_at IS NULL")) {
        return { ...s, all: async () => {
          const before = await s.all();
          raced = true;
          await reconcile(db, stale);
          return before;
        } };
      }
      return s;
    } } as unknown as D1Database;
    await expect(reconcile(racing, everything([finding("ci.flaky", "bad")]))).resolves.toBeDefined();
    expect(raced).toBe(true);
    expect(await open(db)).toEqual([expect.objectContaining({ key: "ci.flaky", severity: "bad", resolved_at: null })]);
  });

  it("drops a mute when its alert resolves, so the same condition coming back is seen", async () => {
    const db = memoryD1();
    await reconcile(db, everything([finding("ci.flaky")]));
    await saveMute(db, "ci.flaky", 7, "a@x", NOW);
    await reconcile(db, everything([]));
    await reconcile(db, everything([finding("ci.flaky")]));
    const p = (await alertsPayload(env(db))) as { open: { mutedUntil: string | null }[] };
    expect(p.open.map((a) => a.mutedUntil)).toEqual([null]);
  });

  it("leaves a page's alerts open when its rules could not run", async () => {
    const db = memoryD1();
    await reconcile(db, everything([finding("ci.flaky"), finding("evals.infra:agent", "warn", "evals")]));
    const r = await reconcile(db, { findings: [], checked: ["evals"], errors: ["ci: boom"] });
    expect(r.resolved.map((a) => a.key)).toEqual(["evals.infra:agent"]);
    expect((await open(db)).filter((a) => !a.resolved_at).map((a) => a.key)).toEqual(["ci.flaky"]);
  });

  it("a rule turned off raises nothing and closes what it had open", async () => {
    const db = memoryD1();
    await reconcile(db, everything([finding("ci.flaky")]));
    await saveRuleOption(db, "ci.flaky", false, true, "a@x");
    const r = await reconcile(db, everything([finding("ci.flaky")]));
    expect(r.resolved.map((a) => a.key)).toEqual(["ci.flaky"]);
    expect(r.opened).toEqual([]);
    await expect(saveRuleOption(db, "ci.made-up", true, true, "a@x")).rejects.toThrow(/Unknown alert rule/);
  });
});

describe("the webhook", () => {
  const hook = { ALERT_WEBHOOK_URL: "https://hooks.example/abc", ALERT_WEBHOOK_FORMAT: "slack", ADMIN_URL: "https://amd-gaia.ai/admin/" };

  it("is off when unset and an error when half set", () => {
    expect(webhookConfig({ DB: memoryD1() })).toBeNull();
    expect(webhookConfig({ DB: memoryD1(), ...hook })).toEqual({ url: "https://hooks.example/abc", format: "slack", adminUrl: "https://amd-gaia.ai/admin" });
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_FORMAT: undefined })).toThrow(/ALERT_WEBHOOK_FORMAT/);
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_FORMAT: "teams" })).toThrow(/slack, discord, json/);
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ADMIN_URL: undefined })).toThrow(/ADMIN_URL/);
    expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_URL: "http://plain.example" })).toThrow(/https/);
  });

  it("shapes the message for each service and keeps Discord under its limit", () => {
    const row = (i: number): AlertRow => ({ ...finding(`ci.workflow-broken:wf${i}`), detail: "x".repeat(300), id: i, first_seen: iso(0), last_seen: iso(0), resolved_at: null, notified_at: null });
    const many = Array.from({ length: 30 }, (_, i) => row(i));
    const d = webhookBody("discord", "https://a/admin", many, []) as { content: string };
    expect(d.content.length).toBeLessThanOrEqual(2000);
    expect(d.content).toMatch(/and \d+ more/);
    expect(d.content).toContain("https://a/admin/alerts");
    expect(webhookBody("slack", "https://a/admin", [row(1)], [])).toHaveProperty("text");
    const j = webhookBody("json", "https://a/admin", [row(1)], []) as { opened: { url: string }[] };
    expect(j.opened[0]!.url).toBe("https://a/admin/ci");
  });

  it("keeps the webhook address out of every error, whether the address is malformed or the send fails", async () => {
    for (const bad of ["https://hooks.example/s3cret path", "https://"]) {
      expect(() => webhookConfig({ DB: memoryD1(), ...hook, ALERT_WEBHOOK_URL: bad })).toThrow(/^ALERT_WEBHOOK_URL must be one valid https:\/\/ address\. Set it again with `wrangler secret put ALERT_WEBHOOK_URL`\.$/);
    }
    const db = memoryD1();
    await reconcile(db, everything([finding("ci.flaky")]));
    const down = async (u: string) => {
      throw new TypeError(`fetch failed: ${u}`);
    };
    const err = await notify(env(db, hook), down).catch((e: Error) => e.message);
    expect(err).toMatch(/could not be reached \(TypeError\)/);
    expect(err).not.toContain("hooks.example");
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(0.01), "stars", 0, "boom"]]);
    await expect(checkAlerts(env(db, hook), down)).rejects.toThrow(/could not be reached/);
    expect(JSON.stringify(await alertsPayload(env(db, hook)))).not.toContain("hooks.example");
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alerts WHERE notified_at IS NOT NULL").first()).toEqual({ n: 0 });
  });

  it("gives up on a webhook that never answers, and sends again at the next check", async () => {
    const db = memoryD1();
    await reconcile(db, everything([finding("ci.flaky")]));
    const limit = vi.spyOn(AbortSignal, "timeout").mockReturnValue(AbortSignal.abort(new DOMException("too slow", "TimeoutError")));
    const silent = (_u: string, init?: RequestInit) =>
      new Promise<Response>((_, reject) => {
        if (init?.signal?.aborted) reject(init.signal.reason);
      });
    await expect(notify(env(db, hook), silent)).rejects.toThrow(/could not be reached \(TimeoutError\)/);
    expect(limit).toHaveBeenCalledWith(15_000);
    limit.mockRestore();
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alerts WHERE notified_at IS NOT NULL").first()).toEqual({ n: 0 });
  });

  it("sends an open alert again when a newer run takes its place, and drops the old run's mute", async () => {
    const db = memoryD1();
    const sent: string[] = [];
    const f = async (_u: string, init?: RequestInit) => {
      sent.push(JSON.parse(String(init!.body)).text);
      return new Response("", { status: 200 });
    };
    const reg = (run: string) => ({ ...finding("evals.regressions@gaiapy|m|Strix Halo:agent", "bad", "evals"), subject: run, detail: `run ${run}` });
    await reconcile(db, everything([reg("41")]));
    expect(await notify(env(db, hook), f)).toBe("sent 1 new and 0 resolved");
    await saveMute(db, "evals.regressions@gaiapy|m|Strix Halo:agent", 7, "a@x", NOW);
    // The same run still regressed: nothing new to say.
    await reconcile(db, everything([reg("41")]));
    expect(await notify(env(db, hook), f)).toBe("nothing to send");
    await reconcile(db, everything([reg("42")]));
    expect(await notify(env(db, hook), f)).toBe("sent 1 new and 0 resolved");
    expect(sent).toHaveLength(2);
    expect((await db.prepare("SELECT subject, detail FROM alerts WHERE resolved_at IS NULL").all()).results).toEqual([{ subject: "42", detail: "run 42" }]);
  });

  it("closes the alerts of a rule turned off without telling the channel they were fixed", async () => {
    const db = memoryD1();
    const f = async () => new Response("", { status: 200 });
    await reconcile(db, everything([finding("ci.flaky")]));
    expect(await notify(env(db, hook), f)).toBe("sent 1 new and 0 resolved");
    await saveRuleOption(db, "ci.flaky", false, true, "a@x");
    await reconcile(db, everything([finding("ci.flaky")]));
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alerts WHERE resolved_at IS NULL").first()).toEqual({ n: 0 });
    expect(await notify(env(db, hook), f)).toBe("nothing to send");
  });

  it("marks a send of more alerts than D1 binds in one statement", async () => {
    const db = memoryD1();
    const widest: number[] = [];
    const real = db.prepare.bind(db);
    const counting = { ...db, batch: db.batch.bind(db), prepare: (sql: string) => {
      const s = real(sql);
      return { ...s, bind: (...v: unknown[]) => {
        widest.push(v.length);
        return s.bind(...v);
      } };
    } } as unknown as D1Database;
    await reconcile(db, everything(Array.from({ length: 150 }, (_, i) => finding(`ci.flaky:${i}`))));
    expect(await notify({ ...env(db, hook), DB: counting }, async () => new Response("", { status: 200 }))).toBe("sent 150 new and 0 resolved");
    expect(Math.max(...widest)).toBeLessThanOrEqual(100);
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alerts WHERE notified_at IS NULL").first()).toEqual({ n: 0 });
  });

  it("sends red alerts once, retries after a failed send, and reports the resolution of what it sent", async () => {
    const db = memoryD1();
    const sent: string[] = [];
    let status = 500;
    const f = async (_u: string, init?: RequestInit) => {
      sent.push(JSON.parse(String(init!.body)).text);
      return new Response("", { status });
    };
    const e = env(db, hook);
    await reconcile(db, everything([finding("ci.flaky"), finding("ci.time", "warn"), finding("ci.tests")]));
    await saveRuleOption(db, "ci.tests", true, false, "a@x");
    await expect(notify(e, f)).rejects.toThrow(/HTTP 500/);
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alerts WHERE notified_at IS NOT NULL").first()).toEqual({ n: 0 });
    status = 200;
    expect(await notify(e, f)).toBe("sent 1 new and 0 resolved");
    // Amber is never sent; neither is a rule with Send off.
    expect(sent[1]).toContain("T ci.flaky");
    expect(sent[1]).not.toMatch(/ci\.time|ci\.tests/);
    expect(await notify(e, f)).toBe("nothing to send");
    await reconcile(db, everything([]));
    // A failed send of a resolution is retried too, then sent once.
    status = 500;
    await expect(notify(e, f)).rejects.toThrow(/HTTP 500/);
    status = 200;
    expect(await notify(e, f)).toBe("sent 0 new and 1 resolved");
    expect(sent.at(-1)).toContain("Resolved: CI: T ci.flaky");
    expect(await notify(e, f)).toBe("nothing to send");
  });

  it("posts JSON a real HTTP receiver accepts, with the default fetch", async () => {
    // No stubbed fetch here: the request goes over a socket, so a wrong method, header or body shows.
    vi.useRealTimers();
    const { createServer } = await import("node:http");
    const got: { method?: string; type?: string; body: string }[] = [];
    const server = createServer((req, res) => {
      let body = "";
      req.on("data", (c) => (body += c));
      req.on("end", () => {
        got.push({ method: req.method, type: req.headers["content-type"], body });
        res.writeHead(204).end();
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    try {
      const port = (server.address() as { port: number }).port;
      const db = memoryD1();
      await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[new Date().toISOString(), "stars", 0, "GitHub answered 403"]]);
      // The real setting must be https; the receiver here is plain HTTP on loopback, reached by rewriting only the scheme and host.
      const viaLoopback = (u: string, init?: RequestInit) => fetch(u.replace("https://hooks.example", `http://127.0.0.1:${port}`), init);
      const out = await checkAlerts(env(db, { ...hook, ALERT_WEBHOOK_FORMAT: "discord" }), viaLoopback);
      expect(out).toMatch(/webhook: sent 1 new and 0 resolved$/);
      expect(got).toHaveLength(1);
      expect(got[0]).toMatchObject({ method: "POST", type: "application/json" });
      const sent = JSON.parse(got[0]!.body) as { content: string };
      expect(Object.keys(sent)).toEqual(["content"]);
      expect(sent.content).toContain("Data source failing: stars");
      expect(sent.content).toContain("https://amd-gaia.ai/admin/alerts");
    } finally {
      await new Promise((r) => server.close(r));
    }
  });

  it("does not send a muted alert until the mute runs out", async () => {
    const db = memoryD1();
    const e = env(db, hook);
    const calls: number[] = [];
    const f = async () => (calls.push(1), new Response(""));
    await reconcile(db, everything([finding("ci.flaky")]));
    await saveMute(db, "ci.flaky", 7, "a@x", NOW);
    expect(await notify(e, f)).toBe("nothing to send");
    expect(await notify(e, f, NOW.getTime() + 8 * DAY)).toBe("sent 1 new and 0 resolved");
    await expect(saveMute(db, "ci.nothing-open", 7, "a@x")).rejects.toThrow(/No open alert/);
    await expect(saveMute(db, "ci.flaky", 400, "a@x")).rejects.toThrow(/0 \(unmute\) to 90/);
  });
});

describe("checkAlerts", () => {
  it("stores what it found, logs the check, and the payload shows it", async () => {
    const db = memoryD1();
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(0), "stars", 0, "boom"]]);
    expect(await checkAlerts(env(db))).toMatch(/^1 red and 0 amber open; 1 opened, 0 resolved; webhook: no webhook set$/);
    const p = (await alertsPayload(env(db))) as { open: { key: string; card: boolean; mutedUntil: string | null }[]; check: { ok: number }; stale: boolean; webhook: { on: boolean }; rules: unknown[] };
    expect(p.open).toEqual([expect.objectContaining({ key: "collect.failed:stars", card: false, mutedUntil: null })]);
    expect(p).toMatchObject({ check: { ok: 1 }, stale: false, webhook: { on: false, error: null } });
    expect(p.rules).toHaveLength(RULES.length);
  });

  it("fails loudly when a page could not be checked or the webhook is half set, after storing the rest", async () => {
    const db = memoryD1();
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(0), "stars", 0, "boom"]]);
    await db.prepare("DROP TABLE coverage").run();
    await expect(checkAlerts(env(db, { ALERT_WEBHOOK_URL: "https://h.example/x" }))).rejects.toThrow(/Could not check: ci: .*webhook: .*ALERT_WEBHOOK_FORMAT/s);
    expect(await db.prepare("SELECT ok FROM alert_checks").first()).toEqual({ ok: 0 });
    expect(await db.prepare("SELECT key FROM alerts").first()).toEqual({ key: "collect.failed:stars" });
    const p = (await alertsPayload(env(db))) as { stale: boolean; check: { ok: number } };
    expect(p.check.ok).toBe(0);
  });

  it("says the list is out of date when the nightly check has stopped", async () => {
    const db = memoryD1();
    expect(((await alertsPayload(env(db))) as { stale: boolean }).stale).toBe(true);
    await db.prepare("INSERT INTO alert_checks (finished_at, ok, detail) VALUES (?, 1, 'ok')").bind(iso(2)).run();
    expect(((await alertsPayload(env(db))) as { stale: boolean }).stale).toBe(true);
  });
});

describe("alert endpoints", () => {
  const SITE = "https://amd-gaia.ai";
  const wenv = (db: D1Database) => ({ DB: db, GITHUB_REPO: "amd/gaia", NPM_PACKAGE: "x", PYPI_PACKAGE: "y", ACCESS_TEAM_DOMAIN: "t", ACCESS_AUD: "a", MAINTAINER_LOGINS: "alice" });
  const get = (db: D1Database, path: string) => worker.fetch(new Request(`${SITE}/admin${path}`), wenv(db));
  const post = (db: D1Database, path: string, body: unknown, headers: Record<string, string> = {}) =>
    worker.fetch(new Request(`${SITE}/admin${path}`, { method: "POST", headers: { "content-type": "application/json", "x-admin-action": "alerts", origin: SITE, ...headers }, body: JSON.stringify(body) }), wenv(db));

  beforeEach(() => {
    auth.who = "maintainer@amd.com";
  });

  it("serves the list and the page", async () => {
    const db = memoryD1();
    const list = await get(db, "/api/alerts");
    expect(list.status).toBe(200);
    expect(await list.json()).toMatchObject({ open: [], stale: true });
    const page = await get(db, "/alerts");
    expect(page.status).toBe(200);
    expect(await page.text()).toContain("What is watched");
  });

  it("checks on demand, then saves a rule option and a mute for a signed-in person", async () => {
    const db = memoryD1();
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(0), "stars", 0, "boom"]]);
    const checked = await post(db, "/api/alerts/check", {});
    expect(checked.status).toBe(200);
    expect(await checked.text()).toMatch(/^1 red/);
    expect((await post(db, "/api/alerts/mute", { key: "collect.failed:stars", days: 7 })).status).toBe(200);
    expect((await post(db, "/api/alerts/rule", { rule: "ci.flaky", enabled: false, notify: true })).status).toBe(200);
    const p = (await (await get(db, "/api/alerts")).json()) as { open: { mutedUntil: string | null }[]; rules: { id: string; enabled: boolean }[] };
    expect(p.open[0]!.mutedUntil).toBe(new Date(NOW.getTime() + 7 * DAY).toISOString());
    expect(p.rules.find((r) => r.id === "ci.flaky")!.enabled).toBe(false);
    expect(await db.prepare("SELECT updated_by FROM alert_rules").first()).toEqual({ updated_by: "maintainer@amd.com" });
  });

  it("refuses a change from another site, without the action header, from a service token, or malformed", async () => {
    const db = memoryD1();
    const body = { rule: "ci.flaky", enabled: false, notify: true };
    expect((await post(db, "/api/alerts/rule", body, { origin: "https://evil.example" })).status).toBe(403);
    expect((await post(db, "/api/alerts/rule", body, { "x-admin-action": "" })).status).toBe(403);
    expect((await post(db, "/api/alerts/rule", { rule: "ci.flaky", enabled: "no" })).status).toBe(400);
    expect((await post(db, "/api/alerts/rule", { rule: "nope", enabled: true, notify: true })).status).toBe(400);
    expect((await post(db, "/api/alerts/mute", { key: "ci.flaky", days: 7 })).status).toBe(400);
    auth.who = "service-token-id";
    expect((await post(db, "/api/alerts/rule", body)).status).toBe(403);
    expect(await db.prepare("SELECT COUNT(*) AS n FROM alert_rules").first()).toEqual({ n: 0 });
  });
});
