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
  -- When the nightly job deleted the email, transcript, logs, system details and files.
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

-- Screenshots, images and documents the user added, as sent; deleted with the report and after 90 days.
-- One file a row, so each stays under D1's 2 MB row limit.
CREATE TABLE feedback_files (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  feedback_id  INTEGER NOT NULL REFERENCES feedback (id) ON DELETE CASCADE,
  -- As the sender's PC named it; shown as text only.
  name         TEXT NOT NULL,
  -- Read from the content, never from the name: png, jpeg, webp, pdf, docx, pptx, xlsx or text.
  kind         TEXT NOT NULL,
  size         INTEGER NOT NULL,
  data         BLOB NOT NULL
);
CREATE INDEX feedback_files_feedback ON feedback_files (feedback_id);

-- Rate limits only, counted for a day, gone within two, and never joined to a report: sender is an HMAC of the
-- address under FEEDBACK_SALT. The address itself is never stored.
CREATE TABLE feedback_rate (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  sender       TEXT NOT NULL,
  -- Rounded down to 5 minutes, so it never matches a report's own time.
  created_at   TEXT NOT NULL,
  -- Characters and file bytes sent, for the daily limit.
  size         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX feedback_rate_sender ON feedback_rate (sender, created_at);

-- Spots the same submission arriving twice (a retry whose first try landed); kept an hour.
CREATE TABLE feedback_repeat (
  digest       TEXT PRIMARY KEY,
  feedback_id  INTEGER NOT NULL,
  created_at   TEXT NOT NULL
);
