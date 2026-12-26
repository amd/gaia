# Admin console — adoption, development, CI and eval health

Plan for [#1821](https://github.com/amd/gaia/issues/1821).

> **Status:** the dashboard on public data is built in
> [`workers/admin`](../../workers/admin/README.md), with alerts across every page.
> Release-quality signals and a weekly digest are next. Installs in use, from people
> who agree to be counted, are shown once that is connected.

## Goal

One private page for maintainers that answers: is GAIA being adopted, is the project
moving, is the build healthy and getting better, and how does the agent score on its
evals, with history, so we see trends rather than snapshots.

## Principles

- **Public data, and only what people agree to.** GitHub releases, Actions, issues, pull requests, commits,
  stargazers and forks; npm and PyPI download counts; eval artifacts from CI. The
  one thing GAIA itself sends is an anonymous count of installs in use, only from people who
  said yes, with no identifier.
- **Keep what GitHub drops.** A nightly snapshot in D1 preserves what GitHub discards or
  never records: eval artifacts (14 days), Actions history (~90 days), and per-day
  download counts (GitHub only reports running totals).
- **Never invent a number.** A missed night is a gap, not a zero; a failing source is
  shown as failing; every headline number links to its definition.
- **Private by default.** Cloudflare Access with an emailed code for an allowlist; the
  Worker verifies Access's signed token and refuses to serve when Access is not
  configured.

## Built

| Page | Answers |
|------|---------|
| Users | Installer downloads without our own workflows, bot sweeps, release candidates and the components GAIA fetches itself: per release by OS and product, over time, and in each release's first week; PyPI and npm; installs in use, once connected |
| Growth | Monthly growth rate of stars and forks, active and new contributors, retention, outside share of merged PRs, bus factor, time to first response on outside issues and PRs, outside concentration, and a contributor funnel, each scored against a target |
| Developers | Issue and PR flow, backlog, time to merge and close (median and P90), pending contributors, commits, lines of code, contributors, stars and forks |
| CI | Run outcomes, unit-test counts, where CI time goes, per-workflow health and runtime |
| Evals | Pass rate per run and tier tied to the commit or release measured, kept apart per harness and agent model; per-category and per-scenario results, regressions, SWE-bench; baseline status per harness and model; eval-found issues and their fixes |

Headline numbers are coloured against thresholds stated in each card (CHAOSS
responsiveness guidance, LinearB cycle-time benchmarks), and any amber or red ones are
listed at the top of the page.

## Next

1. **Review verdicts in first-reply time:** an approval or change request with no
   inline comment does not count as a reply yet; it needs each pull request's reviews.
2. **Release quality:** issues filed within 7 days of a release, regressions per
   release, RC-to-final lead time.
3. **A weekly digest:** alerts are built (an Alerts page, and red ones sent to a chat
   webhook when they open); a weekly summary of what opened and closed is not.
4. **Backups beyond D1's 30-day restore:** a weekly `wrangler d1 export` to R2, since
   much of this history exists nowhere else once GitHub drops it.
5. **Retention, if growth ever needs it:** keep raw CI runs for 1–2 years and only daily
   totals after that. At today's volume the database grows about 450 MB a year against
   a 10 GB limit.
