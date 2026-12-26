# Usage counts: how many installs are active, without tracking anyone

Plan for [#1820](https://github.com/amd/gaia/issues/1820), following the privacy rules
in [#890](https://github.com/amd/gaia/issues/890).

> **Status:** built in the desktop app and the
> [download server](../../workers/agent-hub/README.md#usage-counts). Nothing is counted
> until the server's database is set up. For users: the
> [Privacy page](../guides/privacy.mdx).

## Why

Download counts say how often GAIA was fetched, not whether anyone kept it. Three
questions stay open: how many installs are active, how many are new, and how many are
still used after a month.

## What it does

An install whose user said yes sends one message on days it is used:

```json
{"v": 1, "app": "desktop", "version": "0.28.2", "os": "windows", "first": ["day", "week", "month"], "age": "new"}
```

The idea is Fedora's "countme". The install remembers when it was last counted and says
only "this is my first count this day, week or month". The server adds one to a total for
each. Those totals are the daily, weekly and monthly active installs, and no ID was
needed to get them.

- **`first`** uses the UTC day, the week from Monday and the calendar month.
- **`age`** is `new` on days 1–7 since the first count, `month` on days 8–35, then
  `older`. An `older` or `month` install that is still counted is one that stayed.
- **The server stores** one row per day, period, app, version, system and age, with a
  number. The day is the server's own date.

## Rules

1. **Off until someone says yes.** The app asks once, after setup, with two equal
   buttons. The question is saved as a no before it shows, so closing it, quitting or a
   crash all mean no.
2. **Everything sent is shown.** Settings lists each key and shows the last message
   exactly as sent. A test fails if the message, the list in the app, the Privacy page
   and the server's accepted keys differ.
3. **Nothing about the person.** No ID, content, model, provider, hardware or country.
4. **No third party.** GAIA's own server and database, no analytics kit. A test scans the
   source for one.
5. **It can't get in the way.** It runs in the background with a short timeout. A failed
   send is dropped and tried again the next day.
6. **Never from a source checkout, a wheel built by hand, CI or a test run.** `DO_NOT_TRACK` and `GAIA_NO_USAGE_COUNTS` stop it too.
7. **The public server can't reach private data.** Its database is separate from the
   admin dashboard's.

## What we rejected

| Option | Why not |
|--------|---------|
| A random ID per install | It counts more exactly, but it ties a year of activity to one PC. A random ID is still an ID |
| PostHog or another analytics service | A third party would see every user's address, and its kit can collect more than we disclose |
| An event per action | It says what people do, not how many there are, and we asked only the second question |
| Models, providers or hardware | Useful for planning, but a rare combination points to one person |
| On by default, with an opt-out | GAIA promises that nothing leaves the PC unasked. More numbers aren't worth breaking that |
| Country, worked out from the address | It needs the address to be read for something other than stopping floods |

## Limits

- **The numbers are a floor.** Only people who say yes are counted, and we don't know what
  share that is. Read the trend, not the total.
- **Counts can be faked.** Anyone can send the message. A limit per address slows a flood,
  but a determined person can inflate the totals.
- **A test installer looks like a real one.** A packaged app can't tell that it was built
  from a branch, so a tester who says yes is counted under that version.
- **Small errors stay.** If the reply is lost after the server counted, the install counts
  again the next day. Turning the setting off and on starts over as `new`. Two copies of
  the app checking at the same moment can count twice, and a clock set back counts too few.
- **One install isn't one person.** Someone with two PCs counts twice, and a shared PC
  counts once for each account that said yes.
- **Retention is approximate.** `age` compares groups; it can't follow one install.

## Next

- Show the totals in the [admin console](admin-console.md).
- Send from the terminal app (`"app": "terminal"`), which must ask first too.
