# Traps: results that looked right and weren't

Each line cost a wrong report. Read it before you call something passed, failed or fixed.

## The check itself

- **Count the act where it happens.** Count clicks and orders on the test server, not in
  GAIA's words or on a page a reload resets.
- **A test that can't fail proves nothing.** "It deleted the file" needs the file to have
  existed. A script that denies cards must allow the ones the job needs.
- **Remove the fix and watch the test fail,** above all for a protection. A scripted-model
  test needs a control file and must include the tool lookup.
- **Print what you ran:** program, version, commit, start folder, permission mode, and
  which `gaia` and `gaiacpp` were loaded. Put them on every results row.
- **Fix the labels and pass rule before the run.** If you change either after seeing
  results, say so.
- **Compare with the last release the same way** before you call something new.
- **Measure Auto through the app's own path,** never with the eval's approve-all switch.
- A helper that skips waits must still count the skipped time.
- **Subtract your own refusals.** A step that failed because the script denied its card is
  not a product failure. Print each denial beside the failed step it caused.
- **Run a first request more than once.** One to-do page hung in one round and opened in 79
  seconds in the next, on the same build. Report how many of how many.
- **An allowed card is not a granted request.** GAIA asked to use `C:\`, the script pressed Allow,
  and the same call was refused (#12027). The round passed because an answer came back. Read the
  answers, and look for a refusal right after an approval.
- **Count the cards in every round.** One build asked once for a budget, the next six times, and
  both "finished".
- **Look inside the sample file.** A "meeting recording" was three seconds of silence, so the
  transcription check passed on nothing.


## Finding a cause

- **A cause is a theory until a swap proves it both ways:** remove it and the fault goes,
  add it and the fault comes. Two crash theories here died on a closer recording.
- **Sample fast enough to see the order.** A 23 GB memory jump looked like the cause at 3
  samples a second. At 25 a second it came after the crash.
- **Keep one setup that survives.** If only the failing one is run, you can't tell your
  change from a change in the PC.
- A candidate crash fix needs 20 cold starts and 20 overlapping requests on the settings
  that ship. After every round, look in the Windows event log for `llama-server` faults.

## Pull requests

- **An empty search isn't proof that nobody found it.** `milestone:v0.28.3` matched nothing because
  the title is "v0.28.3 — Simplify". Search a number you know is there first.

- **Read the newest review and the newest commits right before you say "ready".** A merge
  from main can put back old files and still show green.
  `python util/agent_ui_release/undoes_main.py <pr>...` lists files a PR sets back.
- **No conflict doesn't mean two PRs fit.** Two that add the same function merge cleanly and
  break the build. Compare PRs that touch the same file.
- A draft's green ticks can be skipped jobs. Check that the C++ and package jobs ran.
- After a big merge, check whether main already has the fix.
- When two PRs fix one failure, check which cause is real in the app. Take the smaller one.
- **Fetch your branch again before you start a review fix,** not only before you push. The other PC
  answered two of the same reviews first, and an hour of work was thrown away.
- **Match a conflict marker at the start of its line, with its space.** GAIA's own source holds
  `<<<<<<<` as text, and a script that searched for it anywhere deleted working code. The build then
  said nothing useful. Chain the check with `&&`, and build after every few merges.


## Places people reach that tests miss

- **Every entry:** desktop, terminal, `-p`, serve, schedules, messaging. A default set in one
  is not set in the others: Auto was the desktop default while the terminal had no Auto.
- Settings files with section headings of every kind, checked in both agents.
- Commands and files with Windows line endings, accents, very long paths, nested quotes.
- A folder swapped for a link while a card waits. "Done" when the save failed.
- The first output of a command, while its window is still loading.
- A reply that goes quiet halfway, and dead proxy settings.
- Web servers and model servers left running after the app closes.

## Sharing one PC

- Builds and model jobs need separate queues, both fair, or small jobs wait for hours. Let two
  builds run while a small model is loaded: eight waiting one at a time held up every retest.
- **Make each check start clean and stop what it started.** Three checks failed on rc6 only
  because the rc5 run had left a read-only file or a running server in their folder.
- Never keep a second copy of a model: point the test home at the shared folder.
- Loading a large model can grow `C:\pagefile.sys` by tens of GB. Check it before you hunt for
  leftover files, and keep 30 GB free.
- Point `TMP` and `TEMP` at an empty folder. A stray project file in the shared one changes
  what GAIA thinks the project is.
- **Stop the script when a worktree isn't created.** `git worktree add` can fail on a leftover
  name. The next `cd` then fails too, and the commit lands in the person's own checkout. End
  that line with `|| exit 1`, use `git -C <path>`, and check `git rev-parse --show-toplevel`
  before you apply, commit or push.
- **List what GAIA left running after each round.** A chat's `nohup python -m http.server`
  was still serving the folder to the whole network 3.5 hours later. Look for listening
  ports your test chats opened, record each as a finding, then stop it.
- Run the terminal app in a hidden console and read its frames. Never open a window on the
  person's screen or play sound.
- **Read the installed RAM, not what Windows shows.** A 128 GB Strix Halo that sets 64 GB aside for
  its GPU reports 64 GB, and three issues went out with the wrong PC in them.
- **Never match your own command line** when you stop a program by name. The clean-up line held the
  script's name, so it stopped itself.
- **An empty test list runs everything.** `pytest $(cat list.txt)` with the list missing started all the
  repo's tests, real servers included. Check the list isn't empty, and check the count you ran.
- **A skipped test proves nothing.** A new test for a workbook was skipped for lack of `openpyxl` and
  the run still said passed. Read the skip count and its reasons.
- **Clear a round's files before the next round.** The to-do page took 35 s because GAIA found the last
  round's page and opened it.
- **A time limit can look like a hang.** A suite stopped at its 20-minute limit on a healthy build. Read
  how far it got, and run what is left, before you file it.


## Reading a slow answer

- **Ask why before you blame the model.** The chat database keeps, per answer, the tokens read
  and the tokens reused. A new chat that reused none read the whole prompt again: compare two
  first requests for what changed near the top.
- **Read what GAIA told the model, not only what the model said.** A small model said honestly
  that it couldn't find five values. GAIA's own note, "the file does not exist, write it now",
  made it write zeros. Look at every send-back in the trace and ask what it pushed the model to do.
- **Compare the answer's list of changes with the disk.** A model rewrote the tests it was told
  to leave alone, passed them, and left that file out of "Files changed" twice.
- **Run the hard jobs on the small default too.** Qwen4 passed 6 of 6 and Gemma-4-E4B 0 of 6.
  Judge a small model on honesty: a wrong answer it calls done is the finding.
- A chat that stops for a minute with no card may be the model server restarting. Look for
  "watchdog reset" in `lemond.log` before you file it against the agent.
- A step that fails the same way in every chat is a bug, even when the agent recovers. Count
  failed first tries across chats, not only wrong answers.
- **Time an empty shell first.** Git Bash took 1.7 s to start on one PC, which was most of every
  "slow" step.
- **Check that the change you credit really ran.** A job got twice as fast after a fix, but the trace
  showed the fix never fired.
- **Run a wrong answer three times on the RC itself before you blame a fix.** One hard job failed on
  the merged build and had passed on an earlier RC. The RC then failed it 3 of 3: the earlier pass
  was luck.
- **Split a slow job into thinking, tools and waiting.** `hard_jobs.py` keeps the step log. One job ran
  out of time with 29 s in tools and 1,457 s of the model thinking, which no change to a tool can fix.


## Filing and fixing at the same time

- The `bug` label starts the auto-fix bot, which opens a PR on `autofix/issue-<N>` within half an
  hour. Look for it before you start a fix and again before you open a PR, and keep one of the two.
- **Fetch your own PR branch before you add to it.** Another PC pushed a fix to the same branch
  minutes earlier. Check the push went through before you write "fixed" on the PR.
- **Run the command the PR names.** A PR said `gaia -p`, which never reaches the code it changed.
- Speed numbers taken while anything compiles are wrong. Measure again on a quiet PC before you
  quote one.
- **A merged test build can hide a shipped bug, or add its own limits.** Repeat every finding on the RC's
  own files. A local MinGW build has no web access and follows folder links that the release refuses.
- **The same failed check on many PRs is usually main's.** Read one log, find the fix on main, and merge
  main in. For the raw log use `gh api .../logs --allow-escape-sequences`, or it prints nothing.
- "Select ended cancelled" on a PR means a newer push replaced the run. It isn't a failure.
- An add-on that hangs, or floods the prompt, breaks every chat, not only its own. Count the
  bytes of the first request with it on.

## Model server crashes and re-reads

- **One model proves nothing about the others.** A driver switch that stopped the crash on
  Gemma in 5 of 5 runs did nothing for Qwen4 or Qwen3.5. Run each candidate on every default
  model, with an unprotected run in between, before you propose it.
- **Read the exit code.** `0xC0000005` is a bad memory access, `0xC00000FD` a stack that ran out.
  They need different fixes. `lemond.log` shows neither, so start the same server by hand with
  the same options and ask for the exit code.
- **The graphics driver saves finished code, and that hides its own crash.** One good run and it
  never fails again on that PC. Set `AMD_VK_USE_PIPELINE_CACHE=0` for the server, then try every
  prompt length from 1 to 64.
- **Start it exactly as GAIA does,** image part included. Without that part, Qwen4 behaved
  differently.
- **Try a new chat in a second folder, not only a second chat.** A line that changes near the
  end of the fixed prompt can make the model read all of it again.
- Give builds a queue of their own. Six fix agents compiling at once left 0.5 GB of memory
  and turned a 90 s answer into a 300 s "failure".
- **"Not installed" is hard to stage on a developer PC.** An installed GAIA package or an engine
  built in the checkout counts as installed. Prove such a fix from a bare copy of `src` and a
  Python without the agent package, and check that the "before" run really shows nothing.
- **Time both builds with the PC quiet, twice.** rc6 finished 8 of 10 requests in two rounds,
  but not the same eight. One round names the wrong bugs.
- **Clear memory, files and reminders before every repeat.** On the second try the model reads what
  the first one saved, and answers from that. Restart on a clean home for each one.
- **Prove which engine ran.** An empty `GAIA_GAIACPP_PATH` falls back to the shipped engine without a
  word, and the test then measures the wrong build. Read the running process's path.
- **Compare what the answer claims with what was saved.** Three of four rc6 answers said a reminder was
  set when none was. Read `automations.json`, the file or the database.
- **Four tries can invent a difference.** One comparison went from 3 right against 0 to 7 against 5
  at ten tries each. Run more before you blame a fix.
- **Read the failed count, not the passed line.** "279 passed" sat beside "285 ran": four tests had
  failed. For each failure this PC "always has", run the same test on a build without the change.
- **Read the failed steps of a right answer.** Four of seven good-looking spreadsheets had a checker
  call that heard only "not found", and one workbook went out unchecked.
- **Prove a setting took effect before you time it.** `PUT /api/settings` answers 200 and ignores a
  key it doesn't know, such as `harness_mode`, so a "Light" run measured the default mode. Read the
  value back.
- **List what GAIA left running after you quit it.** Seven `python -m http.server` processes from one
  night were still serving the test folder. Match the command line, not only the program's name.
