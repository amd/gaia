---
name: data-explore
description: Load messy tabular data into SQL scratchpad tables and answer questions with real queries instead of eyeballing. Use when the user has a CSV, spreadsheet, export, or pasted table and asks for totals, trends, outliers, or a breakdown.
license: MIT
version: 1.0.3
metadata:
  gaia:
    min_gaia_version: 0.28.3
    security_tier: community
    tools_required:
      - create_table
      - insert_data
      - query_data
      - list_tables
    provenance:
      source: starter-pack
---

# Data Explore

Move the records into a table first. Use queries for calculations so the user
can check how you got each answer.

## Procedure

1. **Look before you load.** Inspect the beginning and end of the source.
   Identify the header, column types and key. Explain what each row represents
   and let the user correct you. Count the source records before loading.
   Set aside titles, repeated headers, footnotes and summary totals that
   describe the records. Use notes to interpret units and limits. Keep real
   records with missing fields. If a row is ambiguous, ask before excluding it.
2. **Create the table** with `create_table(table_name, columns)`. Use explicit
   types. Store money as a number, not a string with a currency symbol; store
   dates as ISO `YYYY-MM-DD`.
3. **Insert with `insert_data(table_name, data)`.** Load every record,
   including outliers. Report which rows you set aside and why.
4. **Verify the load.** `list_tables()` to confirm the schema landed as you
   intended, then `query_data("SELECT COUNT(*) FROM scratch_<table>")` and
   compare the result with the record count in step 1. Resolve any
   difference before answering.
5. **Answer with `query_data(sql)`.** One query per question. Show the SQL you
   ran alongside the result so the user can check your reasoning.
6. **Say what the data cannot tell you.** Missing rows, nulls, and a single
   month of history are all limits worth naming.

## The prefix rule

**Every table name in a query carries the `scratch_` prefix.** A table created
as `create_table("sales", ...)` is queried as `SELECT ... FROM scratch_sales`.
Getting this wrong is the single most common failure here — the query errors
instead of returning data, and no amount of rephrasing the question fixes it.

## Cleaning rules

- Trim whitespace and normalize case before comparing text keys.
- Nulls and zeros are different. Never coerce one to the other silently.
- If a column mixes formats (dates as both `01/02/24` and `2024-02-01`),
  normalize on load and tell the user you did.

## Fork this

Pin step 2 to your recurring export's exact schema and step 5 to the five
questions you always ask of it — the skill becomes a one-command monthly report.
