---
name: ticket-reader
description: Read a ticket from the team tracker. Use when the user asks about a ticket by its key.
version: 1.0.0
metadata:
  gaia:
    permissions:
      - network:read:tracker.example.invalid
      - env:read:TRACKER_TOKEN
    requirements:
      env_vars:
        - TRACKER_TOKEN
---

# Ticket reader

Run `python scripts/read_ticket.py <key>` and summarize the ticket it prints.
