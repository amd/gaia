-- For each snapshot day, how many files of releases older than 14 days gained a
-- download. People fetch 1 to 4% of them a day; a bot walking every release
-- fetches nearly all, and that day's one-per-file downloads are set aside.
CREATE TABLE download_cover (
  day        TEXT PRIMARY KEY,
  old_files  INTEGER NOT NULL,
  old_gained INTEGER NOT NULL
);

-- Finds a file's earlier snapshots: is it new today, or back after a gap?
CREATE INDEX asset_snapshots_file ON asset_snapshots (tag, asset, day);
