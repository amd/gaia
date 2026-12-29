-- Feedback people send from the GAIA apps (the public intake at amd-gaia.ai/api/feedback),
-- triaged on /admin/feedback. Nothing here says who sent it unless they gave an email.
CREATE TABLE feedback (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at   TEXT NOT NULL,
  kind         TEXT,
  message      TEXT NOT NULL,
  -- For a reply, when they gave one; deleted after 90 days.
  email        TEXT,
  transcript   TEXT,
  -- The error the user reported and the newest lines of GAIA's logs, redacted on their PC.
  logs         TEXT,
  -- The PC's specs and GAIA's settings, when the user added them; redacted on their PC.
  system       TEXT,
  -- When the nightly job deleted the email, transcript, logs and system details.
  transcript_removed_at TEXT,
  app_version  TEXT,
  os           TEXT,
  model        TEXT,
  harness      TEXT,
  surface      TEXT,
  status       TEXT NOT NULL DEFAULT 'new',
  note         TEXT,
  issue_url    TEXT,
  updated_at   TEXT,
  updated_by   TEXT
);
CREATE INDEX feedback_created ON feedback (created_at);

-- Rate limits only, counted for a day, gone within two, and never joined to a report: sender is an HMAC of the
-- address under FEEDBACK_SALT. The address itself is never stored.
CREATE TABLE feedback_rate (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  sender       TEXT NOT NULL,
  created_at   TEXT NOT NULL
);
CREATE INDEX feedback_rate_sender ON feedback_rate (sender, created_at);

-- Spots the same submission arriving twice (a retry whose first try landed); kept an hour.
CREATE TABLE feedback_repeat (
  digest       TEXT PRIMARY KEY,
  feedback_id  INTEGER NOT NULL,
  created_at   TEXT NOT NULL
);
