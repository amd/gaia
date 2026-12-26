-- Totals only: how many installs were counted, never which one. No row can be
-- traced to an install, a person or an address.
CREATE TABLE usage_counts (
  day     TEXT NOT NULL,     -- the server's UTC date
  period  TEXT NOT NULL,     -- day | week | month: first time counted in this period
  app     TEXT NOT NULL,     -- desktop | terminal
  version TEXT NOT NULL,
  os      TEXT NOT NULL,     -- windows | linux | macos
  age     TEXT NOT NULL,     -- new | month | older
  n       INTEGER NOT NULL,
  PRIMARY KEY (day, period, app, version, os, age)
);
