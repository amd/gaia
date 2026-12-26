// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Separates people's downloads from automation. GitHub names no client, so what
 * is removed is what can be recognised: our own workflows, whose files and runs
 * are known, and days when nearly every old file was fetched at once.
 */

import { classifyAsset, isMainOrRcTag, isRcTag } from "./classify";

/** `app` is the traction number: installers of final releases, less automation. The rest is what it leaves out. */
export type Source = "app" | "component" | "rc" | "ci" | "sweep";
export const DOWNLOAD_SOURCES: Source[] = ["app", "component", "rc", "ci", "sweep"];

/** The workflow that installs published releases, on pull requests and on each release tag. */
export const JOURNEYS_WORKFLOW = "Installer journeys (headless)";

/**
 * The releases that workflow has installed on every pull request, oldest first
 * (tests/fixtures/github/releases.json). Add an entry when the fixture moves and
 * keep the old ones: past days still need them.
 */
export const CI_FIXTURES = [
  {
    since: "2026-11-19T08:18:00Z",
    tag: "v0.26.1-rc2",
    /** The final release the upgrade journeys start from, and the files they fetch. */
    previousTag: "v0.26.0",
    previousAssets: ["gaia-0.26.0-win-x64-setup.exe", "gaia_0.26.0_amd64.deb"],
    /** From here a newer final release is out, so these files are all ours; before, only one per run is. */
    previousSuperseded: "2026-11-29T12:52:00Z",
  },
];

/** How often one full run downloads each file of the release it tests (its matrix rows). */
const JOURNEY_FILES: [RegExp, number][] = [
  [/^gaia-\d.*-win-x64-setup\.exe$/, 4],
  [/^gaia_\d.*_amd64\.deb$/, 3],
  [/^gaia-cli-linux-amd64$/, 3],
  [/^gaia-agent-ui-.*\.(AppImage|deb)$/, 2],
  [/^gaia-agent-ui-.*(-setup\.exe|\.dmg)$/, 1],
  [/^gaia-\d.*\.(pkg|rpm)$/, 1],
  [/^gaia-cli-(windows-amd64\.exe|darwin-(amd64|arm64))$/, 1],
];
/** And of the final release before it, for the upgrade rows. */
const JOURNEY_PREVIOUS_FILES: [RegExp, number][] = [
  [/^gaia-\d.*-win-x64-setup\.exe$/, 1],
  [/^gaia_\d.*_amd64\.deb$/, 1],
];

/** A file counts as old, and so rarely downloaded, this long after its release. */
export const OLD_FILE_DAYS = 14;
/** Share of old files gaining a download that marks a sweep. A normal day is under 5%. */
export const SWEEP_SHARE = 0.5;
/** Too few old files to tell a sweep from chance. */
const SWEEP_MIN_FILES = 100;

export interface CoverRow {
  day: string;
  old_files: number;
  old_gained: number;
}

export function sweepDays(rows: CoverRow[]): Set<string> {
  return new Set(rows.filter((r) => r.old_files >= SWEEP_MIN_FILES && r.old_gained / r.old_files > SWEEP_SHARE).map((r) => r.day));
}

const DAY_MS = 86_400_000;
export const shiftDay = (day: string, n: number): string => new Date(Date.parse(day) + n * DAY_MS).toISOString().slice(0, 10);
/** The snapshot whose count first includes a moment: snapshots run at 03:17 UTC. */
const countedOn = (ms: number): string => shiftDay(new Date(ms - (3 * 60 + 17) * 60_000).toISOString().slice(0, 10), 1);

const version = (tag: string): number[] => (tag.match(/\d+/g) ?? []).map(Number);
const older = (a: string, b: string): boolean => {
  const [x, y] = [version(a), version(b)];
  for (let i = 0; i < 3; i++) if ((x[i] ?? 0) !== (y[i] ?? 0)) return (x[i] ?? 0) < (y[i] ?? 0);
  return false;
};

/** A final release sorts after its own candidates. */
const rcNumber = (tag: string): number => (isRcTag(tag) ? (version(tag)[3] ?? 0) : Infinity);

export interface JourneyRun {
  event: string;
  branch: string | null;
  created_at: string;
  duration_s: number | null;
}

export interface Automation {
  sweeps: Set<string>;
  /** Runs per "day tag", split by whether the tag was under test or upgraded from. */
  tested: Map<string, number>;
  upgradedFrom: Map<string, number>;
}
export const NO_AUTOMATION: Automation = { sweeps: new Set(), tested: new Map(), upgradedFrom: new Map() };

/**
 * `runs`: finished runs of the journeys workflow. A tag run tests its own tag. A
 * pull-request run tested the newest version published at the time, until
 * CI_FIXTURES replaced that.
 */
export function automation(cover: CoverRow[], runs: JourneyRun[], releases: { tag: string; published_at: string }[]): Automation {
  const versions = releases.filter((r) => isMainOrRcTag(r.tag)).sort((a, b) => (older(a.tag, b.tag) ? -1 : older(b.tag, a.tag) ? 1 : rcNumber(a.tag) < rcNumber(b.tag) ? -1 : 1));
  const finals = versions.map((r) => r.tag).filter((t) => !isRcTag(t));
  const tested = new Map<string, number>();
  const upgradedFrom = new Map<string, number>();
  const add = (m: Map<string, number>, key: string) => m.set(key, (m.get(key) ?? 0) + 1);
  for (const r of runs) {
    const tag = r.event === "pull_request" ? (CI_FIXTURES.filter((x) => x.since <= r.created_at).at(-1)?.tag ?? versions.filter((v) => v.published_at < r.created_at).at(-1)?.tag) : r.branch;
    if (!tag || !isMainOrRcTag(tag)) continue;
    // It first waits for the release's files, so its downloads fall at its end.
    const day = countedOn(Date.parse(r.created_at) + (r.duration_s ?? 0) * 1000);
    add(tested, `${day} ${tag}`);
    const previous = finals.filter((t) => older(t, tag)).at(-1);
    if (previous) add(upgradedFrom, `${day} ${previous}`);
  }
  return { sweeps: sweepDays(cover), tested, upgradedFrom };
}

const perRun = (files: [RegExp, number][], asset: string): number => files.find(([re]) => re.test(asset))?.[1] ?? 0;

const isFixture = (day: string, tag: string, asset: string): boolean =>
  CI_FIXTURES.some(
    (x) =>
      (tag === x.tag && day >= countedOn(Date.parse(x.since))) ||
      (tag === x.previousTag && x.previousAssets.includes(asset) && day >= countedOn(Date.parse(x.previousSuperseded))),
  );

/** One install file's gain on one day, split by source; the parts add up to `gain`. */
export function splitGain(day: string, tag: string, asset: string, gain: number, auto: Automation): Record<Source, number> {
  const out: Record<Source, number> = { app: 0, component: 0, rc: 0, ci: 0, sweep: auto.sweeps.has(day) ? Math.min(gain, 1) : 0 };
  let left = gain - out.sweep;
  const runs = (auto.tested.get(`${day} ${tag}`) ?? 0) * perRun(JOURNEY_FILES, asset) + (auto.upgradedFrom.get(`${day} ${tag}`) ?? 0) * perRun(JOURNEY_PREVIOUS_FILES, asset);
  out.ci = isFixture(day, tag, asset) ? left : Math.min(left, runs);
  left -= out.ci;
  // Agent programs are fetched by GAIA itself in setup and updates (and by CI running GAIA), so
  // one install would count twice; other packages' tags are not the app either.
  const kind: Source = isRcTag(tag) ? "rc" : !isMainOrRcTag(tag) || classifyAsset(asset).product === "Agents" ? "component" : "app";
  out[kind] = left;
  return out;
}

/** A file whose running total changed between two consecutive snapshots. */
export interface GainRow {
  day: string;
  tag: string;
  asset: string;
  gain: number;
}

export interface DailyPoint {
  day: string;
  /** Installer downloads with automation removed. */
  install: number;
  /** Every install file, split by source: what `install` left out. */
  sources: Record<Source, number>;
  meta: number;
}

const noSources = (): Record<Source, number> => ({ app: 0, component: 0, rc: 0, ci: 0, sweep: 0 });

/**
 * Downloads per day. Only days whose previous day also has a snapshot count: a
 * missed night is a gap, never a zero or a double day. A fall (a deleted file)
 * is reported instead of being netted off.
 */
export function dailyDownloads(
  gains: GainRow[],
  snapshotDays: string[],
  auto: Automation = NO_AUTOMATION,
  deletedDays: string[] = [],
): { points: DailyPoint[]; negativeDays: string[] } {
  const have = new Set(snapshotDays);
  const by = new Map<string, DailyPoint>();
  for (const day of [...have].sort()) if (have.has(shiftDay(day, -1))) by.set(day, { day, install: 0, sources: noSources(), meta: 0 });
  const negative = new Set(deletedDays.filter((d) => by.has(d)));
  for (const g of gains) {
    const p = by.get(g.day);
    if (!p) continue;
    if (g.gain < 0) negative.add(g.day);
    else if (classifyAsset(g.asset).kind === "meta") p.meta += g.gain;
    else for (const [k, n] of Object.entries(splitGain(g.day, g.tag, g.asset, g.gain, auto))) p.sources[k as Source] += n;
  }
  for (const p of by.values()) p.install = p.sources.app;
  return { points: [...by.values()], negativeDays: [...negative].sort() };
}

/** Downloads by our workflows and sweeps so far, per "tag\0asset", to take off running totals. */
export function automatedTotals(gains: GainRow[], auto: Automation): Map<string, number> {
  const out = new Map<string, number>();
  for (const g of gains) {
    if (g.gain <= 0) continue;
    const s = splitGain(g.day, g.tag, g.asset, g.gain, auto);
    if (s.ci + s.sweep) out.set(`${g.tag}\u0000${g.asset}`, (out.get(`${g.tag}\u0000${g.asset}`) ?? 0) + s.ci + s.sweep);
  }
  return out;
}

export interface FirstWeek {
  tag: string;
  publishedAt: string;
  installs: number;
  /** Nightly counts so far; 7 when the week is over. */
  days: number;
}

/**
 * Installer downloads in each final release's first seven nightly counts, so
 * releases of different ages compare. Left out: a release from before daily
 * snapshots, and one with a missed night in its first week.
 */
export function firstWeeks(releases: { tag: string; published_at: string }[], gains: GainRow[], snapshotDays: string[], auto: Automation): FirstWeek[] {
  const have = new Set(snapshotDays);
  const last = [...have].sort().at(-1) ?? "";
  const installs = new Map<string, number>();
  for (const g of gains) {
    if (g.gain <= 0 || classifyAsset(g.asset).kind === "meta") continue;
    const key = `${g.day} ${g.tag}`;
    installs.set(key, (installs.get(key) ?? 0) + splitGain(g.day, g.tag, g.asset, g.gain, auto).app);
  }
  const out: FirstWeek[] = [];
  for (const r of releases) {
    if (!isMainOrRcTag(r.tag) || isRcTag(r.tag)) continue;
    const first = countedOn(Date.parse(r.published_at));
    const week = Array.from({ length: 7 }, (_, i) => shiftDay(first, i)).filter((d) => d <= last);
    if (!week.length || !have.has(shiftDay(first, -1)) || week.some((d) => !have.has(d))) continue;
    out.push({ tag: r.tag, publishedAt: r.published_at, installs: week.reduce((n, d) => n + (installs.get(`${d} ${r.tag}`) ?? 0), 0), days: week.length });
  }
  return out.sort((a, b) => a.publishedAt.localeCompare(b.publishedAt));
}

// ── Reading the snapshots ───────────────────────────────────────────────────

/**
 * Only the files whose count changed, so a year of history stays small. A file
 * missing the day before counts from zero only when it is new; one that came
 * back after a gap has no known gain.
 */
export async function readGains(db: D1Database, since: string): Promise<GainRow[]> {
  const r = await db
    .prepare(
      `SELECT c.day, c.tag, c.asset, c.downloads - COALESCE(p.downloads, 0) AS gain
       FROM asset_snapshots c
       LEFT JOIN asset_snapshots p ON p.day = date(c.day, '-1 day') AND p.tag = c.tag AND p.asset = c.asset
       WHERE c.day >= ? AND c.downloads != COALESCE(p.downloads, 0)
         AND EXISTS (SELECT 1 FROM asset_snapshots q WHERE q.day = date(c.day, '-1 day'))
         AND (p.day IS NOT NULL OR NOT EXISTS (SELECT 1 FROM asset_snapshots e WHERE e.tag = c.tag AND e.asset = c.asset AND e.day < c.day))`,
    )
    .bind(since)
    .all<GainRow>();
  return r.results;
}

export async function readDeletedDays(db: D1Database, since: string): Promise<string[]> {
  const r = await db
    .prepare(
      `SELECT DISTINCT date(p.day, '+1 day') AS day FROM asset_snapshots p
       LEFT JOIN asset_snapshots c ON c.day = date(p.day, '+1 day') AND c.tag = p.tag AND c.asset = p.asset
       WHERE p.day >= ? AND c.day IS NULL AND EXISTS (SELECT 1 FROM asset_snapshots q WHERE q.day = date(p.day, '+1 day'))`,
    )
    .bind(shiftDay(since, -1))
    .all<{ day: string }>();
  return r.results.map((x) => x.day);
}

export async function readAutomation(db: D1Database): Promise<Automation> {
  const cover = await db.prepare("SELECT day, old_files, old_gained FROM download_cover").all<CoverRow>();
  const runs = await db
    .prepare("SELECT event, branch, created_at, duration_s FROM workflow_runs WHERE workflow = ? AND event IN ('push', 'pull_request') AND conclusion IN ('success', 'failure')")
    .bind(JOURNEYS_WORKFLOW)
    .all<JourneyRun>();
  const releases = await db.prepare("SELECT tag, published_at FROM releases").all<{ tag: string; published_at: string }>();
  return automation(cover.results, runs.results, releases.results);
}

/** Fills in download_cover for every snapshot day that lacks it, past days included. */
export async function fillCover(db: D1Database): Promise<void> {
  await db
    .prepare(
      `INSERT INTO download_cover (day, old_files, old_gained)
       SELECT c.day, COUNT(*), SUM(c.downloads > p.downloads)
       FROM asset_snapshots c
       JOIN releases r ON r.tag = c.tag
       JOIN asset_snapshots p ON p.day = date(c.day, '-1 day') AND p.tag = c.tag AND p.asset = c.asset
       WHERE c.day NOT IN (SELECT day FROM download_cover) AND julianday(c.day) - julianday(substr(r.published_at, 1, 10)) > ${OLD_FILE_DAYS}
       GROUP BY c.day`,
    )
    .run();
}
