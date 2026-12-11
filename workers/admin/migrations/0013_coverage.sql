-- Line coverage per area from main-branch CI runs (the coverage-areas-<lang>
-- artifacts util/coverage_areas.py writes). One row per area per day: the
-- day's latest run. Artifacts expire after 90 days, so these rows are the
-- long-term record.
CREATE TABLE coverage (
  day     TEXT NOT NULL,      -- UTC day the measuring run started
  run_id  INTEGER NOT NULL,   -- GitHub Actions run id
  lang    TEXT NOT NULL,      -- python | go | jest | vitest
  area    TEXT NOT NULL,      -- e.g. src/gaia/agents, tui/other, webui/renderer
  lines   INTEGER NOT NULL,   -- executable lines (statements for Go)
  covered INTEGER NOT NULL,
  PRIMARY KEY (day, lang, area)
);
CREATE INDEX coverage_run ON coverage (run_id);

-- The floor CI holds each area to: tests/coverage-baseline.json on main, as of
-- the last collection. Replaced whole on every collection.
CREATE TABLE coverage_baseline (
  lang    TEXT NOT NULL,
  area    TEXT NOT NULL,
  percent REAL NOT NULL,
  commit_sha TEXT NOT NULL,
  PRIMARY KEY (lang, area)
);
