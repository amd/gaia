/**
 * The green and amber cut-offs behind every scored headline card, and the
 * smallest samples a card is coloured on. One table, sent to the pages (which
 * colour the cards) and read by the alert rules (which report the same numbers
 * when they turn amber or red), so a card and its alert cannot disagree.
 * Growth's targets are TARGETS in config.ts; the rules read those too.
 */

import { TARGETS } from "./config";

export interface Rule {
  good: number;
  warn: number;
  /** False when lower is better. */
  higher?: boolean;
}

export type Level = "" | "good" | "warn" | "bad";

/** 'good' | 'warn' | 'bad', or '' when there is no value. The pages' `level()` is the same function. */
export function level(v: number | null | undefined, rule: Rule): Level {
  if (v == null || Number.isNaN(v)) return "";
  if (rule.higher !== false) return v >= rule.good ? "good" : v >= rule.warn ? "warn" : "bad";
  return v <= rule.good ? "good" : v <= rule.warn ? "warn" : "bad";
}

const RANK: Record<Level, number> = { "": 0, good: 1, warn: 2, bad: 3 };
export const worst = (a: Level, b: Level): Level => (RANK[a] >= RANK[b] ? a : b);

/** A colour needs a minimum sample: one flaky commit or three people is anecdote, not a trend. */
export const MIN = {
  people: 10,
  items: 10,
  commits: 20,
  /** Download trends are coloured only over this many days: in a week, one spike day decides the comparison. */
  trendDays: 28,
  /** A workflow's pass rate counts with this many passed or failed runs. */
  decidedRuns: 5,
  /** The merge pace is compared only when the window before merged this many PRs. */
  pacePrs: 20,
};

export const TH = {
  // Users
  releaseAgeDays: { good: 35, warn: 60, higher: false },
  packageTrend: { good: 1 + TARGETS.downloads.good, warn: 1 + TARGETS.downloads.warn },
  // Developers
  mergedVsOpened: { good: 0.8, warn: 0.6 },
  mergePace: { good: -0.2, warn: -0.4 },
  issuesClosedVsOpened: { good: 0.9, warn: 0.7 },
  backlogGrowth: { good: 0, warn: 0.1, higher: false },
  stalePrShare: { good: 0.1, warn: 0.25, higher: false },
  commitAuthors: { good: 0.75, warn: 0.5 },
  mergeMedianDays: { good: 25 / 24, warn: 3, higher: false },
  mergeP90Days: { good: 3, warn: 161 / 24, higher: false },
  closeMedianDays: { good: 14, warn: 30, higher: false },
  closeP90Days: { good: 90, warn: 180, higher: false },
  // CI
  passRate: { good: 0.9, warn: 0.8 },
  workflowsBelow: { good: 0, warn: 3, higher: false },
  flakyShare: { good: 0.02, warn: 0.05, higher: false },
  ciTimeGrowth: { good: 0.1, warn: 0.3, higher: false },
  // Evals
  evalRegressions: { good: 0, warn: 2, higher: false },
  evalErrorShare: { good: 0, warn: 0.2, higher: false },
  /** Days since a suite's last result on the default branch or a release; for a suite that runs at least weekly. */
  evalAgeDays: { good: 8, warn: 15, higher: false },
} as const satisfies Record<string, Rule>;
