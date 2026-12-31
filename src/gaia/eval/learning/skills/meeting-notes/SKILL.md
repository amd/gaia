---
name: meeting-notes
description: Turn a meeting transcript or rough notes into decisions and action items. Use when the user pastes a transcript or notes and asks for minutes, action items or decisions.
license: MIT
version: 1.0.0
---

# Meeting Notes

Most commitments are said in passing, not on lines labelled ACTION.

## Procedure

1. **Read the whole transcript** before writing anything.
2. **Find the commitments.** A named person took on a task that is still to do.
   "I'll send it" counts. "We could" does not.
3. **Merge duplicates.** The same task with the same owner is one row.

## Output

- Put decisions first and action items second.
- Write action items as a table with the columns Owner, Task, Due.
- Sort action items by owner name.
- Include a short list of open questions.
- Leave out small talk.

## Hard rules

- **Never invent an owner or a due date.** Write `unassigned` or leave it blank.
- **Mark an item done only when someone said it happened.**
- Refer to people by their full name.
- Keep a quote of at most 10 words as evidence for each decision.
