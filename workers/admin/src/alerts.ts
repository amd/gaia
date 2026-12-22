// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Alerts: one list of what needs attention across every page.
 *
 * After each collection the rules below are checked against the same payloads
 * the pages read (through `handleApi`), over a fixed window, with the same
 * cut-offs (`TH`, `TARGETS`). What a rule finds is kept in `alerts`: a row
 * opens when a condition first holds, is updated while it holds, and is closed
 * by the first check that no longer finds it. Red alerts can also be sent to a
 * chat webhook.
 *
 * A rule that cannot be checked is an error, never "nothing found": its open
 * alerts stay open and the failure is recorded in `alert_checks`.
 */

import { RUNNING } from "./collectlog";
import { handleApi } from "./api";
import { INFRA } from "./evalstats";
import { TARGETS } from "./growthpage";
import { coreTeam, formatPeople } from "./settings";
import { TH, level, worst, type Level, type Rule } from "./thresholds";

export type AlertPage = "data" | "users" | "growth" | "developers" | "ci" | "evals";
export type Severity = "bad" | "warn";

export interface Finding {
  rule: string;
  /** The rule plus what it is about; one open alert per key. */
  key: string;
  page: AlertPage;
  severity: Severity;
  title: string;
  detail: string;
  href: string;
  /** The run an alert describes; when a newer one takes its place, the alert is sent again. */
  subject?: string;
}

export interface RuleDef {
  id: string;
  page: AlertPage;
  title: string;
  /** What it watches and when it fires, for the options table. */
  what: string;
  /** True when a headline card on the page shows the same number, so the page need not repeat the alert. */
  card?: boolean;
}

/** Days the rules look back, unless a rule says otherwise. */
export const ALERT_WINDOW_DAYS = 30;
/** A check older than this means the nightly job has stopped. */
export const STALE_HOURS = 36;

export const RULES: RuleDef[] = [
  { id: "collect.failed", page: "data", title: "A data source is failing", what: "A source's last collection failed, so its charts show old data. Red." },
  { id: "collect.stale", page: "data", title: "Collection has stopped", what: `A source has not been collected successfully for ${STALE_HOURS} hours, or nothing has been tried in that time. Red.` },
  { id: "collect.behind", page: "data", title: "Evals still catching up", what: "More eval runs are waiting than one collection reads. Amber." },
  { id: "users.release-age", page: "users", title: "No recent release", what: "Days since the last final release. Amber after 35, red after 60.", card: true },
  { id: "users.rc-per-release", page: "users", title: "Many release candidates per release", what: "Release candidates per final release over 90 days. Amber above 3, red above 6." },
  { id: "users.package-downloads", page: "users", title: "Package downloads falling", what: "PyPI plus npm over 30 days against the 30 before. Amber when down more than 10%, red more than 30%.", card: true },
  { id: "users.unclassified", page: "users", title: "Release files not recognised", what: "The newest final release has downloads of files the classifier does not know. Amber." },
  { id: "growth.stars", page: "growth", title: "Star growth below target", what: "Monthly star growth against the Growth page's target.", card: true },
  { id: "growth.forks", page: "growth", title: "Fork growth below target", what: "Monthly fork growth against the Growth page's target.", card: true },
  { id: "growth.active", page: "growth", title: "Fewer active contributors", what: "Active contributors over 30 days against the 30 before.", card: true },
  { id: "growth.newcomers", page: "growth", title: "Few newcomers", what: "First-time contributors a month against the target.", card: true },
  { id: "growth.downloads", page: "growth", title: "Downloads falling", what: "PyPI and installer downloads over 30 days against the 30 before.", card: true },
  { id: "growth.retention", page: "growth", title: "Newcomers not returning", what: "Share of newcomers who open another PR within 90 days.", card: true },
  { id: "growth.external", page: "growth", title: "Few outside pull requests", what: "Share of merged PRs from outside the core team.", card: true },
  { id: "growth.bus-factor", page: "growth", title: "Low bus factor", what: "People who made half the commits.", card: true },
  { id: "growth.response", page: "growth", title: "Slow first response", what: "Share of outside issues and PRs the core team answered within 2 days.", card: true },
  { id: "growth.concentration", page: "growth", title: "Outside work from very few people", what: "Share of merged outside PRs from the top two people.", card: true },
  { id: "dev.merged", page: "developers", title: "Pull requests not keeping up", what: "PRs merged against opened, and the merge pace against the 30 days before.", card: true },
  { id: "dev.issues-closed", page: "developers", title: "Issues closing slower than they open", what: "Issues closed against opened. Amber below 90%, red below 70%.", card: true },
  { id: "dev.backlog", page: "developers", title: "Issue backlog growing", what: "Open issues against 30 days ago. Amber when up, red when up more than 10%.", card: true },
  { id: "dev.stale-prs", page: "developers", title: "Old open pull requests", what: "Share of open PRs older than 14 days. Amber above 10%, red above 25%.", card: true },
  { id: "dev.commit-authors", page: "developers", title: "Fewer commit authors", what: "Commit authors against the 30 days before. Amber below 75%, red below 50%.", card: true },
  { id: "dev.time-to-merge", page: "developers", title: "Slow to merge", what: "Median and 90th-percentile time to merge, by LinearB's bands.", card: true },
  { id: "dev.time-to-close", page: "developers", title: "Slow to close issues", what: "Median and 90th-percentile time to close an issue.", card: true },
  { id: "dev.pending", page: "developers", title: "Outside contributors left waiting", what: "Share of outside people with an open PR who have waited more than 14 days.", card: true },
  { id: "ci.pass-rate", page: "ci", title: "Main is failing often", what: "Pass rate of push and nightly runs on main. Amber below 90%, red below 80%.", card: true },
  { id: "ci.workflows-below", page: "ci", title: "Workflows below 90%", what: "Workflows on main passing less than 90% of the time. Amber for any, red for more than 3.", card: true },
  { id: "ci.workflow-broken", page: "ci", title: "A workflow keeps failing on main", what: "A workflow whose last 3 push or nightly runs on main all failed. Red." },
  { id: "ci.flaky", page: "ci", title: "Flaky commits", what: "Share of commits where a workflow failed and then passed. Amber above 2%, red above 5%.", card: true },
  { id: "ci.tests", page: "ci", title: "Unit tests failing or shrinking", what: "Red when tests fail on main; amber when the count went down over 30 days.", card: true },
  { id: "ci.time", page: "ci", title: "CI time growing", what: "CI time against the 30 days before. Amber when up more than 10%, red more than 30%.", card: true },
  { id: "ci.coverage", page: "ci", title: "Coverage below its floor", what: "An area's latest line coverage is more than 0.1 point under the baseline CI holds it to. Red." },
  { id: "evals.stale", page: "evals", title: "No recent eval result", what: "Days since a suite last produced a result: scenarios and SWE-bench amber after 8, red after 15; AI PC evals amber after 2, red after 4." },
  { id: "evals.no-results", page: "evals", title: "An eval run measured nothing", what: "A nightly or release eval in the last 7 days finished without a single result. Red." },
  { id: "evals.skipped", page: "evals", title: "Evals skipped several times running", what: "The last 3 nightly or release runs of a suite were all skipped. Amber." },
  { id: "evals.nightly", page: "evals", title: "Nightly eval below target", what: "Pass rate of a suite's latest scheduled run in the last 7 days (backlog runs left out), per harness and model. Amber below 80%, red below 60%.", card: true },
  { id: "evals.release", page: "evals", title: "Release eval below target", what: "Pass rate of a suite's latest eval on a release tag, per harness and model. Amber below 80%, red below 60%.", card: true },
  { id: "evals.regressions", page: "evals", title: "Eval regressions", what: "Scenarios or tasks that passed in the previous run of the same harness and model and failed or timed out in its latest. Amber for any, red for 5 or more or 10% of the run." },
  { id: "evals.infra", page: "evals", title: "Eval runs losing results to infrastructure", what: "Share of runs with infrastructure errors, per harness and model. Amber for any, red above 20%.", card: true },
  { id: "evals.gate", page: "evals", title: "Release gate would block", what: "The latest AI PC evals verdict is FAIL. Red when the gate is enforced, amber while it only reports." },
  { id: "evals.contaminated", page: "evals", title: "Eval results thrown out", what: "The latest AI PC evals run has contaminated results (red) or results nobody graded (amber)." },
  { id: "evals.benchmark-changed", page: "evals", title: "The benchmark's tasks changed", what: "The latest AI PC evals run used different tasks than the one before, so the two are not comparable. Amber, for one run." },
];

const RULE_IDS = new Set(RULES.map((r) => r.id));
const GROUPS: AlertPage[] = ["data", "users", "growth", "developers", "ci", "evals"];

export interface AlertEnv {
  DB: D1Database;
  MAINTAINER_LOGINS?: string;
  /** Where red alerts are sent; unset means the dashboard only. */
  ALERT_WEBHOOK_URL?: string;
  /** slack | discord | json. Required with ALERT_WEBHOOK_URL. */
  ALERT_WEBHOOK_FORMAT?: string;
  /** The dashboard's public address, for the link in a webhook message. Required with ALERT_WEBHOOK_URL. */
  ADMIN_URL?: string;
}

// The payloads are the pages' own JSON; they are read loosely here, as the pages read them.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type J = any;

const DAY = 86_400_000;
const pct = (x: number, d = 0) => `${(x * 100).toFixed(d)}%`;
const signed = (x: number) => `${x >= 0 ? "+" : ""}${Math.round(x * 100)}%`;
const days = (d: number) => (d < 1 ? `${Math.max(1, Math.round(d * 24))} hours` : `${d.toFixed(d < 10 ? 1 : 0)} days`);
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const clip = (s: string, n = 300) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);
const W = `the last ${ALERT_WINDOW_DAYS} days`;

/** A finding when a scored number is amber or red; nothing when it is green or has no value. */
function scored(rule: string, page: AlertPage, lv: Level, title: string, detail: string, href: string, key = rule, subject?: string): Finding[] {
  return lv === "bad" || lv === "warn" ? [{ rule, key, page, severity: lv, title, detail, href, ...(subject ? { subject } : {}) }] : [];
}
const grow = (t: { good: number; warn: number }, higher = true): Rule => ({ good: t.good, warn: t.warn, higher });

async function page(db: D1Database, path: string, query = ""): Promise<J> {
  const res = await handleApi(db, path, new URL(`http://admin.internal/admin${path}?range=${ALERT_WINDOW_DAYS}${query ? `&${query}` : ""}`));
  const body = (await res.json()) as J;
  if (!res.ok) throw new Error(`${path} answered HTTP ${res.status}: ${body?.error ?? "no reason given"}`);
  return body;
}

interface LogRow {
  finished_at: string;
  source: string;
  ok: number;
  detail: string;
}

async function latestLog(db: D1Database): Promise<{ last: Map<string, LogRow>; lastOk: Map<string, string> }> {
  const rows = (
    await db
      .prepare(`SELECT finished_at, source, ok, detail FROM collect_log WHERE id IN (SELECT MAX(id) FROM collect_log WHERE NOT ${RUNNING} GROUP BY source)`)
      .all<LogRow>()
  ).results;
  const oks = (await db.prepare("SELECT source, MAX(finished_at) AS at FROM collect_log WHERE ok = 1 GROUP BY source").all<{ source: string; at: string }>()).results;
  return { last: new Map(rows.map((r) => [r.source, r])), lastOk: new Map(oks.map((r) => [r.source, r.at])) };
}

async function dataRules(db: D1Database, now: number): Promise<Finding[]> {
  const { last, lastOk } = await latestLog(db);
  const out: Finding[] = [];
  const href = "/admin/alerts#sources";
  for (const [source, row] of last) {
    // The alert check logs itself as a source; its failure is reported by the check, not as an alert about itself.
    if (source === "alerts") continue;
    if (!row.ok) {
      out.push({ rule: "collect.failed", key: `collect.failed:${source}`, page: "data", severity: "bad", title: `Data source failing: ${source}`, detail: clip(row.detail), href });
    } else if (source === "evals" && /left for the next collection/.test(row.detail)) {
      out.push({ rule: "collect.behind", key: "collect.behind", page: "data", severity: "warn", title: "Evals still catching up", detail: clip(row.detail), href });
    }
  }
  const old = (at: string) => now - Date.parse(at) > STALE_HOURS * 3_600_000;
  const sources = [...last.keys()].filter((s) => s !== "alerts");
  // A source that has never succeeded has no "last success"; its last attempt is what dates it.
  const stale = sources.filter((s) => old(lastOk.get(s) ?? last.get(s)!.finished_at)).sort();
  if (stale.length) {
    const never = stale.filter((s) => !lastOk.has(s));
    const oldest = stale.map((s) => lastOk.get(s)).filter((x): x is string => !!x).sort()[0];
    // Nothing has even been tried lately: the nightly job itself is not running.
    const stopped = sources.every((s) => old(last.get(s)!.finished_at));
    out.push({
      rule: "collect.stale",
      key: "collect.stale",
      page: "data",
      severity: "bad",
      title: stopped ? "Collection has stopped" : `Not collected recently: ${stale.join(", ")}`,
      detail:
        (oldest ? `No successful collection of ${stale.filter((s) => lastOk.has(s)).join(", ")} since ${oldest.slice(0, 16).replace("T", " ")} UTC. ` : "") +
        (never.length ? `Never collected successfully: ${never.join(", ")}. ` : "") +
        (stopped ? "Nothing has been tried since then: check the Worker's nightly trigger." : "Check the source's error and the Worker's GITHUB_TOKEN."),
      href,
    });
  }
  return out;
}

async function usersRules(db: D1Database, now: number): Promise<Finding[]> {
  const out: Finding[] = [];
  const d = await page(db, "/api/downloads");
  if (!d.empty) {
    const main = (d.releases as J[]).filter((r) => r.main);
    const finals = main.filter((r) => !r.rc);
    const last = finals.at(-1);
    if (last) {
      const age = (now - Date.parse(last.publishedAt)) / DAY;
      out.push(...scored("users.release-age", "users", level(age, TH.releaseAgeDays), `${Math.round(age)} days since the last release`, `${last.tag} shipped ${last.publishedAt.slice(0, 10)}. A monthly cadence is the target.`, "/admin#k-latest"));
      const unknown = (last.byOs?.Unclassified ?? 0) + 0;
      if (unknown > 0) {
        out.push({ rule: "users.unclassified", key: "users.unclassified", page: "users", severity: "warn", title: `Release files not recognised in ${last.tag}`, detail: `${unknown} downloads of files the classifier does not know, so they are missing from the OS and product splits. Add a rule in src/classify.ts.`, href: "/admin?mode=os" });
      }
    }
    const since = now - 90 * DAY;
    const recent = main.filter((r) => Date.parse(r.publishedAt) >= since);
    const base = (tag: string) => tag.replace(/-rc\.?\d+$/i, "");
    const shippedTags = recent.filter((r) => !r.rc).map((r) => r.tag as string);
    const rcs = recent.filter((r) => r.rc);
    const withRc = shippedTags.filter((t) => rcs.some((r) => base(r.tag) === t));
    if (withRc.length) {
      const per = rcs.filter((r) => withRc.includes(base(r.tag))).length / withRc.length;
      out.push(...scored("users.rc-per-release", "users", level(per, TH.rcPerRelease), `${Math.round(per * 10) / 10} release candidates per release`, `Across the ${plural(withRc.length, "release")} of the last 90 days that used them. Many candidates means stabilising late.`, "/admin?range=90#k-rels"));
    }
  }
  const t = await page(db, "/api/traction");
  const pk = (t.packages as { day: string; pypi: number | null; npm: number | null }[]) ?? [];
  const pyDays = pk.filter((r) => r.pypi != null).map((r) => r.day);
  if (pyDays.length) {
    const lastDay = pyDays.at(-1)!;
    const shift = (day: string, n: number) => new Date(Date.parse(`${day}T00:00:00Z`) + n * DAY).toISOString().slice(0, 10);
    const sum = (from: string, to: string) => pk.reduce((s, r) => (r.day >= from && r.day <= to ? s + (r.pypi ?? 0) + (r.npm ?? 0) : s), 0);
    const from = shift(lastDay, -(ALERT_WINDOW_DAYS - 1));
    // Only when PyPI's history covers the whole earlier window; half a window would read as growth.
    if (pyDays[0]! <= shift(from, -ALERT_WINDOW_DAYS)) {
      const cur = sum(from, lastDay);
      const prev = sum(shift(from, -ALERT_WINDOW_DAYS), shift(from, -1));
      if (prev > 0) {
        out.push(...scored("users.package-downloads", "users", level(cur / prev, TH.packageTrend), `Package downloads ${signed(cur / prev - 1)}`, `${cur.toLocaleString("en-US")} PyPI and npm downloads in the 30 days to ${lastDay}, against ${prev.toLocaleString("en-US")} in the 30 before.`, "/admin#k-pkg"));
      }
    }
  }
  return out;
}

async function growthRules(db: D1Database, core: string): Promise<Finding[]> {
  const g = await page(db, "/api/growth", `core=${encodeURIComponent(core)}`);
  const c = g.current;
  const p = g.previous;
  const out: Finding[] = [];
  const href = (k: string) => `/admin/growth#k-${k}`;
  const add = (rule: string, lv: Level, title: string, detail: string, k: string, key = rule) => out.push(...scored(rule, "growth", lv, title, detail, href(k), key));
  if (c.starRate30 != null) add("growth.stars", level(c.starRate30, grow(TARGETS.starRate)), `Star growth ${pct(c.starRate30, 1)} a month`, `+${c.stars} stars in ${W}; the target is ${pct(TARGETS.starRate.good, 1)} a month.`, "g-stars");
  if (c.forkRate30 != null) add("growth.forks", level(c.forkRate30, grow(TARGETS.forkRate)), `Fork growth ${pct(c.forkRate30, 1)} a month`, `+${c.forks} forks in ${W}; the target is ${pct(TARGETS.forkRate.good, 1)} a month.`, "g-forks");
  if (p?.active) {
    const ac = c.active / p.active - 1;
    add("growth.active", level(ac, { good: TARGETS.activeRatio.good - 1, warn: TARGETS.activeRatio.warn - 1 }), `Active contributors ${signed(ac)}`, `${c.active} active in ${W}, ${p.active} in the 30 before.`, "g-active");
  }
  const n30 = (c.newContributors * 30) / g.days;
  if (g.hasItems) add("growth.newcomers", level(n30, grow(TARGETS.newPer30)), `${Math.round(n30)} newcomers a month`, `${c.newContributors} first-time contributors in ${W}; the target is ${TARGETS.newPer30.good} a month.`, "g-new");
  for (const [k, label, card] of [["pypi", "PyPI downloads", "g-pypi"], ["installs", "Installer downloads", "g-inst"]] as const) {
    const w = g.downloads?.[k];
    if (w?.growth != null) add("growth.downloads", level(w.growth, grow(TARGETS.downloads)), `${label} ${signed(w.growth)}`, `${w.total.toLocaleString("en-US")} against ${w.previous.toLocaleString("en-US")} in the window before, to ${w.through}.`, card, `growth.downloads:${k}`);
  }
  const nc = g.newcomers;
  if (nc?.rate != null) add("growth.retention", level(nc.rate, grow(TARGETS.retention)), `${pct(nc.rate)} of newcomers came back`, `${nc.returned} of ${nc.cohort} newcomers from 3 to 6 months ago opened another PR within 90 days; the target is ${pct(TARGETS.retention.good)}.`, "g-ret");
  if (c.externalShare != null) add("growth.external", level(c.externalShare, grow(TARGETS.external)), `${pct(c.externalShare)} of merged PRs came from outside`, `Of ${c.prsMerged} PRs merged in ${W}; the target is ${pct(TARGETS.external.good)}.`, "g-ext");
  if (c.busFactor != null) add("growth.bus-factor", level(c.busFactor, grow(TARGETS.busFactor)), `Bus factor ${c.busFactor}`, `${plural(c.busFactor, "person made", "people made")} half the commits in ${W}; the target is ${TARGETS.busFactor.good} or more.`, "g-bus");
  for (const [k, noun, card] of [["issue", "issues", "g-resp-i"], ["pr", "pull requests", "g-resp-p"]] as const) {
    const s = g.responses?.current?.[k];
    if (s?.opened && s.within2d != null) add("growth.response", level(s.within2d, grow(TARGETS.answered2d)), `${pct(s.within2d)} of outside ${noun} answered within 2 days`, `${s.waiting} unanswered of ${s.opened} opened in ${W}; the target is ${pct(TARGETS.answered2d.good)}.`, card, `growth.response:${k}`);
  }
  const cc = g.concentration;
  if (cc?.topTwoShare != null) add("growth.concentration", level(cc.topTwoShare, grow(TARGETS.concentration, false)), `${pct(cc.topTwoShare)} of outside PRs came from 2 people`, `Of ${cc.merged} merged outside PRs in ${W}.`, "g-conc");
  return out;
}

async function developerRules(db: D1Database, core: string, asOf: number): Promise<Finding[]> {
  const m = await page(db, "/api/momentum", `core=${encodeURIComponent(core)}&bots=1&exclude=`);
  const s = m.summary;
  const p = m.previous;
  const out: Finding[] = [];
  const add = (rule: string, lv: Level, title: string, detail: string, k: string) => out.push(...scored(rule, "developers", lv, title, detail, `/admin/developers#k-${k}`));
  const mr = s.prsOpened ? s.prsMerged / s.prsOpened : null;
  const mp = p && p.prsMerged >= 20 ? s.prsMerged / p.prsMerged - 1 : null;
  const lr = level(mr, TH.mergedVsOpened);
  const lp = level(mp, TH.mergePace);
  add("dev.merged", worst(lr, lp), lp === worst(lr, lp) && mp != null && lp !== lr ? `PR merge pace ${signed(mp)}` : `${mr == null ? "—" : pct(mr)} as many PRs merged as opened`, `${s.prsMerged} merged and ${s.prsOpened} opened in ${W}${p ? `; ${p.prsMerged} merged in the 30 before` : ""}.`, "k-merged");
  const cr = s.issuesOpened ? s.issuesClosed / s.issuesOpened : null;
  add("dev.issues-closed", level(cr, TH.issuesClosedVsOpened), `${cr == null ? "—" : pct(cr)} as many issues closed as opened`, `${s.issuesClosed} closed and ${s.issuesOpened} opened in ${W}.`, "k-closed");
  const start = p ? p.openIssues : null;
  const gr = start ? (s.openIssues - start) / start : null;
  if (gr != null) add("dev.backlog", level(Math.abs(gr) < 0.01 ? 0 : gr, TH.backlogGrowth), `Issue backlog ${signed(gr)}`, `${s.openIssues} open issues, ${start} at the start of ${W}.`, "k-open");
  const stale = s.openPrs ? s.staleOpenPrs / s.openPrs : null;
  add("dev.stale-prs", level(stale, TH.stalePrShare), `${stale == null ? "—" : pct(stale)} of open PRs are older than 14 days`, `${s.staleOpenPrs} of ${s.openPrs} open pull requests.`, "k-prs");
  const ac = p?.contributors ? s.contributors / p.contributors : null;
  add("dev.commit-authors", level(ac, TH.commitAuthors), `${s.contributors} commit authors, down from ${p?.contributors}`, `People who committed to the default branch in ${W}, against the 30 before.`, "k-commits");
  add("dev.time-to-merge", worst(level(s.medianDaysToMerge, TH.mergeMedianDays), level(s.p90DaysToMerge, TH.mergeP90Days)), `PRs take a median ${s.medianDaysToMerge == null ? "—" : days(s.medianDaysToMerge)} to merge`, `90th percentile ${s.p90DaysToMerge == null ? "—" : days(s.p90DaysToMerge)}, over ${s.prsMerged} PRs merged in ${W}.`, "k-ttm");
  let ttc = worst(level(s.medianDaysToClose, TH.closeMedianDays), level(s.p90DaysToClose, TH.closeP90Days));
  // Closing a batch of old issues raises the time to close while the backlog shrinks: never red then.
  if (ttc === "bad" && cr != null && cr >= 1 && gr != null && gr < 0) ttc = "warn";
  add("dev.time-to-close", ttc, `Issues take a median ${s.medianDaysToClose == null ? "—" : days(s.medianDaysToClose)} to close`, `90th percentile ${s.p90DaysToClose == null ? "—" : days(s.p90DaysToClose)}, over ${s.issuesClosed} issues closed in ${W}.`, "k-ttc");
  const people = ((m.pending?.people ?? []) as J[]).filter((r) => !r.core && r.openPrs);
  if (people.length) {
    const old = people.filter((r) => r.oldestPr && (asOf - Date.parse(r.oldestPr)) / DAY > 14).length;
    add("dev.pending", level(old / people.length, TH.pendingWaitShare), `${old} outside contributors have waited over 14 days`, `Of ${plural(people.length, "person", "people")} outside the core team with a pull request open.`, "k-pending");
  }
  return out;
}

async function ciRules(db: D1Database, now: number): Promise<Finding[]> {
  const out: Finding[] = [];
  const add = (rule: string, lv: Level, title: string, detail: string, anchor: string, key = rule) => out.push(...scored(rule, "ci", lv, title, detail, `/admin/ci#${anchor}`, key));
  const ci = await page(db, "/api/ci");
  const wf = (ci.main?.workflows ?? []) as J[];
  if (ci.coverage?.first) {
    const ok = wf.reduce((n, x) => n + x.passed, 0);
    const tot = wf.reduce((n, x) => n + x.passed + x.failed, 0);
    if (tot) add("ci.pass-rate", level(ok / tot, TH.passRate), `Pass rate on main is ${pct(ok / tot, 1)}`, `${ok} of ${tot} push and nightly runs passed in ${W}.`, "k-k-pass");
    const below = wf.filter((x) => x.passRate != null && x.passed + x.failed >= 5 && x.passRate < 0.9).sort((a, b) => a.passRate - b.passRate);
    add("ci.workflows-below", level(below.length, TH.workflowsBelow), `${plural(below.length, "workflow")} below 90% on main`, clip(below.map((x) => `${x.workflow} ${pct(x.passRate)}`).join(", ")), "k-k-below");
    if (ci.main.commits) add("ci.flaky", level(ci.main.flakyCommits / ci.main.commits, TH.flakyShare), `${pct(ci.main.flakyCommits / ci.main.commits, 1)} of commits were flaky`, `${ci.main.flakyCommits} of ${ci.main.commits} commits had a workflow fail and then pass in ${W}.`, "k-k-flaky");
  }
  // A workflow whose latest decided runs on main all failed is broken now, whatever its 30-day rate.
  const recent = (
    await db
      .prepare(
        `SELECT workflow, conclusion, created_at FROM workflow_runs
         WHERE branch = 'main' AND event IN ('push', 'schedule') AND conclusion IN ('success', 'failure') AND created_at >= ?
         ORDER BY created_at DESC`,
      )
      .bind(new Date(now - 14 * DAY).toISOString())
      .all<{ workflow: string; conclusion: string; created_at: string }>()
  ).results;
  const byWf = new Map<string, { conclusion: string; created_at: string }[]>();
  for (const r of recent) (byWf.get(r.workflow) ?? byWf.set(r.workflow, []).get(r.workflow)!).push(r);
  for (const [name, runs] of byWf) {
    const streak = runs.findIndex((r) => r.conclusion !== "failure");
    const failing = streak < 0 ? runs.length : streak;
    if (failing >= 3) {
      out.push({ rule: "ci.workflow-broken", key: `ci.workflow-broken:${name}`, page: "ci", severity: "bad", title: `${name} has failed its last ${failing} runs on main`, detail: `Failing since ${runs[failing - 1]!.created_at.slice(0, 16).replace("T", " ")} UTC (push and nightly runs).`, href: `/admin/ci?wf=${encodeURIComponent(name)}#outcomes` });
    }
  }
  const tests = ((await page(db, "/api/tests")).rows ?? []) as J[];
  if (tests.length) {
    const first = tests[0];
    const last = tests.at(-1);
    const failing = last.failed + last.errors;
    add("ci.tests", failing > 0 ? "bad" : last.total < first.total ? "warn" : "good", failing > 0 ? `${plural(failing, "unit test")} failing on main` : `Unit-test count fell by ${first.total - last.total}`, failing > 0 ? `In the main-branch Unit Tests run of ${last.day}.` : `${last.total} tests on ${last.day}, ${first.total} on ${first.day}.`, "k-k-tests");
  }
  const ct = await page(db, "/api/ci-time");
  if (ct.previous) {
    const cur = (ct.current as J[]).reduce((n, r) => n + r.seconds, 0);
    const prev = (ct.previous as J[]).reduce((n, r) => n + r.seconds, 0);
    if (prev) add("ci.time", level((cur - prev) / prev, TH.ciTimeGrowth), `CI time ${signed((cur - prev) / prev)}`, `${Math.round(cur / 3600)} hours in ${W}, ${Math.round(prev / 3600)} in the 30 before.`, "k-k-time");
  }
  const cov = await page(db, "/api/coverage");
  const floor = new Map((cov.baseline as J[]).map((b) => [`${b.lang}/${b.area}`, b.percent as number]));
  const under = new Map<string, string[]>();
  for (const r of cov.latest as J[]) {
    const f = floor.get(`${r.lang}/${r.area}`);
    const now = (r.covered / r.lines) * 100;
    if (f != null && now < f - 0.1) (under.get(r.lang) ?? under.set(r.lang, []).get(r.lang)!).push(`${r.area} ${now.toFixed(1)}% (floor ${f.toFixed(1)}%)`);
  }
  for (const [lang, areas] of under) {
    out.push({ rule: "ci.coverage", key: `ci.coverage:${lang}`, page: "ci", severity: "bad", title: `${plural(areas.length, "area")} of ${lang} coverage below the floor`, detail: clip(areas.join(", ")), href: `/admin/ci?cl=${encodeURIComponent(lang)}#cov-table` });
  }
  return out;
}

const SUITES = [
  ["agent", "Agent scenarios", "scenarios"],
  ["swebench", "SWE-bench", "tasks"],
  ["pcevals", "AI PC evals", "tasks"],
] as const;

async function evalRules(db: D1Database, now: number): Promise<Finding[]> {
  const out: Finding[] = [];
  for (const [suite, name, unit] of SUITES) {
    const e = await page(db, "/api/evals", `suite=${suite}&trig=main&latest=configs`);
    const link = (extra = "") => `/admin/evals?suite=${suite}${extra}`;
    const key = (rule: string) => `${rule}:${suite}`;
    const add = (rule: string, lv: Level, title: string, detail: string, href: string) => out.push(...scored(rule, "evals", lv, title, detail, href, key(rule)));
    if (e.lastMeasuredAt) {
      const age = (now - Date.parse(e.lastMeasuredAt)) / DAY;
      add("evals.stale", level(age, TH.evalAgeDays[suite]), `${name}: no result for ${Math.floor(age)} days`, `The last nightly or release run that measured anything was ${e.lastMeasuredAt.slice(0, 10)}.`, link("#health"));
    }
    const health = (e.health ?? []) as J[];
    const week = health.filter((h) => now - Date.parse(h.created_at) <= 7 * DAY);
    const empty = week.filter((h) => h.state === "no-results");
    if (empty.length) {
      const last = empty.at(-1);
      out.push({ rule: "evals.no-results", key: key("evals.no-results"), page: "evals", severity: "bad", title: `${name}: ${plural(empty.length, "run")} measured nothing`, detail: `The latest was ${last.kind.toLowerCase()} ${last.ref ?? last.sha.slice(0, 7)} on ${last.created_at.slice(0, 10)}, which finished (${last.conclusion ?? "no conclusion"}) without a single result.`, href: link("#health") });
    }
    const tail = health.slice(-3);
    if (tail.length === 3 && tail.every((h) => h.state === "skipped")) {
      const why = [...new Set(tail.map((h) => h.reason).filter(Boolean))].join(", ");
      out.push({ rule: "evals.skipped", key: key("evals.skipped"), page: "evals", severity: "warn", title: `${name}: the last 3 runs were skipped`, detail: why ? `Reasons given: ${why}.` : "The workflow gave no reason.", href: link("#health") });
    }
    const runs = (e.runs ?? []) as J[];
    // Runs of different harnesses, models or machines measure different agents, so each is judged on its own.
    const configs = new Map<string, J[]>();
    for (const r of runs) {
      const cfg = `${r.harness ?? ""}|${r.agent_model ?? ""}|${r.hardware ?? ""}`;
      configs.set(cfg, [...(configs.get(cfg) ?? []), r]);
    }
    for (const [cfg, list] of configs) {
      const first = list[0];
      const who = `${name}, ${[first.harness, String(first.agent_model ?? "model not recorded").replace(/-GGUF$/i, ""), first.hardware === "Strix Point" ? "Strix Point" : null].filter(Boolean).join(" · ")}`;
      const ckey = (rule: string) => `${rule}@${cfg}:${suite}`;
      const clink = (extra: string) => link(`&harness=${encodeURIComponent(first.harness ?? "")}&model=${encodeURIComponent(first.agent_model ?? "")}${extra}`);
      const cadd = (rule: string, lv: Level, title: string, detail: string, href: string, subject?: number) =>
        out.push(...scored(rule, "evals", lv, title, detail, href, ckey(rule), subject == null ? undefined : String(subject)));
      const night = list.filter((r) => r.kind === "Nightly" && r.tierLabel !== "backlog" && now - Date.parse(r.created_at) <= 7 * DAY).at(-1);
      if (night) cadd("evals.nightly", level(night.passRate, TH.evalPass), `${who}: nightly passed ${pct(night.passRate, 1)}`, `${night.passed} of ${night.scenarios - night.skipped} ${unit} on ${night.created_at.slice(0, 10)} (${night.tierLabel} tier); the target is 80%.`, clink(`&run=${night.run_id}#k-e-nightly`));
      const rel = list.filter((r) => r.kind === "Release" || r.kind === "Release candidate").at(-1);
      if (rel) cadd("evals.release", level(rel.passRate, TH.evalPass), `${who}: ${rel.ref} passed ${pct(rel.passRate, 1)}`, `${rel.passed} of ${rel.scenarios - rel.skipped} ${unit} (${rel.tierLabel} tier); the target is 80%.`, clink(`&run=${rel.run_id}#k-e-release`), rel.run_id);
      const latest = list.at(-1);
      // The API sends the selected run's rows, each beside its last result in a run of the same configuration.
      const scen = ((latest.run_id === e.selected ? e.scenarios : e.latestByConfig?.[latest.run_id]) ?? []) as J[];
      // Results lost to infrastructure or thrown out have their own rules; a regression is the agent doing worse.
      const reg = scen.filter((x) => x.previous === "PASS" && x.status !== "PASS" && !String(x.status).startsWith("SKIPPED") && !INFRA.has(x.status));
      const attempted = latest.scenarios - latest.skipped;
      if (reg.length) {
        const lv: Level = reg.length >= 5 || (attempted > 0 && reg.length / attempted >= 0.1) ? "bad" : "warn";
        cadd("evals.regressions", lv, `${who}: ${plural(reg.length, unit === "tasks" ? "task" : "scenario")} regressed`, clip(`In ${latest.is_tag ? latest.ref : `the run of ${latest.created_at.slice(0, 10)}`}: ${reg.slice(0, 6).map((x) => x.scenario_id).join(", ")}${reg.length > 6 ? ` and ${reg.length - 6} more` : ""}.`), clink(`&run=${latest.run_id}&sf=changed#scen`), latest.run_id);
      }
      const lost = list.filter((r) => r.infra > 0).length;
      cadd("evals.infra", level(lost / list.length, TH.evalInfraShare), `${who}: ${lost} of ${plural(list.length, "run")} lost results to infrastructure`, `Runs in ${W} with results that ended in an infrastructure, setup or harness error, or were thrown out or left ungraded; they say nothing about the agent.`, clink("#k-e-infra"));
      if (suite === "pcevals") {
        if (latest.contaminated > 0) out.push({ rule: "evals.contaminated", key: ckey("evals.contaminated"), subject: String(latest.run_id), page: "evals", severity: "bad", title: `${who}: ${plural(latest.contaminated, "result")} contaminated`, detail: `Thrown out of the run of ${latest.created_at.slice(0, 10)} because the agent could have seen an answer. Check the isolation of that machine before trusting the rest.`, href: clink(`&run=${latest.run_id}#scen`) });
        else if (latest.notGraded > 0) out.push({ rule: "evals.contaminated", key: ckey("evals.contaminated"), subject: String(latest.run_id), page: "evals", severity: "warn", title: `${who}: ${plural(latest.notGraded, "result")} not graded`, detail: `The run of ${latest.created_at.slice(0, 10)} finished with tasks nobody graded, usually the judge running out of quota.`, href: clink(`&run=${latest.run_id}#scen`) });
        const before = list.at(-2);
        if (before && before.tasks_fingerprint && latest.tasks_fingerprint && before.tasks_fingerprint !== latest.tasks_fingerprint) {
          out.push({ rule: "evals.benchmark-changed", key: ckey("evals.benchmark-changed"), subject: String(latest.run_id), page: "evals", severity: "warn", title: `${who}: the benchmark's tasks changed`, detail: `The run of ${latest.created_at.slice(0, 10)} used ${latest.bench_version ?? "a new version"}; the one before used ${before.bench_version ?? "another"}. Results on either side are not compared with each other.`, href: clink(`&run=${latest.run_id}`) });
        }
      }
    }
    if (suite === "pcevals") {
      const verdict = ((e.gate ?? []) as J[])[0];
      if (verdict?.verdict === "FAIL") {
        const why = (verdict.reasons as J[]).map((r) => (r.task ? `${r.code} (${r.task})` : r.code));
        out.push({ rule: "evals.gate", key: key("evals.gate"), subject: String(verdict.run_id), page: "evals", severity: verdict.enforced ? "bad" : "warn", title: verdict.enforced ? `Release gate blocks ${verdict.ref ?? "the latest run"}` : `Release gate would block ${verdict.ref ?? "the latest run"}`, detail: clip(`${verdict.enforced ? "Enforced" : "Reporting only"}. ${[...new Set(why)].slice(0, 8).join(", ")}.`), href: link("#gate") });
      }
    }
  }
  return out;
}

/** When the main data was last collected: the pages count waits from here, not from now. */
async function asOfMs(db: D1Database, now: number): Promise<number> {
  const { last } = await latestLog(db);
  // As the pages do: a source whose latest collection failed does not count.
  const t = ["issues", "commits", "runs", "releases"].map((k) => last.get(k)).filter((r): r is LogRow => !!r?.ok).map((r) => Date.parse(r.finished_at));
  return t.length ? Math.min(...t) : now;
}

export interface Evaluation {
  findings: Finding[];
  /** Groups whose rules ran; alerts of the others are left as they are. */
  checked: AlertPage[];
  errors: string[];
}

/** Runs every rule. A group that throws is reported in `errors` and left out of `checked`. */
export async function evaluate(env: AlertEnv, now = Date.now()): Promise<Evaluation> {
  const core = formatPeople((await coreTeam(env.DB, env.MAINTAINER_LOGINS)).people);
  const asOf = await asOfMs(env.DB, now);
  const groups: Record<AlertPage, () => Promise<Finding[]>> = {
    data: () => dataRules(env.DB, now),
    users: () => usersRules(env.DB, now),
    growth: () => growthRules(env.DB, core),
    developers: () => developerRules(env.DB, core, asOf),
    ci: () => ciRules(env.DB, now),
    evals: () => evalRules(env.DB, now),
  };
  const out: Evaluation = { findings: [], checked: [], errors: [] };
  for (const g of GROUPS) {
    try {
      const found = await groups[g]();
      const unknown = found.find((f) => !RULE_IDS.has(f.rule));
      if (unknown) throw new Error(`rule "${unknown.rule}" is not in RULES`);
      out.findings.push(...found);
      out.checked.push(g);
    } catch (e) {
      out.errors.push(`${g}: ${(e as Error).message}`);
    }
  }
  return out;
}

export interface AlertRow extends Finding {
  id: number;
  first_seen: string;
  last_seen: string;
  resolved_at: string | null;
  notified_at: string | null;
  resolve_notified_at?: string | null;
}

interface RuleOption {
  rule: string;
  enabled: number;
  notify: number;
}

const ruleOptions = async (db: D1Database): Promise<Map<string, RuleOption>> =>
  new Map((await db.prepare("SELECT rule, enabled, notify FROM alert_rules").all<RuleOption>()).results.map((r) => [r.rule, r]));

const activeMutes = async (db: D1Database, nowIso: string): Promise<Map<string, string>> =>
  new Map((await db.prepare("SELECT key, until FROM alert_mutes WHERE until > ?").bind(nowIso).all<{ key: string; until: string }>()).results.map((r) => [r.key, r.until]));

export interface Changes {
  opened: AlertRow[];
  escalated: AlertRow[];
  resolved: AlertRow[];
}

/**
 * Brings `alerts` in line with what the rules found: opens, updates and closes
 * rows, all in one transaction. Returns what changed, with each row as it is
 * now stored.
 */
export async function reconcile(db: D1Database, ev: Evaluation, now = Date.now()): Promise<Changes> {
  const nowIso = new Date(now).toISOString();
  const options = await ruleOptions(db);
  const on = (rule: string) => options.get(rule)?.enabled !== 0;
  const open = (await db.prepare("SELECT * FROM alerts WHERE resolved_at IS NULL").all<AlertRow>()).results;
  const byKey = new Map(open.map((a) => [a.key, a]));
  const found = new Map(ev.findings.filter((f) => on(f.rule)).map((f) => [f.key, f]));
  const stmts: D1PreparedStatement[] = [];
  const changes: Changes = { opened: [], escalated: [], resolved: [] };
  for (const f of found.values()) {
    const cur = byKey.get(f.key);
    if (!cur) {
      // Two checks can overlap (Check now during the nightly run); the second updates what the first opened.
      stmts.push(
        db.prepare(
          "INSERT INTO alerts (key, rule, page, severity, title, detail, href, subject, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
            "ON CONFLICT(key) WHERE resolved_at IS NULL DO UPDATE SET severity = excluded.severity, title = excluded.title, detail = excluded.detail, href = excluded.href, subject = excluded.subject, last_seen = excluded.last_seen",
        ).bind(f.key, f.rule, f.page, f.severity, f.title, f.detail, f.href, f.subject ?? null, nowIso, nowIso),
      );
      changes.opened.push({ ...f, id: 0, first_seen: nowIso, last_seen: nowIso, resolved_at: null, notified_at: null });
    } else {
      // A newer run behind the same alert is news: it is sent again, and a mute of the old run no longer holds.
      const renewed = (cur.subject ?? null) !== (f.subject ?? null);
      stmts.push(
        db.prepare(`UPDATE alerts SET severity = ?, title = ?, detail = ?, href = ?, subject = ?, last_seen = ?${renewed ? ", notified_at = NULL" : ""} WHERE id = ?`)
          .bind(f.severity, f.title, f.detail, f.href, f.subject ?? null, nowIso, cur.id),
      );
      if (renewed) stmts.push(db.prepare("DELETE FROM alert_mutes WHERE key = ?").bind(f.key));
      if ((cur.severity === "warn" && f.severity === "bad") || renewed) changes.escalated.push({ ...cur, ...f, last_seen: nowIso });
    }
  }
  const checked = new Set<string>(ev.checked);
  for (const a of open) {
    // Close what the rules no longer find, but only where they ran; a rule turned off closes its alerts too.
    if (found.has(a.key) || (on(a.rule) && !checked.has(a.page))) continue;
    // Turning a rule off is not a fix, so it sends no "resolved".
    stmts.push(
      on(a.rule)
        ? db.prepare("UPDATE alerts SET resolved_at = ? WHERE id = ? AND resolved_at IS NULL").bind(nowIso, a.id)
        : db.prepare("UPDATE alerts SET resolved_at = ?, resolve_notified_at = ? WHERE id = ? AND resolved_at IS NULL").bind(nowIso, nowIso, a.id),
    );
    // A mute belongs to this occurrence; the same condition coming back must be seen.
    stmts.push(db.prepare("DELETE FROM alert_mutes WHERE key = ?").bind(a.key));
    changes.resolved.push({ ...a, resolved_at: nowIso });
  }
  // History is kept for half a year; the check log for its last 200 entries.
  stmts.push(db.prepare("DELETE FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at < ?").bind(new Date(now - 180 * DAY).toISOString()));
  stmts.push(db.prepare("DELETE FROM alert_checks WHERE id <= (SELECT MAX(id) FROM alert_checks) - 200"));
  stmts.push(db.prepare("DELETE FROM alert_mutes WHERE until <= ?").bind(nowIso));
  await db.batch(stmts);
  return changes;
}

export type WebhookFormat = "slack" | "discord" | "json";
const FORMATS: WebhookFormat[] = ["slack", "discord", "json"];

/** The webhook settings, or null when no webhook is set. A half-set webhook is an error, not "off". */
export function webhookConfig(env: AlertEnv): { url: string; format: WebhookFormat; adminUrl: string } | null {
  const url = env.ALERT_WEBHOOK_URL?.trim();
  if (!url) return null;
  // The address is a secret: no error here may repeat it.
  if (!/^https:\/\/\S+$/.test(url) || !URL.canParse(url)) throw new Error("ALERT_WEBHOOK_URL must be one valid https:// address. Set it again with `wrangler secret put ALERT_WEBHOOK_URL`.");
  const format = env.ALERT_WEBHOOK_FORMAT?.trim();
  if (!FORMATS.includes(format as WebhookFormat)) {
    throw new Error(`ALERT_WEBHOOK_URL is set but ALERT_WEBHOOK_FORMAT is ${format ? `"${format}"` : "not"}; set it to one of ${FORMATS.join(", ")} in wrangler.toml.`);
  }
  const adminUrl = env.ADMIN_URL?.trim().replace(/\/$/, "");
  if (!adminUrl || !/^https:\/\//.test(adminUrl)) throw new Error("ALERT_WEBHOOK_URL is set but ADMIN_URL is not an https:// address; set ADMIN_URL in wrangler.toml to the dashboard's address (for example https://amd-gaia.ai/admin).");
  return { url, format: format as WebhookFormat, adminUrl };
}

const PAGE_NAME: Record<AlertPage, string> = { data: "Data", users: "Users", growth: "Growth", developers: "Developers", ci: "CI", evals: "Evals" };

/** The message a webhook receives. Discord caps a message at 2,000 characters, so the list is cut to fit with a count of the rest. */
export function webhookBody(format: WebhookFormat, adminUrl: string, opened: AlertRow[], resolved: AlertRow[]): Record<string, unknown> {
  const head = `GAIA admin: ${[opened.length ? plural(opened.length, "new red alert") : "", resolved.length ? `${resolved.length} resolved` : ""].filter(Boolean).join(", ")}`;
  const lines = [
    ...opened.map((a) => `🔴 ${PAGE_NAME[a.page]}: ${a.title}. ${a.detail}`),
    ...resolved.map((a) => `✅ Resolved: ${PAGE_NAME[a.page]}: ${a.title}`),
  ];
  const foot = `${adminUrl}/alerts`;
  const limit = format === "discord" ? 1900 : 3500;
  const kept: string[] = [];
  let size = head.length + foot.length + 2;
  for (const l of lines) {
    const line = clip(l, 400);
    if (size + line.length + 1 > limit - 20) break;
    kept.push(line);
    size += line.length + 1;
  }
  if (kept.length < lines.length) kept.push(`… and ${lines.length - kept.length} more`);
  const text = [head, ...kept, foot].join("\n");
  if (format === "discord") return { content: text };
  if (format === "slack") return { text };
  const brief = (a: AlertRow) => ({ key: a.key, page: a.page, severity: a.severity, title: a.title, detail: a.detail, url: `${adminUrl}${a.href.replace(/^\/admin/, "")}`, first_seen: a.first_seen });
  return { text, opened: opened.map(brief), resolved: resolved.map(brief), url: foot };
}

type Fetcher = (url: string, init?: RequestInit) => Promise<Response>;

/**
 * Sends red alerts not yet sent, and the resolution of ones that were sent,
 * to the webhook. Muted alerts and rules with notify off are not sent. Both
 * are marked as sent only after the webhook accepted them, so a failed send
 * is retried by the next check.
 */
export async function notify(env: AlertEnv, f: Fetcher, now = Date.now()): Promise<string> {
  const hook = webhookConfig(env);
  if (!hook) return "no webhook set";
  const nowIso = new Date(now).toISOString();
  const options = await ruleOptions(env.DB);
  const muted = await activeMutes(env.DB, nowIso);
  const wanted = (a: { rule: string; key: string }) => options.get(a.rule)?.notify !== 0 && !muted.has(a.key);
  // Everything red and unsent, not just this check's changes: an earlier failed send, or an alert whose mute ran out.
  const unsent = (await env.DB.prepare("SELECT * FROM alerts WHERE resolved_at IS NULL AND severity = 'bad' AND notified_at IS NULL").all<AlertRow>()).results.filter(wanted);
  // A resolution older than a week is no longer news; it stays in the page's history.
  const resolved = (
    await env.DB.prepare("SELECT * FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at >= ? AND notified_at IS NOT NULL AND resolve_notified_at IS NULL ORDER BY resolved_at")
      .bind(new Date(now - 7 * DAY).toISOString())
      .all<AlertRow>()
  ).results.filter((a) => options.get(a.rule)?.notify !== 0);
  if (!unsent.length && !resolved.length) return "nothing to send";
  let res: Response;
  try {
    res = await f(hook.url, { signal: AbortSignal.timeout(15_000), method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(webhookBody(hook.format, hook.adminUrl, unsent, resolved)) });
  } catch (e) {
    // A network error's message can quote the address, which is a secret; keep its kind only.
    throw new Error(`The alert webhook could not be reached (${(e as Error).name}). Check ALERT_WEBHOOK_URL and the service's status; the send is retried at the next check.`);
  }
  if (!res.ok) throw new Error(`The alert webhook answered HTTP ${res.status}. Check ALERT_WEBHOOK_URL and that ALERT_WEBHOOK_FORMAT (${hook.format}) matches the service.`);
  // D1 binds at most 100 values per statement.
  const mark = (col: string, rows: AlertRow[]) =>
    Array.from({ length: Math.ceil(rows.length / 90) }, (_, i) => rows.slice(i * 90, i * 90 + 90)).map((part) =>
      env.DB.prepare(`UPDATE alerts SET ${col} = ? WHERE id IN (${part.map(() => "?").join(",")})`).bind(nowIso, ...part.map((a) => a.id)),
    );
  const marks = [...mark("notified_at", unsent), ...mark("resolve_notified_at", resolved)];
  await env.DB.batch(marks);
  return `sent ${unsent.length} new and ${resolved.length} resolved`;
}

/**
 * One full check: evaluate, store, notify, and log the outcome. Throws when
 * any rule group or the webhook failed, after storing everything that worked.
 */
export async function checkAlerts(env: AlertEnv, f: Fetcher = (u, i) => fetch(u, i), now = Date.now()): Promise<string> {
  const errors: string[] = [];
  let summary = "";
  try {
    const ev = await evaluate(env, now);
    errors.push(...ev.errors);
    const changes = await reconcile(env.DB, ev, now);
    const open = await env.DB.prepare("SELECT SUM(severity = 'bad') AS bad, SUM(severity = 'warn') AS warn FROM alerts WHERE resolved_at IS NULL").first<{ bad: number | null; warn: number | null }>();
    summary = `${open?.bad ?? 0} red and ${open?.warn ?? 0} amber open; ${changes.opened.length} opened, ${changes.resolved.length} resolved`;
    try {
      summary += `; webhook: ${await notify(env, f, now)}`;
    } catch (e) {
      errors.push(`webhook: ${(e as Error).message}`);
    }
  } catch (e) {
    errors.push((e as Error).message);
  }
  const detail = errors.length ? `${summary ? `${summary}. ` : ""}Could not check: ${errors.join(" | ")}` : summary;
  await env.DB.prepare("INSERT INTO alert_checks (finished_at, ok, detail) VALUES (?, ?, ?)").bind(new Date(now).toISOString(), errors.length ? 0 : 1, clip(detail, 2000)).run();
  if (errors.length) throw new Error(detail);
  return detail;
}

/** Everything the Alerts page and the bell on every page show. */
export async function alertsPayload(env: AlertEnv, now = Date.now()): Promise<Record<string, unknown>> {
  const db = env.DB;
  const nowIso = new Date(now).toISOString();
  const muted = await activeMutes(db, nowIso);
  const options = await ruleOptions(db);
  const open = (await db.prepare("SELECT * FROM alerts WHERE resolved_at IS NULL ORDER BY severity = 'bad' DESC, first_seen DESC").all<AlertRow>()).results;
  const resolved = (await db.prepare("SELECT * FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at >= ? ORDER BY resolved_at DESC LIMIT 100").bind(new Date(now - 30 * DAY).toISOString()).all<AlertRow>()).results;
  const check = await db.prepare("SELECT finished_at, ok, detail FROM alert_checks ORDER BY id DESC LIMIT 1").first<{ finished_at: string; ok: number; detail: string }>();
  let webhook: { on: boolean; format: string | null; error: string | null };
  try {
    const hook = webhookConfig(env);
    webhook = { on: !!hook, format: hook?.format ?? null, error: null };
  } catch (e) {
    webhook = { on: false, format: null, error: (e as Error).message };
  }
  const card = new Map(RULES.map((r) => [r.id, !!r.card]));
  return {
    open: open.map((a) => ({ ...a, mutedUntil: muted.get(a.key) ?? null, card: card.get(a.rule) ?? false })),
    resolved,
    rules: RULES.map((r) => ({ ...r, enabled: options.get(r.id)?.enabled !== 0, notify: options.get(r.id)?.notify !== 0 })),
    check: check ?? null,
    // The check runs with the nightly collection; an old one means alerts here are out of date.
    stale: !check || now - Date.parse(check.finished_at) > STALE_HOURS * 3_600_000,
    staleHours: STALE_HOURS,
    windowDays: ALERT_WINDOW_DAYS,
    webhook,
    sources: (await db.prepare(`SELECT finished_at, source, ok, detail FROM collect_log WHERE id IN (SELECT MAX(id) FROM collect_log WHERE NOT ${RUNNING} GROUP BY source) ORDER BY source`).all()).results,
  };
}

export async function saveRuleOption(db: D1Database, rule: string, enabled: boolean, notifyOn: boolean, by: string, now = new Date()): Promise<void> {
  if (!RULE_IDS.has(rule)) throw new Error(`Unknown alert rule "${rule}".`);
  await db
    .prepare(
      "INSERT INTO alert_rules (rule, enabled, notify, updated_at, updated_by) VALUES (?, ?, ?, ?, ?) " +
        "ON CONFLICT(rule) DO UPDATE SET enabled = excluded.enabled, notify = excluded.notify, updated_at = excluded.updated_at, updated_by = excluded.updated_by",
    )
    .bind(rule, enabled ? 1 : 0, notifyOn ? 1 : 0, now.toISOString(), by)
    .run();
}

/** Mutes one open alert for `muteDays` days, or lifts the mute with 0. */
export async function saveMute(db: D1Database, key: string, muteDays: number, by: string, now = new Date()): Promise<void> {
  if (!Number.isInteger(muteDays) || muteDays < 0 || muteDays > 90) throw new Error("days must be a whole number from 0 (unmute) to 90.");
  const exists = await db.prepare("SELECT 1 AS x FROM alerts WHERE key = ? AND resolved_at IS NULL").bind(key).first();
  if (!exists) throw new Error(`No open alert has the key "${key}".`);
  if (muteDays === 0) {
    await db.prepare("DELETE FROM alert_mutes WHERE key = ?").bind(key).run();
    return;
  }
  await db
    .prepare(
      "INSERT INTO alert_mutes (key, until, updated_at, updated_by) VALUES (?, ?, ?, ?) " +
        "ON CONFLICT(key) DO UPDATE SET until = excluded.until, updated_at = excluded.updated_at, updated_by = excluded.updated_by",
    )
    .bind(key, new Date(now.getTime() + muteDays * DAY).toISOString(), now.toISOString(), by)
    .run();
}
