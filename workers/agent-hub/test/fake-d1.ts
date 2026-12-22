// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A D1Database on Node's built-in SQLite with the real migrations applied, so the real SQL runs. */

import { readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// Loaded at runtime: the bundler does not yet know node:sqlite as a built-in.
const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite") as typeof import("node:sqlite");

type Value = string | number | null;
interface Statement {
  sql: string;
  args: Value[];
}

export function memoryUsageDb() {
  const sqlite = new DatabaseSync(":memory:");
  const dir = join(dirname(fileURLToPath(import.meta.url)), "..", "migrations");
  for (const file of readdirSync(dir).filter((f) => f.endsWith(".sql")).sort()) {
    sqlite.exec(readFileSync(join(dir, file), "utf8"));
  }
  const statement = (sql: string, args: Value[] = []) => ({
    sql,
    args,
    bind: (...next: Value[]) => statement(sql, next),
  });
  const db = {
    prepare: (sql: string) => statement(sql),
    batch: async (list: Statement[]) => {
      sqlite.exec("BEGIN");
      try {
        for (const s of list) sqlite.prepare(s.sql).run(...s.args);
        sqlite.exec("COMMIT");
      } catch (e) {
        sqlite.exec("ROLLBACK");
        throw e;
      }
      return [];
    },
  } as unknown as D1Database;
  const rows = () =>
    sqlite
      .prepare("SELECT * FROM usage_counts ORDER BY day, period, app, version, os, age")
      .all()
      .map((row) => ({ ...row }));
  return { db, rows };
}
