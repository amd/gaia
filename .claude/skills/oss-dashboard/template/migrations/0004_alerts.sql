-- Alerts: what needs attention across every page, with its history and options.

-- One row per condition that fired. `key` names the condition and what it is
-- about ("ci.pass-rate", "collect.failed:evals"); it stays one row while the
-- condition holds and is closed when a later check no longer finds it.
CREATE TABLE alerts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  key         TEXT NOT NULL,
  rule        TEXT NOT NULL,
  page        TEXT NOT NULL,          -- users | growth | developers | ci | evals | data
  severity    TEXT NOT NULL,          -- bad | warn
  title       TEXT NOT NULL,
  detail      TEXT NOT NULL,
  href        TEXT NOT NULL,
  subject     TEXT,                   -- the run it describes; a newer one sends the alert again
  first_seen  TEXT NOT NULL,
  last_seen   TEXT NOT NULL,
  resolved_at TEXT,
  notified_at TEXT,                   -- when its opening was sent to the webhook
  resolve_notified_at TEXT            -- when its resolution was sent; only alerts whose opening was sent get one
);
CREATE UNIQUE INDEX alerts_open ON alerts (key) WHERE resolved_at IS NULL;
CREATE INDEX alerts_resolved ON alerts (resolved_at);

-- Per-rule options set from the Alerts page. A rule with no row is on.
CREATE TABLE alert_rules (
  rule       TEXT PRIMARY KEY,
  enabled    INTEGER NOT NULL,
  notify     INTEGER NOT NULL,
  updated_at TEXT NOT NULL,
  updated_by TEXT NOT NULL
);

-- One alert silenced until a time; it stays listed, marked muted, and is not sent.
CREATE TABLE alert_mutes (
  key        TEXT PRIMARY KEY,
  until      TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  updated_by TEXT NOT NULL
);

-- Each check of the rules, so a check that stopped running is itself visible.
CREATE TABLE alert_checks (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  finished_at TEXT NOT NULL,
  ok          INTEGER NOT NULL,
  detail      TEXT NOT NULL
);
