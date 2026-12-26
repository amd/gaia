// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The green and amber cut-offs behind every scored headline number. One table,
 * read by the pages (which colour the cards) and by the alert rules (which
 * report the same numbers when they turn amber or red), so a card and its alert
 * can never disagree. Growth's targets live in `TARGETS` in growthpage.ts.
 */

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

export const TH = {
  // Users
  releaseAgeDays: { good: 35, warn: 60, higher: false },
  rcPerRelease: { good: 3, warn: 6, higher: false },
  packageTrend: { good: 0.9, warn: 0.7 },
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
  pendingWaitShare: { good: 0.1, warn: 0.25, higher: false },
  // CI
  passRate: { good: 0.9, warn: 0.8 },
  workflowsBelow: { good: 0, warn: 3, higher: false },
  flakyShare: { good: 0.02, warn: 0.05, higher: false },
  ciTimeGrowth: { good: 0.1, warn: 0.3, higher: false },
  // Evals
  evalPass: { good: 0.8, warn: 0.6 },
  judgeScore: { good: 8, warn: 6.5 },
  evalInfraShare: { good: 0, warn: 0.2, higher: false },
  /** Days since a suite last produced a result. Scenarios and SWE-bench run on release candidates and weekly; AI PC evals runs every night. */
  evalAgeDays: {
    agent: { good: 8, warn: 15, higher: false },
    swebench: { good: 8, warn: 15, higher: false },
    pcevals: { good: 2, warn: 4, higher: false },
  },
} as const satisfies Record<string, Rule | Record<string, Rule>>;
