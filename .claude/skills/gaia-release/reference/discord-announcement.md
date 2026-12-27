# Release announcement: Discord and Teams

The post the maintainer makes at the end of Phase 6 of the [`gaia-release`](../SKILL.md)
skill. This is the v0.28.1 shape, the one that was actually posted.

The Discord and Teams versions carry **the same words**. Only the formatting differs.

## Discord template

````
<@&1408086489832751214> **GAIA v<version> Release**

<the paragraph `python util/release_stats.py v<previous> v<version> --opening` prints>

- **<Highlight, 2–5 words>** — <one plain sentence on what the user gets, with a measured number where one exists.>
- **<Highlight>** — <...>

Thank you to our community contributors: <login> (<N> PRs), <login> (<N>), <login>, <login> and <login>.

Release notes: https://amd-gaia.ai/docs/releases/v<version>
````

## Teams version

The same text with the Discord marks taken out: no role mention, no `**`, and `•` in place of
`- `. Teams often shows pasted marks as plain characters.

## Rules

- **`<@&1408086489832751214>` is the `@gaia` role.** Written as `@gaia`, a pasted message
  notifies nobody.
- **The opening paragraph comes from the tool, not from memory.** Spell out a number of days
  under ten.
- **About six highlights**, copied word for word from the notes' `## Summary`, most important
  first. A highlight can join two related changes. Leave out what most people won't notice.
- **Numbers are measured, before and after**, with the hardware and model where they matter.
  Say "experimental" where the app does.
- **Thank everyone outside the team who has a PR in the release**, by GitHub login, most PRs
  first. Give the count for two or more, and write "PRs" only on the first.
  `python util/release_stats.py v<previous> v<version>` lists names and counts; the notes'
  `## Contributors` has the logins. No `@`: it could notify a stranger with the same name.
- **Keep the Discord version under 2,000 characters**, or Discord refuses it.
- **No fixed sentences about how GAIA behaves.** The old line "only after you approve each
  action" stopped being true when Auto became the default.

## Example

```
<@&1408086489832751214> **GAIA v0.28.1 Release**

470 PRs merged in nine days: 319 bug fixes, 42 new features and 9 speed-ups, closing 218 issues, across 16 release candidates. 95 of those PRs came from 11 community contributors.

- **Fast and light is the default agent** — quicker and lighter, now creates images, reads Excel and PowerPoint files, and summarizes long chats instead of dropping older turns.
- **Faster and lighter** — long chats open 3.5x faster (3.3 s to 0.9 s), replies stream at more than twice the frame rate, and attached documents use a third of the memory.
- **Steadier chats** — a message sent right after Stop is answered, and a model restart no longer loses your message.

Thank you to our community contributors: bniladridas (49 PRs), tylerbea (26), rapuckett, fl0rianr, theonlychant, joshuaraja1, inaki321, eshitakundu, KrBeTect2025, lumpenop and akshat-lakhera.

Release notes: https://amd-gaia.ai/docs/releases/v0.28.1
```
