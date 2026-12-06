-- feedback_id: a random per-install ID (UUIDv4) the app sends, so reports from one
-- install can be grouped. It is not derived from the PC, the person or their account.
-- key_hash: SHA-256 (hex) of a secret kept only on the user's PC; presenting that secret
-- lets the same install delete its own reports (POST /api/feedback/delete).
ALTER TABLE feedback ADD COLUMN feedback_id TEXT;
ALTER TABLE feedback ADD COLUMN key_hash TEXT;
CREATE INDEX feedback_by_id ON feedback (feedback_id, created_at);

-- Self-delete requests, kept only to rate-limit them per sender (an HMAC of the address).
CREATE TABLE feedback_deletions (
  ip_hash    TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX feedback_deletions_sender ON feedback_deletions (ip_hash, created_at);
