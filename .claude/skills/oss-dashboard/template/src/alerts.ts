/**
 * Alerts: one list of what needs attention across every page.
 *
 * After each collection the rules below are checked against the same payloads
 * the pages read (through `handleApi`), over a fixed window, with the same
 * cut-offs and minimum samples (`TH`, `MIN`, `TARGETS`). What a rule finds is
 * kept in `alerts`: a row opens when a condition first holds, is updated while
 * it holds, and is closed by the first check that no longer finds it. Red
 * alerts can also be sent to a chat webhook.
 *
 * A rule that cannot be checked is an error, never "nothing found": its open
 * alerts stay open and the failure is recorded in `alert_checks`.
 */

import { handleApi } from "./api";
import { DEFAULT_BRANCH_BUILD_SQL } from "./build";
import { currentSourceName, SOURCES } from "./collector";
import { EVAL_WORKFLOWS, PROJECT, TARGETS, TESTS } from "./config";
import { matchesTrigger } from "./evalstats";
import { REGISTRIES } from "./page";
import { coreTeam, formatPeople } from "./settings";
import { MIN, TH, level, worst, type Level, type Rule } from "./thresholds";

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
/** An eval suite with no result for this long is taken as retired, not stale. */
export const EVAL_RETIRED_DAYS = 90;

const B = PROJECT.basePath;
const EVALS_ON = EVAL_WORKFLOWS.length > 0;

/** Pages this configuration shows; a group for any other page neither runs nor lists its rules. */
export const ALERT_PAGES: AlertPage[] = ["data", "users", "growth", "developers", "ci", ...(EVALS_ON ? (["evals"] as const) : [])];

const pct = (x: number, d = 0) => `${(x * 100).toFixed(d)}%`;
const signed = (x: number) => `${x >= 0 ? "+" : ""}${Math.round(x * 100)}%`;
const days = (d: number) => (d < 1 ? `${Math.max(1, Math.round(d * 24))} hours` : `${d.toFixed(d < 10 ? 1 : 0)} days`);
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const clip = (s: string, n = 300) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);
const W = `the last ${ALERT_WINDOW_DAYS} days`;
const band = (r: Rule, f: (v: number) => string) => `Amber ${r.higher === false ? "above" : "below"} ${f(r.good)}, red ${r.higher === false ? "above" : "below"} ${f(r.warn)}.`;
const growthBand = (t: { good: number; warn: number }, f: (v: number) => string) => `Amber below ${f(t.good)}, red below ${f(t.warn)}.`;

const ALL_RULES: (RuleDef & { on?: boolean })[] = [
  { id: "collect.failed", page: "data", title: "A data source is failing", what: "A source's last collection failed, so its charts show old data. Red." },
  { id: "collect.stale", page: "data", title: "Collection has stopped", what: `A source has not been collected successfully for ${STALE_HOURS} hours, or nothing has been tried in that time. Red.` },
  { id: "collect.behind", page: "data", title: "Evals still catching up", what: "More eval runs are waiting than one collection reads. Amber.", on: EVALS_ON },
  { id: "users.release-age", page: "users", title: "No recent release", what: `Days since the last final release. Amber after ${TH.releaseAgeDays.good}, red after ${TH.releaseAgeDays.warn}.`, card: true },
  { id: "users.package-downloads", page: "users", title: "Package downloads falling", what: `Registry downloads over ${ALERT_WINDOW_DAYS} days against the ${ALERT_WINDOW_DAYS} before. Amber when down more than ${pct(1 - TH.packageTrend.good)}, red more than ${pct(1 - TH.packageTrend.warn)}.`, card: true, on: REGISTRIES.length > 0 },
  { id: "users.unclassified", page: "users", title: "Release files not recognised", what: "The newest final release has downloads of files no rule in config.ts gives an OS or a product. Amber." },
  { id: "growth.stars", page: "growth", title: "Star growth below target", what: `Monthly star growth. ${growthBand(TARGETS.starRate, (v) => pct(v, 1))}`, card: true },
  { id: "growth.forks", page: "growth", title: "Fork growth below target", what: `Monthly fork growth. ${growthBand(TARGETS.forkRate, (v) => pct(v, 1))} Not raised while the fork list and GitHub's count disagree, or forks jump fivefold.`, card: true },
  { id: "growth.active", page: "growth", title: "Fewer active contributors", what: `Active contributors against the ${ALERT_WINDOW_DAYS} days before. ${growthBand(TARGETS.activeRatio, (v) => pct(v))} From ${MIN.people} people.`, card: true },
  { id: "growth.newcomers", page: "growth", title: "Few newcomers", what: `First-time contributors a month. ${growthBand(TARGETS.newPer30, String)}`, card: true },
  { id: "growth.downloads", page: "growth", title: "Downloads falling", what: `Package downloads and release installs against the window before. ${growthBand(TARGETS.downloads, signed)}`, card: true },
  { id: "growth.retention", page: "growth", title: "Newcomers not returning", what: `Share of newcomers who open another PR within 90 days. ${growthBand(TARGETS.retention, (v) => pct(v))} From ${MIN.people} newcomers.`, card: true },
  { id: "growth.external", page: "growth", title: "Few outside pull requests", what: `Share of merged PRs from outside the core team. ${growthBand(TARGETS.external, (v) => pct(v))} From ${MIN.items} merged PRs.`, card: true },
  { id: "growth.bus-factor", page: "growth", title: "Low bus factor", what: `People who made half the commits. ${growthBand(TARGETS.busFactor, String)} From ${MIN.people} active people.`, card: true },
  { id: "dev.merged", page: "developers", title: "Pull requests not keeping up", what: `PRs merged against opened (${band(TH.mergedVsOpened, (v) => pct(v))}), and the merge pace against the ${ALERT_WINDOW_DAYS} days before.`, card: true },
  { id: "dev.issues-closed", page: "developers", title: "Issues closing slower than they open", what: `Issues closed against opened. ${band(TH.issuesClosedVsOpened, (v) => pct(v))}`, card: true },
  { id: "dev.backlog", page: "developers", title: "Issue backlog growing", what: `Open issues against ${ALERT_WINDOW_DAYS} days ago. Amber when up, red when up more than ${pct(TH.backlogGrowth.warn)}.`, card: true },
  { id: "dev.stale-prs", page: "developers", title: "Old open pull requests", what: `Share of open PRs older than 14 days. ${band(TH.stalePrShare, (v) => pct(v))}`, card: true },
  { id: "dev.commit-authors", page: "developers", title: "Fewer commit authors", what: `Commit authors against the ${ALERT_WINDOW_DAYS} days before. ${band(TH.commitAuthors, (v) => pct(v))}`, card: true },
  { id: "dev.time-to-merge", page: "developers", title: "Slow to merge", what: "Median and 90th-percentile time to merge, by LinearB's bands.", card: true },
  { id: "dev.time-to-close", page: "developers", title: "Slow to close issues", what: "Median and 90th-percentile time to close an issue; not raised while issues close as fast as they open.", card: true },
  { id: "ci.pass-rate", page: "ci", title: "The default branch is failing often", what: `Pass rate of build runs on ${PROJECT.defaultBranch}. ${band(TH.passRate, (v) => pct(v))}`, card: true },
  { id: "ci.workflows-below", page: "ci", title: `Workflows below ${pct(TH.passRate.good)}`, what: `Workflows on ${PROJECT.defaultBranch} passing less than ${pct(TH.passRate.good)} of the time. Amber for any, red for more than ${TH.workflowsBelow.warn}.`, card: true },
  { id: "ci.workflow-broken", page: "ci", title: "A workflow keeps failing", what: `A workflow whose last 3 build runs on ${PROJECT.defaultBranch} all failed. Red.` },
  { id: "ci.flaky", page: "ci", title: "Flaky commits", what: `Share of commits where a workflow failed and then passed. ${band(TH.flakyShare, (v) => pct(v))}`, card: true },
  { id: "ci.tests", page: "ci", title: "Tests failing or shrinking", what: "Red when tests fail on the default branch; amber when the count went down.", card: true, on: !!TESTS.workflow },
  { id: "ci.time", page: "ci", title: "CI time growing", what: `CI time against the ${ALERT_WINDOW_DAYS} days before. Amber when up more than ${pct(TH.ciTimeGrowth.good)}, red more than ${pct(TH.ciTimeGrowth.warn)}.`, card: true },
  { id: "evals.stale", page: "evals", title: "No recent eval result", what: `Days since a suite last produced a result on the default branch or a release. Amber after ${TH.evalAgeDays.good}, red after ${TH.evalAgeDays.warn}; a suite silent for ${EVAL_RETIRED_DAYS} days counts as retired.`, on: EVALS_ON },
  { id: "evals.no-results", page: "evals", title: "An eval run measured nothing", what: "A default-branch or release run of an eval workflow in the last 7 days finished without an eval-results artifact. Red.", on: EVALS_ON },
  { id: "evals.regressions", page: "evals", title: "Eval regressions", what: `Results that passed in their previous comparable run and fail in a suite's latest run. Amber for 1 to ${TH.evalRegressions.warn}, red for more.`, card: true, on: EVALS_ON },
  { id: "evals.errors", page: "evals", title: "Eval runs with errors", what: `Share of a suite's runs with results that ended in ERROR. Amber for any, red above ${pct(TH.evalErrorShare.warn)}.`, card: true, on: EVALS_ON },
];

export const RULES: RuleDef[] = ALL_RULES.filter((r) => r.on !== false && ALERT_PAGES.includes(r.page)).map(({ on: _on, ...r }) => r);
const RULE_IDS = new Set(RULES.map((r) => r.id));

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

// The payloads are the pages' own JSON, read loosely here as the pages read them.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type J = any;

const DAY = 86_400_000;
const shiftDay = (day: string, n: number) => new Date(Date.parse(`${day}T00:00:00Z`) + n * DAY).toISOString().slice(0, 10);
const enough = (n: number | null | undefined, min: number) => n != null && n >= min;

/** A finding when a scored number is amber or red; nothing when it is green or has no value. */
function scored(rule: string, page: AlertPage, lv: Level, title: string, detail: string, href: string, key = rule, subject?: string): Finding[] {
  return lv === "bad" || lv === "warn" ? [{ rule, key, page, severity: lv, title, detail, href, ...(subject ? { subject } : {}) }] : [];
}
const grow = (t: { good: number; warn: number }, higher = true): Rule => ({ good: t.good, warn: t.warn, higher });

async function page(db: D1Database, path: string, query = ""): Promise<J> {
  const res = await handleApi(db, path, new URL(`http://dashboard.internal${B}${path}?range=${ALERT_WINDOW_DAYS}${query ? `&${query}` : ""}`));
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

/** The latest result and the latest success of each source this configuration collects, under its current name. */
async function latestLog(db: D1Database): Promise<{ last: Map<string, LogRow>; lastOk: Map<string, string> }> {
  const rows = (await db.prepare("SELECT finished_at, source, ok, detail FROM collect_log WHERE id IN (SELECT MAX(id) FROM collect_log GROUP BY source)").all<LogRow>()).results;
  const oks = (await db.prepare("SELECT source, MAX(finished_at) AS at FROM collect_log WHERE ok = 1 GROUP BY source").all<{ source: string; at: string }>()).results;
  const last = new Map<string, LogRow>();
  const lastOk = new Map<string, string>();
  for (const r of rows) {
    const name = currentSourceName(r.source);
    const seen = last.get(name);
    if (SOURCES.includes(name) && (!seen || seen.finished_at < r.finished_at)) last.set(name, { ...r, source: name });
  }
  for (const r of oks) {
    const name = currentSourceName(r.source);
    const seen = lastOk.get(name);
    if (SOURCES.includes(name) && (!seen || seen < r.at)) lastOk.set(name, r.at);
  }
  return { last, lastOk };
}

async function dataRules(db: D1Database, now: number): Promise<Finding[]> {
  const { last, lastOk } = await latestLog(db);
  const out: Finding[] = [];
  const href = `${B}/alerts#sources`;
  // The alert check logs itself as a source; a failed check is reported by the check, not as an alert about itself.
  last.delete("alerts");
  lastOk.delete("alerts");
  for (const [source, row] of last) {
    if (!row.ok) {
      out.push({ rule: "collect.failed", key: `collect.failed:${source}`, page: "data", severity: "bad", title: `Data source failing: ${source}`, detail: clip(row.detail), href });
    } else if (EVALS_ON && source === "evals" && /left for the next collection/.test(row.detail)) {
      out.push({ rule: "collect.behind", key: "collect.behind", page: "data", severity: "warn", title: "Evals still catching up", detail: clip(row.detail), href });
    }
  }
  const old = (at: string) => now - Date.parse(at) > STALE_HOURS * 3_600_000;
  const sources = [...last.keys()];
  // A source that has never succeeded has no last success; its last attempt dates it.
  const stale = sources.filter((s) => old(lastOk.get(s) ?? last.get(s)!.finished_at)).sort();
  if (stale.length) {
    const never = stale.filter((s) => !lastOk.has(s));
    const oldest = stale.map((s) => lastOk.get(s)).filter((x): x is string => !!x).sort()[0];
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
        (stopped ? "Nothing has been tried since then: check the Worker's cron trigger." : "Check the source's error and the Worker's GITHUB_TOKEN."),
      href,
    });
  }
  return out;
}

/** Users: the same figures as the Latest release and Package downloads cards, over the alert window. */
export function usersFindings(d: J, t: J | null, now: number): Finding[] {
  const out: Finding[] = [];
  const rels = (d.empty ? [] : d.releases) as J[];
  const last = rels.filter((r) => r.main && !r.rc).at(-1);
  if (rels.length && last) {
    const age = (now - Date.parse(last.publishedAt)) / DAY;
    out.push(...scored("users.release-age", "users", level(age, TH.releaseAgeDays), `${Math.round(age)} days since the last release`, `${last.tag} shipped ${last.publishedAt.slice(0, 10)}.`, `${B}#k-latest`));
    const noOs = last.byOs?.Unclassified ?? 0;
    const noProduct = last.byProduct?.Unclassified ?? 0;
    if (noOs + noProduct > 0) {
      const what = [noOs ? `${noOs.toLocaleString("en-US")} with no OS` : "", noProduct ? `${noProduct.toLocaleString("en-US")} with no product` : ""].filter(Boolean).join(" and ");
      out.push({ rule: "users.unclassified", key: "users.unclassified", page: "users", severity: "warn", title: `Release files not recognised in ${last.tag}`, detail: `Downloads of files no rule recognises: ${what}. They are missing from the OS and product splits; add a rule to OS_RULES or PRODUCT_RULES in src/config.ts.`, href: `${B}?mode=${noOs ? "os" : "product"}` });
    }
  }
  const pk = ((t?.packages ?? []) as J[]).map((r) => ({ day: r.day as string, pk: REGISTRIES.reduce<number | null>((s, [f]) => (r[f] != null ? (s ?? 0) + r[f] : s), null) }));
  const pd = pk.filter((r) => r.pk != null).map((r) => r.day);
  if (REGISTRIES.length && pd.length) {
    const n = ALERT_WINDOW_DAYS;
    const lastDay = pd.at(-1)!;
    const sum = (from: string, to: string) => pk.reduce((s, r) => (r.day >= from && r.day <= to && r.pk != null ? s + r.pk : s), 0);
    const from = shiftDay(lastDay, -(n - 1));
    const cur = sum(from, lastDay);
    const prev = pd[0]! <= shiftDay(from, -n) ? sum(shiftDay(from, -n), shiftDay(from, -1)) : null;
    const ratio = prev ? cur / prev : null;
    if (ratio != null && n >= MIN.trendDays) {
      out.push(...scored("users.package-downloads", "users", level(ratio, TH.packageTrend), `Package downloads ${signed(ratio - 1)}`, `${cur.toLocaleString("en-US")} downloads in the ${n} days to ${lastDay}, against ${prev!.toLocaleString("en-US")} in the ${n} before.`, `${B}#k-pkg`));
    }
  }
  return out;
}

/** Growth: the same figures, guards and TARGETS as the Growth page's cards. */
export function growthFindings(g: J): Finding[] {
  const out: Finding[] = [];
  const c = g.current;
  const p = g.previous;
  if (g.days < 7) return out;
  const mo = g.days >= 30;
  const add = (rule: string, lv: Level, title: string, detail: string, k: string, key = rule) => out.push(...scored(rule, "growth", lv, title, detail, `${B}/growth#k-${k}`, key));
  const missing = (k: string): string => g.notCollected?.[k]?.reason ?? "";
  if (mo && c.starGrowth != null) add("growth.stars", level(c.starRate30, grow(TARGETS.starRate)), `Star growth ${pct(c.starRate30, 1)} a month`, `+${c.stars} stars in ${W}; the target is ${pct(TARGETS.starRate.good, 1)} a month.`, "g-stars");
  const fc = g.forkCheck;
  const forkOff = !!fc && fc.github != null && fc.listed > fc.github * 1.1;
  const forkJump = !forkOff && !!p && p.forkGrowth > 0 && c.forkGrowth != null && c.forkGrowth > p.forkGrowth * 5;
  if (mo && !forkOff && !forkJump) add("growth.forks", level(c.forkRate30, grow(TARGETS.forkRate)), `Fork growth ${pct(c.forkRate30, 1)} a month`, `+${c.forks} forks in ${W}; the target is ${pct(TARGETS.forkRate.good, 1)} a month.`, "g-forks");
  if (!missing("issues") && !missing("commits")) {
    if (p && enough(Math.min(p.active, c.active), MIN.people)) {
      const ac = p.active ? c.active / p.active - 1 : null;
      if (ac != null) add("growth.active", level(ac, { good: TARGETS.activeRatio.good - 1, warn: TARGETS.activeRatio.warn - 1 }), `Active contributors ${signed(ac)}`, `${c.active} active in ${W}, ${p.active} in the ${g.days} days before.`, "g-active");
    }
    const n30 = (c.newContributors * 30) / g.days;
    if (mo) add("growth.newcomers", level(n30, grow(TARGETS.newPer30)), `${Math.round(n30)} newcomers a month`, `${c.newContributors} first-time contributors in ${W}; the target is ${TARGETS.newPer30.good} a month.`, "g-new");
  }
  const d = g.downloads;
  if (d) {
    const pkgs = REGISTRIES.length > 0;
    const showInst = !!d.installs?.first && !(pkgs && d.packages.total > 0 && d.installs.total < d.packages.total * 0.01);
    for (const [k, label, card, on] of [["packages", "Package downloads", "g-pkg", pkgs], ["installs", "Installs", "g-inst", showInst]] as const) {
      const w = d[k];
      if (!on || w?.growth == null || g.days < MIN.trendDays) continue;
      add("growth.downloads", level(w.growth, grow(TARGETS.downloads)), `${label} ${signed(w.growth)}`, `${w.total.toLocaleString("en-US")} against ${w.previous.toLocaleString("en-US")} in the window before, to ${w.through}.`, card, `growth.downloads:${k}`);
    }
  }
  if (!missing("issues")) {
    const nc = g.newcomers;
    if (enough(nc?.cohort, MIN.people)) add("growth.retention", level(nc.rate, grow(TARGETS.retention)), `${pct(nc.rate)} of newcomers came back`, `${nc.returned} of ${nc.cohort} newcomers from 3 to 6 months ago opened another PR within 90 days; the target is ${pct(TARGETS.retention.good)}.`, "g-ret");
    if (enough(c.prsMerged, MIN.items)) add("growth.external", level(c.externalShare, grow(TARGETS.external)), `${pct(c.externalShare)} of merged PRs came from outside`, `Of ${c.prsMerged} PRs merged in ${W}; the target is ${pct(TARGETS.external.good)}.`, "g-ext");
  }
  if (!missing("commits") && enough(c.active, MIN.people) && c.busFactor != null) {
    add("growth.bus-factor", level(c.busFactor, grow(TARGETS.busFactor)), `Bus factor ${c.busFactor}`, `${plural(c.busFactor, "person made", "people made")} half the commits in ${W}; the target is ${TARGETS.busFactor.good} or more.`, "g-bus");
  }
  return out;
}

/** Developers: the same figures and guards as the Developers page's cards, everyone but bots counted. */
export function developerFindings(m: J): Finding[] {
  const s = m.summary;
  const p = m.previous;
  const out: Finding[] = [];
  const add = (rule: string, lv: Level, title: string, detail: string, k: string) => out.push(...scored(rule, "developers", lv, title, detail, `${B}/developers#k-${k}`));
  const noItems = !!m.notCollected?.issues;
  const noCommits = !!m.notCollected?.commits;
  if (!noItems) {
    const mr = enough(s.prsOpened, MIN.items) ? s.prsMerged / s.prsOpened : null;
    const mp = p && p.prsMerged >= MIN.pacePrs ? s.prsMerged / p.prsMerged - 1 : null;
    const lr = level(mr, TH.mergedVsOpened);
    const lp = level(mp, TH.mergePace);
    const lv = worst(lr, lp);
    add("dev.merged", lv, mp != null && lp === lv && lp !== lr ? `PR merge pace ${signed(mp)}` : `${mr == null ? "—" : pct(mr)} as many PRs merged as opened`, `${s.prsMerged} merged and ${s.prsOpened} opened in ${W}${p ? `; ${p.prsMerged} merged in the ${ALERT_WINDOW_DAYS} days before` : ""}.`, "k-merged");
    const cr = enough(s.issuesOpened, MIN.items) ? s.issuesClosed / s.issuesOpened : null;
    add("dev.issues-closed", level(cr, TH.issuesClosedVsOpened), `${cr == null ? "—" : pct(cr)} as many issues closed as opened`, `${s.issuesClosed} closed and ${s.issuesOpened} opened in ${W}.`, "k-closed");
    const start = p ? p.openIssues : null;
    const gr = enough(start, MIN.items) ? (s.openIssues - start) / start : null;
    if (gr != null) add("dev.backlog", level(Math.abs(gr) < 0.01 ? 0 : gr, TH.backlogGrowth), `Issue backlog ${signed(gr)}`, `${s.openIssues} open issues, ${start} at the start of ${W}.`, "k-open");
    const stale = enough(s.openPrs, MIN.items) ? s.staleOpenPrs / s.openPrs : null;
    add("dev.stale-prs", level(stale, TH.stalePrShare), `${stale == null ? "—" : pct(stale)} of open PRs are older than 14 days`, `${s.staleOpenPrs} of ${s.openPrs} open pull requests.`, "k-prs");
    const ttm = enough(s.prsMerged, MIN.items) ? worst(level(s.medianDaysToMerge, TH.mergeMedianDays), level(s.p90DaysToMerge, TH.mergeP90Days)) : "";
    add("dev.time-to-merge", ttm, `PRs take a median ${s.medianDaysToMerge == null ? "—" : days(s.medianDaysToMerge)} to merge`, `90th percentile ${s.p90DaysToMerge == null ? "—" : days(s.p90DaysToMerge)}, over ${s.prsMerged} PRs merged in ${W}.`, "k-ttm");
    let ttc = enough(s.issuesClosed, MIN.items) ? worst(level(s.medianDaysToClose, TH.closeMedianDays), level(s.p90DaysToClose, TH.closeP90Days)) : "";
    // Closing old issues raises time to close; while closures keep up with new issues that is a cleanup, not a problem.
    if ((ttc === "bad" || ttc === "warn") && cr != null && cr >= 1) ttc = "";
    add("dev.time-to-close", ttc, `Issues take a median ${s.medianDaysToClose == null ? "—" : days(s.medianDaysToClose)} to close`, `90th percentile ${s.p90DaysToClose == null ? "—" : days(s.p90DaysToClose)}, over ${s.issuesClosed} issues closed in ${W}.`, "k-ttc");
  }
  if (!noCommits) {
    const ac = p && enough(p.contributors, MIN.people) ? s.contributors / p.contributors : null;
    add("dev.commit-authors", level(ac, TH.commitAuthors), `${s.contributors} commit authors, down from ${p?.contributors}`, `People who committed to the default branch in ${W}, against the ${ALERT_WINDOW_DAYS} days before.`, "k-commits");
  }
  return out;
}

/** CI: the same figures and guards as the CI page's cards. */
export function ciFindings(ci: J, tests: J | null, ct: J): Finding[] {
  const out: Finding[] = [];
  const add = (rule: string, lv: Level, title: string, detail: string, anchor: string) => out.push(...scored(rule, "ci", lv, title, detail, `${B}/ci#${anchor}`));
  const br = PROJECT.defaultBranch;
  if (!ci?.coverage?.first) return out;
  const wf = (ci.main?.workflows ?? []) as J[];
  const ok = wf.reduce((n, x) => n + x.passed, 0);
  const tot = wf.reduce((n, x) => n + x.passed + x.failed, 0);
  if (tot >= MIN.decidedRuns) add("ci.pass-rate", level(ok / tot, TH.passRate), `Pass rate on ${br} is ${pct(ok / tot, 1)}`, `${ok} of ${tot} build runs passed in ${W}.`, "k-k-pass");
  if (wf.some((x) => x.passed + x.failed >= MIN.decidedRuns)) {
    const below = wf.filter((x) => x.passRate != null && x.passed + x.failed >= MIN.decidedRuns && x.passRate < TH.passRate.good).sort((a, b) => a.passRate - b.passRate);
    add("ci.workflows-below", level(below.length, TH.workflowsBelow), `${plural(below.length, "workflow")} below ${pct(TH.passRate.good)} on ${br}`, clip(below.map((x) => `${x.workflow} ${pct(x.passRate)}`).join(", ")), "k-k-below");
  }
  const commits = ci.main?.commits;
  if (enough(commits, MIN.commits)) add("ci.flaky", level(ci.main.flakyCommits / commits, TH.flakyShare), `${pct(ci.main.flakyCommits / commits, 1)} of commits were flaky`, `${ci.main.flakyCommits} of ${commits} commits had a workflow fail and then pass in ${W}.`, "k-k-flaky");
  const rows = (TESTS.workflow ? (tests?.rows ?? []) : []) as J[];
  if (rows.length) {
    const first = rows[0];
    const last = rows.at(-1);
    const failing = last.failed + last.errors;
    add("ci.tests", failing > 0 ? "bad" : last.total < first.total ? "warn" : "good", failing > 0 ? `${plural(failing, "test")} failing on ${br}` : `Test count fell by ${first.total - last.total}`, failing > 0 ? `In the ${br} run of ${TESTS.workflow} on ${last.day}.` : `${last.total} tests on ${last.day}, ${first.total} on ${first.day}.`, "k-k-tests");
  }
  if (ct) {
    const cur = (ct.current as J[]).reduce((n, r) => n + r.seconds, 0);
    const prev = ((ct.previous ?? []) as J[]).reduce((n, r) => n + r.seconds, 0);
    if (ct.previous && prev) add("ci.time", level((cur - prev) / prev, TH.ciTimeGrowth), `CI time ${signed((cur - prev) / prev)}`, `${Math.round(cur / 3600)} hours in ${W}, ${Math.round(prev / 3600)} in the ${ALERT_WINDOW_DAYS} before.`, "k-k-time");
  }
  return out;
}

async function ciRules(db: D1Database, now: number): Promise<Finding[]> {
  const out = ciFindings(await page(db, "/api/ci"), TESTS.workflow ? await page(db, "/api/tests") : null, await page(db, "/api/ci-time"));
  // A workflow whose latest decided build runs all failed is broken now, whatever its 30-day rate.
  const recent = (
    await db
      .prepare(`SELECT workflow, conclusion, created_at FROM workflow_runs WHERE ${DEFAULT_BRANCH_BUILD_SQL} AND conclusion IN ('success', 'failure') AND created_at >= ? ORDER BY created_at DESC`)
      .bind(new Date(now - 14 * DAY).toISOString())
      .all<{ workflow: string; conclusion: string; created_at: string }>()
  ).results;
  const byWf = new Map<string, { conclusion: string; created_at: string }[]>();
  for (const r of recent) (byWf.get(r.workflow) ?? byWf.set(r.workflow, []).get(r.workflow)!).push(r);
  for (const [name, runs] of byWf) {
    const streak = runs.findIndex((r) => r.conclusion !== "failure");
    const failing = streak < 0 ? runs.length : streak;
    if (failing >= 3) {
      out.push({ rule: "ci.workflow-broken", key: `ci.workflow-broken:${name}`, page: "ci", severity: "bad", title: `${name} has failed its last ${failing} runs on ${PROJECT.defaultBranch}`, detail: `Failing since ${runs[failing - 1]!.created_at.slice(0, 16).replace("T", " ")} UTC (build runs).`, href: `${B}/ci?wf=${encodeURIComponent(name)}#outcomes` });
    }
  }
  return out;
}

/** Evals: the Regressions and Runs-with-errors cards for one suite, as the page shows it with that suite picked. */
export function evalFindings(e: J): Finding[] {
  const out: Finding[] = [];
  if (!e.stored || !e.suite) return out;
  const suite = e.suite as string;
  const link = (k: string) => `${B}/evals?suite=${encodeURIComponent(suite)}#k-${k}`;
  const runs = (e.runs ?? []) as J[];
  const last = runs.at(-1);
  const rg = last ? last.regressed : null;
  if (rg != null) {
    out.push(...scored("evals.regressions", "evals", level(rg, TH.evalRegressions), `${suite}: ${plural(rg, "result")} regressed`, `${rg} results passed in their previous comparable run and fail in the run of ${last.created_at.slice(0, 10)}${last.ref ? ` (${last.ref})` : ""}.`, link("e-reg"), `evals.regressions:${suite}`, String(last.run_id)));
  }
  if (runs.length) {
    const er = runs.filter((r) => r.errors > 0).length;
    out.push(...scored("evals.errors", "evals", level(er / runs.length, TH.evalErrorShare), `${suite}: ${er} of ${plural(runs.length, "run")} had errors`, `Runs in ${W} with results that ended in ERROR: the harness or infrastructure broke, so they say nothing about what was tested.`, link("e-err"), `evals.errors:${suite}`));
  }
  return out;
}

async function evalRules(db: D1Database, now: number): Promise<Finding[]> {
  const first = await page(db, "/api/evals", "trig=main");
  const out = evalFindings(first);
  for (const { suite } of (first.suites ?? []) as { suite: string }[]) {
    if (suite !== first.suite) out.push(...evalFindings(await page(db, "/api/evals", `suite=${encodeURIComponent(suite)}&trig=main`)));
  }
  const seen = (
    await db
      .prepare(
        "SELECT s.suite, r.event, r.ref, MAX(r.created_at) AS at FROM eval_results s JOIN eval_runs r ON r.run_id = s.run_id " +
          "WHERE r.conclusion IS NULL OR r.conclusion != 'cancelled' GROUP BY s.suite, r.event, r.ref",
      )
      .all<{ suite: string; event: string; ref: string | null; at: string }>()
  ).results;
  const lastBySuite = new Map<string, string>();
  for (const r of seen) {
    const at = lastBySuite.get(r.suite);
    if (matchesTrigger(r, "main") && (!at || at < r.at)) lastBySuite.set(r.suite, r.at);
  }
  for (const [suite, at] of lastBySuite) {
    const age = (now - Date.parse(at)) / DAY;
    if (age > EVAL_RETIRED_DAYS) continue;
    out.push(...scored("evals.stale", "evals", level(age, TH.evalAgeDays), `${suite}: no result for ${Math.floor(age)} days`, `The last default-branch or release run with results was ${at.slice(0, 10)}.`, `${B}/evals?suite=${encodeURIComponent(suite)}`, `evals.stale:${suite}`));
  }
  const empty = (
    await db
      .prepare("SELECT workflow, event, ref, created_at, conclusion, html_url FROM eval_runs WHERE files = 0 AND created_at >= ? AND (conclusion IS NULL OR conclusion != 'cancelled') ORDER BY created_at")
      .bind(new Date(now - 7 * DAY).toISOString())
      .all<{ workflow: string; event: string; ref: string | null; created_at: string; conclusion: string | null; html_url: string }>()
  ).results.filter((r) => matchesTrigger(r, "main"));
  const byWf = new Map<string, typeof empty>();
  for (const r of empty) (byWf.get(r.workflow) ?? byWf.set(r.workflow, []).get(r.workflow)!).push(r);
  for (const [wf, runs] of byWf) {
    const last = runs.at(-1)!;
    out.push({ rule: "evals.no-results", key: `evals.no-results:${wf}`, page: "evals", severity: "bad", title: `${wf}: ${plural(runs.length, "run")} measured nothing`, detail: `The latest, on ${last.created_at.slice(0, 10)} (${last.ref ?? "no ref"}, ${last.conclusion ?? "no conclusion"}), finished without an eval-results artifact: ${last.html_url}`, href: `${B}/evals` });
  }
  return out;
}

export interface Evaluation {
  findings: Finding[];
  /** Groups whose rules ran; alerts of the others are left as they are. */
  checked: AlertPage[];
  errors: string[];
}

/** Runs every rule group this configuration has. A group that throws is reported in `errors` and left out of `checked`. */
export async function evaluate(env: AlertEnv, now = Date.now()): Promise<Evaluation> {
  const db = env.DB;
  const core = async () => formatPeople((await coreTeam(db, env.MAINTAINER_LOGINS)).people);
  const groups: Record<AlertPage, () => Promise<Finding[]>> = {
    data: () => dataRules(db, now),
    users: async () => usersFindings(await page(db, "/api/downloads"), REGISTRIES.length ? await page(db, "/api/traction") : null, now),
    growth: async () => growthFindings(await page(db, "/api/growth", `core=${encodeURIComponent(await core())}`)),
    developers: async () => developerFindings(await page(db, "/api/momentum", `exclude=&bots=0&core=${encodeURIComponent(await core())}`)),
    ci: () => ciRules(db, now),
    evals: () => evalRules(db, now),
  };
  const out: Evaluation = { findings: [], checked: [], errors: [] };
  for (const g of ALERT_PAGES) {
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
  const on = (rule: string) => RULE_IDS.has(rule) && options.get(rule)?.enabled !== 0;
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
        db
          .prepare(
            "INSERT INTO alerts (key, rule, page, severity, title, detail, href, subject, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
              "ON CONFLICT(key) WHERE resolved_at IS NULL DO UPDATE SET severity = excluded.severity, title = excluded.title, detail = excluded.detail, href = excluded.href, subject = excluded.subject, last_seen = excluded.last_seen",
          )
          .bind(f.key, f.rule, f.page, f.severity, f.title, f.detail, f.href, f.subject ?? null, nowIso, nowIso),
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
    // Close what the rules no longer find where they ran; a rule turned off, or gone from this configuration, closes its alerts too.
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
  if (!/^https:\/\/\S+$/.test(url) || !URL.canParse(url)) throw new Error("ALERT_WEBHOOK_URL must be one valid https:// address. Set it again with `npx wrangler secret put ALERT_WEBHOOK_URL`.");
  const format = env.ALERT_WEBHOOK_FORMAT?.trim();
  if (!FORMATS.includes(format as WebhookFormat)) {
    throw new Error(`ALERT_WEBHOOK_URL is set but ALERT_WEBHOOK_FORMAT is ${format ? `"${format}"` : "not"}; set it to one of ${FORMATS.join(", ")} in wrangler.toml.`);
  }
  const adminUrl = env.ADMIN_URL?.trim().replace(/\/$/, "");
  if (!adminUrl || !/^https:\/\//.test(adminUrl)) {
    throw new Error(`ALERT_WEBHOOK_URL is set but ADMIN_URL is not an https:// address; set ADMIN_URL in wrangler.toml to the dashboard's address (for example https://example.org${B}).`);
  }
  return { url, format: format as WebhookFormat, adminUrl };
}

const PAGE_NAME: Record<AlertPage, string> = { data: "Data", users: "Users", growth: "Growth", developers: "Developers", ci: "CI", evals: "Evals" };

/** The message a webhook receives. Discord caps a message at 2,000 characters, so the list is cut to fit with a count of the rest. */
export function webhookBody(format: WebhookFormat, adminUrl: string, opened: AlertRow[], resolved: AlertRow[]): Record<string, unknown> {
  const head = `${PROJECT.name} dashboard: ${[opened.length ? plural(opened.length, "new red alert") : "", resolved.length ? `${resolved.length} resolved` : ""].filter(Boolean).join(", ")}`;
  const lines = [...opened.map((a) => `🔴 ${PAGE_NAME[a.page]}: ${a.title}. ${a.detail}`), ...resolved.map((a) => `✅ Resolved: ${PAGE_NAME[a.page]}: ${a.title}`)];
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
  const brief = (a: AlertRow) => ({ key: a.key, page: a.page, severity: a.severity, title: a.title, detail: a.detail, url: `${adminUrl}${a.href.startsWith(B) ? a.href.slice(B.length) : a.href}`, first_seen: a.first_seen });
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
  await env.DB.batch([...mark("notified_at", unsent), ...mark("resolve_notified_at", resolved)]);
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

/** Everything the Alerts page and the badge on every page show. */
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
  const { last } = await latestLog(db);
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
    sources: [...last.values()].sort((a, b) => a.source.localeCompare(b.source)),
  };
}

export async function saveRuleOption(db: D1Database, rule: string, enabled: boolean, notifyOn: boolean, by: string, now = new Date()): Promise<void> {
  if (!RULE_IDS.has(rule)) throw new Error(`Unknown alert rule "${rule}". Known: ${[...RULE_IDS].join(", ")}.`);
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
