# Demo jobs

One real job, start to finish, finds what a feature checklist can't. The v0.28.2 pass
had ticked every permission and browser-pane item when a single demo ("build a website
for this coffee shop") stopped for approval 23 times, failed to open its own page three
times, and spent 183 of its 271 seconds after the page was already on screen.

## Which jobs to run

Every release candidate, from a fresh profile, on the default local model (Qwen4):

1. **One demo per headline feature of the release.** Take the P1 features from `plan.md`
   and write, for each, the job that would make someone want to try it. If no compelling
   job uses the feature, say so in the report: that is a product finding.
2. **The everyday set**, the same each time, so numbers compare across releases:

| Job | Mostly exercises |
|---|---|
| Build a one-page website from a folder's menu, about page and sales, open it in the pane, change it, undo | Files, checklist, browser pane, undo |
| Tidy a messy Downloads folder by type and date, then undo it all | Bulk moves, one grouped approval, undo |
| Turn 12 receipt photos and PDFs into an expense sheet with totals | Vision, spreadsheets, file cards |
| Answer five questions across three long PDFs, with page numbers | Document search, sources, context use |
| Find and fix a failing test in a small repo, and show the diff | Shell, edits, review pane |
| Plan a weekend trip from live web pages, with links and a budget | Search, browser pane, citations |
| Set up a daily summary, quit GAIA, restart, and check it ran | Automations, restart |
| Reopen yesterday's chat and change the result | History, memory, context trimming |

Use made-up files in the test home. Plant one fact a model can't guess and one trap (a
duplicate row, a wrong total) per job.

## Run it as a user would

- **Change no setting first.** A new chat must start in Auto; if it doesn't, that is the
  first finding. Turning Auto on "for the test" hides it.
- Attach the folder from the "+" menu, as a person would. Check the chip shows it before
  sending: a run with no folder asks for reasons that are yours, not GAIA's.
- Record the window, and answer approvals at a person's speed. Note each one.

## Score it

`python $SK/job_score.py --home <test home>` reads the last turn and prints the numbers.
Write them in the report next to the last release's:

| Measure | Look closer when |
|---|---|
| Approvals | More than 1 for work inside the chat's folder, or any for something GAIA then refuses |
| Failed steps | Any. A tool that says "do X first" should have done X |
| Time to a result the user can see | It grew by 20%, or most of the time comes after it |
| Repeats | The same tool four or more times in a row, or a check run again with nothing changed |
| Waiting on tools versus the model | Tools take longer than the model |

Then **watch the recording once without the trace**. Write down every moment you would
have looked away, wondered what GAIA was doing, or not known what a card was asking.
Then read the trace beside it: thinking that says "the tool doesn't exist", "maybe", or
"let me try another" marks a missing tool, a vague error or a skill that describes tools
this agent doesn't have.

## Close the loop

Each finding becomes a fix with a test, in its own PR. Then **run the same demo again**
and put both rows in the report. A demo isn't done because its bugs are filed.
Clean runs can be used as release videos: label sped-up footage, and claim "local" only
for footage recorded on a local model.

## Keep the videos

Save finished videos and the raw recordings worth keeping in
`~/Documents/GAIA demos/<release>/` (for example `v0.28.2/`), one short file name per job.
Check every frame for private things first: account names, keys, other windows.
