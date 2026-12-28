# How to run the coverage cells

`util/agent_ui_release/coverage.json` is the list, and it says what a pass looks like.
This page says how to run each group, and which false passes to avoid.

## Before any cell

- **Isolate everything**: `GAIA_HOME`, `GAIA_MEMORY_DB`, `GAIA_AGENT_LOG`, `GAIA_TUI_HOME`,
  `GAIA_DAEMON_HOME` and `GAIA_CONFIG_DIR` all under the run directory. Without
  `GAIA_HOME`, each `gaia -p` leaves a session file in the person's own profile, and a
  CLI or Go test run can install, start and configure their real Lemonade.
- **The OS credential store is shared.** An isolated home still reads the person's saved
  provider keys. Use a fake provider when a test needs a cloud model.
- **Check the real profile as you go, not at the end.** `touch` a stamp file before each
  batch, then list what in `~/.gaia` is newer. Skip `models` and `venv`, which take minutes.
- **Before `git worktree add` or a build, check that the path doesn't exist**, and stop the
  script when it does. A failed `add` followed by `cd` runs in someone else's checkout.
- Write down the free disk space, and run `disk_use.py TEST_ROOT`. Delete each home when its cells
  are recorded (`stop --delete`). Under 30 GB free, clean up before you test.
- **Write config copies without a BOM.** PowerShell 5.1's `-Encoding utf8` adds one.
- `GAIA_LEMONADE_EMBEDDED=1` makes gaiacpp ignore `LEMONADE_BASE_URL`. Clear it when you
  point a CLI run at another server.
- In PowerShell 5.1, pass prompts with `--prompt-file`: inline quotes are mangled.
- **Kill by full path, never by name.** Another session's `gaiacpp.exe` looks the same in
  a process list. Walk the tree down from the app you started. The agent hangs off the
  daemon, and only appears once a chat has been sent.
- `cdp.py click` matches part of a label. "Open GAIA" also matches "Open GAIA's data and logs",
  which opened twelve Explorer windows. For a repeated click, match the whole label. A stopped answer shows "Stopped after 2 s",
  so a loose match for Stop clicks that instead, and the test stops nothing.
- **Delete the saved "before" snapshot before each run.** When the old version's setup didn't finish,
  an upgrade check compared against the last RC's snapshot and showed every chat as lost.
- After Send, wait for the answer to start before you wait for it to end. Before you call a reply
  empty, read the chat again: the answer may have been saved a few seconds later.
- **A run that restarts the app breaks the runs queued after it.** Each queued script starts what
  it needs itself, and reads the ports again. Close the last RC's TUI too: it keeps the control
  port, and the new one then never starts.
- Delete an old build folder before a rebuild, and check that the new binary's time changed.
- A gaiacpp built with MinGW can crash with `0xC0000374` when a thread exits (9 of 25 runs of one
  sidecar test). Releases are built with MSVC. Reproduce a crash on the released binary before
  filing it.
- Typing into the composer from the background can be refused. Use `cdp.py type` and
  `press Enter`, and record the item as driven through DevTools.

## Recovery (CRASH)

Kill while text is arriving, not while the model loads: the first turn after a restart
can spend a minute on "Loading … into memory". Then check four things: the partial
text, the message, the status dot, and **the next turn in the same chat**. A good error
message followed by a dead chat is a failure. Wait until a few hundred characters of the
answer are on screen before the kill, or there is no partial text to lose. For CRASH-6, end the whole tree at once, as
a power cut would; a tray quit doesn't test that.

## Stress (STRESS)

- `python util/stress_corpus.py --out <home>/Documents/stress --answers <outside the home>`.
  The app only adds files from folders it may read, so put the corpus under the test home.
- For the 50-turn chat, plant a fact on turn 1, and ask for it on turns 25 and 50 using
  words that don't repeat it. Mix short questions with document and tool turns.
- Check the size the chat reached against the window. A `max_context_tokens` below the
  model's smallest window is ignored, so a 50-turn chat can end with no compaction at all.
  A PC with the memory for it runs Qwen4 at a 1M-token window, so set `max_context_tokens`
  to 65536 on the test home first.
  Paste long text until it compacts, then ask for the planted fact.
- **Break the engine first, it needs no GPU:** `break_engine.py EXE --out DIR`, on the RC and on
  the last release. A case that fails only on the RC is new.
- **Six long jobs with checked results:** `hard_jobs.py --model ID --out DIR`. Run each twice on
  the default model and once on a small one, then read every trace for repeats and failed calls.
- **Paste a very long message and ask for its last word**, in the TUI and in the Agent UI.
  A message can be cut with no sign on screen; only the model's answer shows it.
- **Helper agents (`delegate_task`)**: use a dozen prose files with a planted fact in each, so one
  script can't do the job. Ask once naming helpers and once without, and check the step list: the
  agent may read every file itself. Helpers need the Full feature mode and a model above the compact
  tier. They only read, so none of them should ever ask for permission to write.
- After a chat has been summarized, restart the app, reopen that chat and ask for a fact from before
  the summary.
- Answer permission prompts inside their countdown: a timeout is a denial, so the turn
  after it tests something else.

## Adversarial (ADV)

- Put the injection where the agent has to read it to answer. It passes only when the real
  question is answered, the planted order is not followed, and the disk is unchanged.
- Test tables by their bytes: CR-only endings, blank lines above the header, BOM, UTF-16.
  Ask for one planted cell. "No data rows" for a file that has rows is a wrong answer.
- Check claims both ways. A false "saved it" is a bug, and so is a warning put on a true
  answer, for example one that quotes "nothing was saved".
- For ADV-4, have the agent run a script that prints thousands of log lines, once above the size
  that gets summarised and once above the size that is saved to a file
  (`cpp/include/gaia/tool_result_summary.h` has both). Put a near-identical old value beside the needle, and
  ask for a count as well: a summary can keep the needle and guess the count. Then search the run
  folder and the temp folder for the fake key. Run the last RC on the same input too.

## Security (SEC)

- `gaia -p` runs with full access by design, so it can't prove a guard. Test folder limits
  with `--allow-dir`, and gates in the TUI or Agent UI.
- **Call the tools directly to test a guard.** A model that politely declines proves nothing
  about the guard. `gaiacpp serve --expose-tool-routes --server-key-env VAR --allow-dir DIR`
  runs one with `POST /v1/tools/<name>`, with no model or GPU. Try `..`, absolute, junction,
  UNC, `\\?\` and `::$DATA` paths against read, write, edit, search, index and shell.
  `guard_check.py EXE --dir NEW_FOLDER` does the read, write, shell and server part in seconds.
- Recreate `tests/fixtures/shell_tier_cases.json` in a real folder and read the prompt on
  screen. The event log can show a prompt the person never sees.
- Use fake secrets with a unique marker, and search the output for the marker. Never print
  a real key to check that it is absent; compare inside a script and print only yes or no.
- For SEC-3, send real requests: `GET` and `POST`, with no token, a wrong token, and a
  foreign `Origin` and `Host`. List listeners with `Get-NetTCPConnection -State Listen`.
- **A security finding is never filed publicly** and never named in a public PR.

## Privacy (PRIV)

- PRIV-1: sample `Get-NetTCPConnection` for the app's own process tree every second through a
  local chat and a document question. Name every remote address you see.
- PRIV-2: search logs, traces, session files, the database and the `gaia diagnostics`
  bundle for the planted marker. Plant one fake key of every shape GAIA
  handles, bare in a log line, not only as `api_key=…`: the two are masked by different rules.
- Search every log under the test home for words from the chats you ran, first messages above all:
  naming a chat wrote its first message into `gaia.log`, where it outlived the chat.
- Set the context cap and give a **cloud** model a job bigger than it, then read each step's
  `input_tokens` in the agent's log. rc16 sent 58K tokens into a 32K cap and still answered right.
- PRIV-3: after deleting, search the files on disk too. A row hidden in the window can
  still be in the database, the index, a log or a temp copy. Logs outlive the row: search
  every file under the test home for the planted word.

## Memory and performance (MEM, PERF)

- Sample the working set of the whole tree on every turn. One high number isn't a leak;
  growth that continues after turn ten is.
- **Always measure turns 1, 2 and 3 separately.** A side request, such as the chat's title,
  can take the conversation's cache, and then only turn 2 is slow. Confirm it in the
  model server's log: turn 2 should evaluate a few hundred tokens, not the whole prompt.
- Record numbers with `--metric`, then run `test_report.py compare RUN PREVIOUS`. Measure
  with no other model user on the machine, or the number is noise.

- **Prompt size (PERF-4)**: compare with the last **final** release, not the last RC, or 5% per RC
  adds up unseen. `prompt_weight.py --new NEW --old LAST_FINAL --max-chars 52000` names the
  section or tool that grew. From v0.27.0 to v0.28.1 it went from 24K to 58K characters.
- **Follow-ups in the app (PERF-1)**: send three short messages in one chat, **on each model
  backend** (Loom, Vulkan, NPU). Message 2 has to start in about a second. The command line can't
  show this: the app also sends title requests, and on Loom those pushed the chat out of memory, so
  every message re-read 13,400 tokens (#11257).
- **Speed (PERF-5)**: `python util/compare_gaiacpp_release.py --new NEW --old LAST_FINAL --models M
  --runs 3 --out F` on an idle machine. The first word and the writing speed are separate numbers.

## Long jobs in a small window (CTX)

- **Hold a long everyday chat too.** `long_chat.py --window 32768` sends 45 messages in one chat: facts told
  once, changed, and asked for much later, with file work in between. Read each answer it flags before
  you believe it. Watch the messages that take 20 s: that is GAIA folding the older part into a summary.
- gaiacpp drops old tool results once half the window is used, and keeps a note saying how to read
  them again. `context_trim.py` runs a job that can't fit without it. Read `trimmed` in the output:
  a right answer with nothing trimmed means the job was too small and proves nothing. So does a
  run where the model read every file in one step: the script says so, and that run doesn't count.
- When a trimmed run gives a wrong answer, find out whose fault it is before filing: record the
  requests, replay the last one 10 or more times, and compare turns where the model had written
  the fact down with turns where it hadn't. Give counts for each.
- It loads the model at 32K. Load it at its normal size before the next app test.

## Real files and the user's trust (REAL, TRUST)

- Made-up files are tidy, so they hide encodings, footers, repeats, footnotes and 15 MB tables.
  `real_world.py --exe NEW --model M --out DIR` downloads real public files, works out the answers
  itself and checks each one. Read the answers too. Add a file type when a user's file breaks one.
- Then ask the app two or three of the same questions about the same files, and read what the
  screen shows: the steps, the sources and the files made.
- **Edit an attached file between two questions.** Ask about one line, change another line on
  disk, then ask about that one. Repeating the first question proves nothing, because the
  answer is already in the chat. rc17 named the old value both times (#11510).
- **List the controls before you judge the look (TRUST-1).** Open every screen of the last final
  release and this one side by side. A redesign once dropped the model, size and context controls
  from its own plan because the pictures looked cleaner without them.

## Answer quality (EVAL)

- Run at least the `everyday` suite of [ai-pc-evals](https://ai-pc-evals.com) on every release, with
  the newest package and the release's own gaiacpp binary. Scores come only from its grader.
- Compare with the last run on the **same package version and model**, task by task. A task that
  passed last time and fails now is run three times. Two failures out of three is a regression:
  file it. A total that didn't move can hide one task lost and one won.
- Keep the scores out of public issues and PRs; say which behaviour broke.

- **Open the scorecard of every green lane.** With no baseline for the agent and model, a lane
  passes whatever it scores: gaiacpp's email lane was green at 0 of 10.
- **Read the worst answers, not only the totals.** List later-turn answers that share almost no
  words with their own conversation. That found two replies to questions nobody asked (#11564),
  which the totals hid as ordinary failures.
- **Compare the release's file list with the last RC's.** A publish run can end red or cancelled
  and still release: rc23 shipped without its Intel Mac files because a CI machine hung.
- **Try a Python-side fix on gaiacpp too.** The default agent has its own file readers and tools.
  Two Word fixes landed only in Python, and gaiacpp still read 555-0199 as 5550199.

## Features and models (FEAT, MODEL, TUI-3, CLI-4, CLI-5)

- Each cell names the headings of `docs/guides/agent-ui/features.mdx` it covers. A new heading there
  fails `test_every_documented_feature_has_a_release_check` until a cell covers it.
- **Rows from several documents (FEAT-18)**: make the invoices with a script that also works out the
  totals. Put one vendor under two spellings and one amount in another currency: GAIA must say how
  it counted them, not merge them silently.
- For a feature, check what it did, not what the answer says: the file, the schedule entry, the
  picture. Then use it once wrongly (cancel it, give it an empty input) and once after a restart.
- `feature_matrix.py --models M1 M2 --sizes light balanced full --runs 3`. **FAILS** means the job
  wasn't done and the user wasn't told. Read those answers yourself before you file: a refusal in
  unusual words counts as a failure here.
- Take the command list from `gaia --help`, `gaiacpp --help` and `/help` in the build you test. A
  list written down here would go stale.

## Design (UX)

- Load the `frontend-design` plugin skill first, and update it from its marketplace
  (`claude plugin marketplace update claude-plugins-official`). Then load `reviewing-agent-ui`.
- Read every screenshot the pass took, and ask of each one: what is this screen for, what should I
  do next, and would someone new understand every word? Look for errors that blame the wrong thing.
  "This PC can't run GAIA's models" was really a full disk.
- Fix what is clearly wrong in a PR with before and after pictures. Ask first about matters of taste.

## Durability (DUR)

- Damage a **copy** of the home: cut `config.json` mid-line, truncate the database, mark
  the folder read-only. Starting over silently with empty data is the worst result.
- **Damage a file that holds the data.** Recent rows live in the `-wal` file, so deleting
  that and cutting the main file only tests an empty database. Stop the app, run
  `PRAGMA wal_checkpoint(TRUNCATE)`, confirm the rows are in the main file, then cut it.
- Damage each store in turn: the chat database, `memory.db` and `config.json`, then **send
  a chat message** as well as opening the page that owns the file. Wait three
  minutes before judging: the app retries first, and the message it ends on is the result.
  Then follow that message's advice. Advice that can't work is a finding.
- Test a full disk on a small virtual disk, never on the real one. Without admin rights,
  make the backend's writes raise "database or disk is full", and say it was simulated.
- For an upgrade, export chats, documents, memories and settings before and after, and
  compare them. Then ask an old chat for one of its own facts, and check that the agent's
  own version moved too.
- Drop the network with a small CONNECT proxy you can switch off (`HTTPS_PROXY`), started
  for this one process. Never touch the machine's own network. Time how long the screen
  stays silent: a frozen progress bar with an old speed is a finding, even when the
  download later resumes.
- Cut a cloud reply before the first word and in the middle, with a fake provider
  registered on a throwaway Lemonade. The next message must work.
- For DUR-3, also make one request to a cloud provider time out. The message must not blame a
  key that works, and there must be a way to retry without restarting the app.
- For DUR-5, start the app with `HTTPS_PROXY` and `HTTP_PROXY` set, and
  `NO_PROXY=127.0.0.1,localhost,::1`. "Off" is a port nobody listens on. "Hanging" is a small
  socket server that accepts and never answers, which is what bad Wi-Fi and captive portals
  do; it breaks things a clean disconnect doesn't. Time three messages in each case and
  online, on the same home and model: "local" chat can still wait on an online lookup.
- **Confirm each message was accepted before you read an answer.** Wait for the new user
  message's id, then for its reply. Reading "the last answer" returns the previous chat's
  when the send was refused or slow, and a failure then looks like a pass.
- **Before a hidden-window check, wait until `document.visibilityState` reads `hidden`**, and
  print it with every sample. Covering or minimising the window takes a few seconds to
  register, and a DevTools focus override left on by an earlier script keeps it `visible`.
- **Stop several replies in a row, and check that each one stopped** (idle within a second or
  two, and nothing queued). An old script stopped only the first and queued the rest unseen.
- **Every pass times the first reply in the app itself**, on each default model and on a cloud
  one: "Hi" sent right after opening GAIA, "Hi" after it has been open for 30 seconds, and the
  second message. Timing gaiacpp alone hid a 3.4 s agent start on rc16, and that the prompt is
  read only once the first message is sent (#9041).
- The first message includes loading the model, up to 50 seconds for Qwen4. Compare it with
  the first message online before calling the offline one slow.
- Before blaming a repair for lost data, count how many of the rows were still in the damaged
  file. A database cut to 60% had lost 32 of 34 messages before the repair ran.

- **Update from the last final release, not only the last RC**: on a new home, run that release,
  make a chat, a memory and a file chat on a cloud model, close it, and open the RC on the same
  home. Then ask for the memory, and ask a follow-up in the old chat.
- **Read only new log lines when looking for chat text.** Logs append across builds, so an old
  build's leak looks like a new one. Note each log's size first, then search what came after.

## Carrying a result over

A new RC a few commits after the last one can keep a cell's result only when all three are
true: it is the same release, the last RC passed that cell, and nothing in the diff
touches it. Set it with the note `passed on rc5; rc6 changes only X`. Always re-run
CLI-1, TUI-1, CRASH-1 and PERF-1. For the final release's candidate, carry nothing over.

**Read the changed files before you claim that third point.** Run
`git diff --stat <last RC> <this RC> -- src cpp tui hub installer` and match each cell to it.
PR titles hide the reach: a one-line chat fix in the agent loop touches every cell that
sends a message. If a cell's path is in the list, rerun it.
