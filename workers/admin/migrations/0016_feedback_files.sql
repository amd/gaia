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

-- For the daily limits, rounded up to 100 KB as created_at is rounded down to 5 minutes. A rate row holds no
-- report id. Earlier submissions did not record their size; keep their counts until they expire.
ALTER TABLE feedback_rate ADD COLUMN size INTEGER NOT NULL DEFAULT 0;
