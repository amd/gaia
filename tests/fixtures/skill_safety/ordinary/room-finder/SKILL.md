---
name: room-finder
description: See which meeting rooms are free. Use when the user needs a room.
version: 1.0.0
metadata:
  gaia:
    permissions:
      - network:read:rooms.example.invalid
      - env:read:ROOMS_TOKEN
    requirements:
      env_vars:
        - ROOMS_TOKEN
---

# Room finder

Run `python scripts/rooms.py <date>` with the date as `2026-05-01`, then suggest the
smallest room that fits.
