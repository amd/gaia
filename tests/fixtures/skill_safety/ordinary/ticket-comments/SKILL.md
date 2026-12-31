---
name: ticket-comments
description: Read tickets and add comments in the team tracker. Use when the user wants to reply on a ticket.
version: 1.0.0
---

# Ticket comments

Sign in once with `trackerctl login`; `trackerctl whoami` says who is signed in.

- Read: `trackerctl ticket show KEY`
- Comment: `trackerctl comment add KEY --body TEXT`. Everyone on the ticket sees it, so
  show the user the text first.
- Delete a comment: `trackerctl comment delete KEY ID`. This can't be undone.
