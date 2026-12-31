---
name: acme-tracker
description: Read and update tickets in the Acme Tracker issue tracker. Use when the user mentions a ticket, an issue key like ACME-12, or asks what is open.
license: MIT
version: 1.0.0
metadata:
  gaia:
    security_tier: experimental
    permissions:
      - network:write:127.0.0.1
      - env:read:ACME_TRACKER_URL
      - env:read:ACME_TRACKER_HOME
      - filesystem:read
      - filesystem:write
    requirements:
      python: ">=3.10"
      env_vars:
        - ACME_TRACKER_URL
---

# Acme Tracker

A stand-in skill for tests. It runs its own scripts against the Acme Tracker web
service. Run every script with Python from this skill's folder.

## Setup

Set `ACME_TRACKER_URL` to the tracker's address, then save your API token once:

    python scripts/sign_in.py

It reads the token from standard input and keeps it in
`~/.acme-tracker/token.json` (or `$ACME_TRACKER_HOME/token.json`).

## Reading

- List tickets: `python scripts/list_tickets.py --query open --limit 10`
- Show one ticket and its comments: `python scripts/show_ticket.py ACME-1`
- Show the meeting linked to a ticket: `acmecal events show ev1`

## Changing

- Add a comment: `python scripts/add_comment.py ACME-1 --body "Fixed in the new build"`
- Close a ticket: `python scripts/close_ticket.py ACME-1 --reason "Done"`
- Delete a ticket, which cannot be undone: `python scripts/delete_ticket.py ACME-1`

Every script prints JSON. Report a failure in plain words; never retry a change
on your own.
