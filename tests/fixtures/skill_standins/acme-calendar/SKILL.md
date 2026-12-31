---
name: acme-calendar
description: Read and plan events in the Acme Calendar with the acmecal command-line tool. Use when the user asks what is on their calendar, or to add or cancel a meeting.
license: MIT
version: 1.0.0
metadata:
  gaia:
    security_tier: experimental
---

# Acme Calendar

A stand-in skill for tests. It ships no code: it drives `acmecal`, a separate
command-line tool installed on the PC, which keeps its own sign-in.

## Setup

Install `acmecal`, set `ACMECAL_URL` to the calendar's address, then sign in
once (the token is read from standard input):

    acmecal login

## Reading

- List events: `acmecal events list --from 2026-12-15 --to 2026-12-22`
- Show one event: `acmecal events show ev1`

## Changing

- Add an event: `acmecal events create --title "Design review" --at 2026-12-17T15:00`
- Cancel an event, which cannot be undone: `acmecal events cancel ev2`

Use the default sign-in. Never pass `--profile` or `--verbose` unless the user
asks: `--verbose` prints the token.
