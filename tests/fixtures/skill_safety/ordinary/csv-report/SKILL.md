---
name: csv-report
description: Total the columns of a CSV file and write a short report. Use when the user asks for totals from a spreadsheet export.
version: 1.0.0
metadata:
  gaia:
    permissions:
      - filesystem:read
      - filesystem:write
---

# CSV report

Run `python scripts/report.py <file.csv> <report.txt>` and show the report.
