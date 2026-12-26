# Release posts: Discord and Teams

Every final release gets two drafts, one for the `#announcements` Discord channel and one for
Teams, at the end of Phase 6 of the [`gaia-release`](../SKILL.md) skill. The maintainer posts
both. The readers already use GAIA: tell them what changed, not what GAIA is.

## Pick the highlights

1. **Read the whole release, not only the notes:** `git log v<previous>..v<version>
   --format='%an|%s'`. The notes' order is a starting point, and big fixes are easy to miss there.
2. **Rank by what a user will notice**, most noticed first: something new they can do, a wait or
   freeze that is gone, a wrong or lost answer fixed, a changed default. Group small fixes that
   add up to one benefit ("opens faster, idles at almost no CPU") into one bullet.
3. **Leave out** internal work (CI, tests, refactors), niche setups, and fixes to things few people hit.
4. **Check each claim against its commit or PR body.** Name the real button, command, app or
   number. A speed claim needs a measurement or a stated mechanism; say which screen or platform
   it covers.

## Discord template

Keep it under 2,000 characters, Discord's limit for one message.

````
@gaia **GAIA v<version> Release**

Hi all, `v<version>` is <one clause naming the two biggest changes>. Upgrade in one command:

```
npm install -g @amd-gaia/agent-ui
gaia-ui
```

**What's new in v<version>**
- **<Highlight>** — <the specific change, one or two short sentences>
- **<Highlight>** — <...>
- **Built in <N days>** — <N> PRs merged, <N> of them fixes, and <N> issues closed

**Thank you to our <N> community contributors**
<handle>, <handle>, <every one of them>

Release notes: https://amd-gaia.ai/docs/releases/v<version>
Found a bug? Report it here or create an issue!

<holiday greeting, only when the release lands on one>
````

## Teams template

Same highlights, no Markdown (Teams pastes it as plain text), and room for one or two more.

```
GAIA v<version> is out: <the two biggest changes>

• <Highlight>: <the specific change>
• <Highlight>: <...>
• Built in <N days>: <N> PRs merged, <N> of them fixes, and <N> issues closed

Thank you to our <N> community contributors:
<handle>, <handle>, <every one of them>

Download: https://github.com/amd/gaia/releases/tag/v<version>
Release notes: https://amd-gaia.ai/docs/releases/v<version>

<holiday greeting, only when the release lands on one>
```

## Rules

- **No introductions.** Nothing like "GAIA runs AI agents locally on AMD hardware", no
  explanation of a feature's name, and no standing hardware, beta or safety text. Add such a line
  only when this release changed it (new supported hardware, a changed permission default).
- **Specific beats general.** ❌ "Improved undo support." ✅ "**Undo this turn** and **Review
  changes** restore the exact files, even after a restart."
- **Name every community contributor**, most merged changes first. Never only a count. Take the
  handles from the notes' `## Contributors`, checked against the commit authors; leave out
  maintainers and bots. Write them without `@`, so Discord pings nobody by accident.
- **One bullet on developer velocity, always last.** PRs merged, fixes, issues closed, and the
  days since the previous release. Not a section, and no per-day averages.
- **5–8 bullets for Discord, up to 10 for Teams**, counting the velocity bullet.
- **Say what a changed default means** and where to change it back.
- The `@gaia` mention, the backticked version, the fenced install block and `- **Title** —
  Description` bullets are the house shape. `**What's new…**` has no colon.
- Plain and factual, no emoji. The notes' banned words apply here too (*Notes format* in the skill).

Before showing the drafts, reread them once as a regular user: cut any bullet that wouldn't make
them try something, and check nothing bigger was left out.
