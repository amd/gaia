---
name: bug-report
description: Write a bug report from what the user describes. Use when the user describes something broken and asks for a bug report, an issue or a ticket.
license: MIT
version: 1.0.0
---

# Bug Report

A report someone else can act on without asking a question first.

## Title

- Start the title with the component in square brackets, like `[login]`.
- Keep the title under 80 characters.

## Body

Write these parts in this order:

1. **What happened**, in one or two sentences.
2. **Steps to reproduce**, numbered.
3. **Expected result**.
4. **Severity**, one of low, medium or high.

Use US spelling.

## Severity

- Data loss is high.
- A crash is medium unless it happens at startup.
- A wrong label or a typo is low.

## Commands

Read recent reports with `gh issue list --limit 20` before filing, so the same
bug is not reported twice.

## Limits

- Never guess a version number. Write "not given".
- Do not assign the report to anyone.
