// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Installs in use, from people who said yes to usage counts. The database belongs
 * to the download server (workers/agent-hub), which adds one to a counter; there is
 * no row per install and no identifier. Read only here. Design: docs/plans/usage-counts.md.
 */

import { shiftDay } from "./downloads";

export interface UsageEnv {
  /** Unset until the counting database exists; the page then says so. */
  USAGE_DB?: D1Database;
}

export interface UsageRow {
  day: string;
  period: string;
  age: string;
  n: number;
}

export interface UsagePeriod {
  start: string;
  active: number;
  /** By how long ago the install was first counted: up to 7 days, 8 to 35 days, longer. */
  new: number;
  month: number;
  older: number;
  /** False while the period is still running, so its bar is still growing. */
  complete: boolean;
}

const monday = (day: string): string => shiftDay(day, -((new Date(`${day}T00:00:00Z`).getUTCDay() + 6) % 7));

/** Each install adds one per period, on its first day in it, so a period's active installs are the sum over its days. */
export function usagePeriods(rows: UsageRow[], period: "day" | "week" | "month", today: string): UsagePeriod[] {
  const startOf = (d: string): string => (period === "day" ? d : period === "week" ? monday(d) : `${d.slice(0, 7)}-01`);
  const by = new Map<string, UsagePeriod>();
  for (const r of rows) {
    if (r.period !== period) continue;
    const start = startOf(r.day);
    const p = by.get(start) ?? by.set(start, { start, active: 0, new: 0, month: 0, older: 0, complete: start !== startOf(today) }).get(start)!;
    p.active += r.n;
    if (r.age === "new" || r.age === "month" || r.age === "older") p[r.age] += r.n;
    else throw new Error(`Unknown install age "${r.age}" in usage_counts: the download server and src/usage.ts disagree.`);
  }
  return [...by.values()].sort((a, b) => a.start.localeCompare(b.start));
}

export async function usagePayload(env: UsageEnv, now: Date = new Date()): Promise<unknown> {
  if (!env.USAGE_DB) return { connected: false };
  const { results } = await env.USAGE_DB.prepare("SELECT day, period, age, SUM(n) AS n FROM usage_counts GROUP BY day, period, age").all<UsageRow>();
  const today = now.toISOString().slice(0, 10);
  return {
    connected: true,
    days: usagePeriods(results, "day", today),
    weeks: usagePeriods(results, "week", today),
    months: usagePeriods(results, "month", today),
  };
}
