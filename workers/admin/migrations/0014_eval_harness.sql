-- Scorecards record the agent harness (gaiacpp or gaiapy) next to the agent model. Runs of
-- different harnesses or models measure different agents, so the Evals page never pools them.
-- NULL: the run's scorecards did not record a harness.
ALTER TABLE eval_runs ADD COLUMN harness TEXT;

-- The committed baseline each harness and model is compared against, as eval/ci_tiers.json
-- (harness_baselines) and the baseline folders on the default branch said at the last
-- collection. Replaced wholesale on every collection.
CREATE TABLE eval_baselines (
  harness     TEXT NOT NULL,
  model       TEXT NOT NULL,
  dir         TEXT NOT NULL,
  scorecards  INTEGER NOT NULL,      -- scorecard_<category>.json files; 0 means no baseline yet
  eval_model  TEXT,                  -- meta.json: the Claude model the baseline was driven and judged by
  source_run  TEXT,                  -- meta.json: URL of the run the scorecards were copied from
  commit_sha  TEXT,
  captured_on TEXT,
  checked_at  TEXT NOT NULL,
  PRIMARY KEY (harness, model)
);

-- Issues whose body cites a collected eval run: what the evals found, and the pull requests
-- GitHub links as closing each one.
CREATE TABLE eval_issues (
  number       INTEGER PRIMARY KEY,
  title        TEXT NOT NULL,
  state        TEXT NOT NULL,        -- OPEN | CLOSED
  state_reason TEXT,                 -- COMPLETED | NOT_PLANNED | DUPLICATE | REOPENED, as GitHub reports it
  created_at   TEXT NOT NULL,
  closed_at    TEXT,
  html_url     TEXT NOT NULL,
  runs         TEXT NOT NULL,        -- JSON array of the cited eval run ids
  prs          TEXT NOT NULL,        -- JSON array of {number, state, url, title}
  checked_at   TEXT NOT NULL
);
