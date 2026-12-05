-- Feedback people send from the GAIA apps (the public intake at amd-gaia.ai/api/feedback),
-- triaged on /admin/feedback. ip_hash is an HMAC of the sender's address, kept only to
-- rate-limit and spot repeats; the address itself is never stored.
CREATE TABLE feedback (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at   TEXT NOT NULL,
  kind         TEXT,
  message      TEXT NOT NULL,
  email        TEXT,
  transcript   TEXT,
  -- The error the user reported and the newest lines of GAIA's logs, redacted on their PC.
  logs         TEXT,
  -- The PC's specs and GAIA's settings, when the user ticked it; redacted on their PC.
  system       TEXT,
  -- When the nightly job deleted the transcript, logs and system details (kept 90 days).
  transcript_removed_at TEXT,
  app_version  TEXT,
  os           TEXT,
  arch         TEXT,
  model        TEXT,
  harness      TEXT,
  surface      TEXT,
  locale       TEXT,
  ip_hash      TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'new',
  note         TEXT,
  issue_url    TEXT,
  updated_at   TEXT,
  updated_by   TEXT
);
CREATE INDEX feedback_created ON feedback (created_at);
CREATE INDEX feedback_sender ON feedback (ip_hash, created_at);
