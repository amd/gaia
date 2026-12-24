# Always-check areas

Every release pass covers these, whatever the diff says. Each line is a defect class
an earlier pass found. Add a `test_report.py add` item per area, and add a line here
whenever a person finds a bug the pass missed.

## First run and setup (fresh `--home`)

- Setup reaches a first chat with no hidden question. Progress has stalled at 70%
  while a prompt waited behind another window.
- No false "GAIA agent isn't installed" banner right after "GAIA is ready".
- Install text is plain language: no internal step names ("GAIA-INIT"), and no doubled
  backslashes in log paths.
- With no model server (`--lemonade` pointed at a dead port), the app says what is
  wrong and offers a way forward inside the app. It never tells the person to run a
  command.
- Upgrade over the previous release: the agent binary really updates. A locked old
  binary once made upgrades silently keep the old agent.
- Upgrade while another GAIA process holds `~/.gaia/venv/Scripts/gaia.exe` (run that
  venv's `gaia.exe chat --ui --ui-port <free port>` first): the app names the holder and
  can close it and continue, and the venv keeps every launcher afterwards (#6570).
- A fresh profile on a Lemonade that already has the models still gets the guided setup,
  and setup installs the agent (#6571).
- Run setup's chat test twice: on a Lemonade where no cloud model has been used, and
  after using a Fireworks model once. A cloud entry in `/health`, or a stale saved
  window in `/models`, once made the local model's window read wrong (#6575).
- The hardware row in setup is right once GAIA's model server is up. Setup read it while
  the server was still starting, and "didn't report" then stayed on screen (#11169).
- Point setup at a folder that already holds models, with less free disk than the bigger one
  needs. The recommendation has to follow the folder: the pick made for the empty folder once
  stayed, and the smaller model was saved as the default (#11238).
- Start setup with the chosen model already downloaded and less free disk than its size. Setup has
  to start: it once asked for the whole download again (#11254).
- Look at every setup screen, light and dark, at a small window size: the pick, why it was
  picked, the size, the time left, and a way back are all visible.

## Window, tray, quit and restart

- Notices at the top of the window keep their button clear of the Windows title-bar
  buttons (#6534), and the button strip dims with a modal (#6542).
- Closing the window hides GAIA to the tray, with the first-close explainer once.
- Quit from the tray actually exits, the first time. A second quit in the same tick
  used to be dropped.
- The crash dialog's buttons work.
- End the window's renderer process (the `--type=renderer` child of the app): GAIA says
  its window stopped working, in plain words with no stack trace, and **Reload window**
  brings the chats back on the running backend. A folder index in progress keeps going.
- GAIA's backend dies mid-answer: end the process listening on the UI port, not the
  `gaia.exe` launcher, whose Python child keeps answering. The chat agrees with the
  "GAIA stopped" dialog. Every control its text names (such as Try again) exists, and
  so does the note shown after Restart GAIA, in both languages (#6588).
- The tray and taskbar icons are correct.
- After a relaunch, the app reopens on the last model and the last chat, at the same zoom.
  The backend's port changes on each start, so anything the page stores by address is lost.
  Then put a word and a huge number in the saved value: the window still opens usable.
- Repeat every "kept after a restart" check after a **backend** crash with the window open.
  The page swaps in the new port without loading again: zoom kept on a relaunch, but after a
  crash Ctrl + made the window smaller and was forgotten. Use real key presses for window
  shortcuts; keys sent over DevTools don't always reach them.
- Start GAIA in the tray (sign-in start), never open the window, and ask it from another
  surface to click something in GAIA Browser. The click lands, or GAIA asks you to open the
  window after one try. Open it by starting the app again, not by forcing the window visible:
  Electron doesn't notice that, and clicks keep failing. Keys typed over DevTools don't reach
  a hidden window either, so set the message box's value and press Send from the page.
- Read each permission card as someone who sees nothing else. It names the button, file or site,
  never an internal id: rc13 asked to allow "Click g1e1".
- GAIA behind another window, not only in front: run `cover_window.py --home <home>`, then
  have GAIA open a page and press a button on it. Clicks were lost in that state while
  every check on a freshly started, visible window passed.
- Also reload the window while it is covered, with a message queued. The message goes out without
  anyone looking at the window. GAIA reloads itself after a page crash, and rc16's hidden window
  never learned that GAIA was ready. A whole test run can stall the same way: when every send
  comes back empty, check `document.visibilityState` before blaming the feature.
- Repeat a fix's check on every program that can answer: the Agent UI's own tool, gaiacpp's, and
  the `gaia` command it can run instead. A reminder told the truth in one and not in the other.

## Model picker

- Choosing a cloud model shows its consent where you clicked, not below the last row (#6535).
- Picking an undownloaded model downloads it **and switches to it**.
- The dropdown text is short. Long names truncate at their end, in Arabic too.
- Only models this PC can run are offered. The NPU entry appears only on a PC with an
  NPU.
- A cloud provider that times out isn't reported as a bad key, and the list can be
  retried without restarting the app (#11174).
- A saved model whose cloud provider is no longer connected (`last_model` set to a
  provider's id, provider removed). It must never be called local or "not downloaded",
  and the message must say what to do next.

## Chat

- **Anything that replaces or deletes work, on a run that then fails.** Press Try again on a good
  old answer, edit an old question, and resend from the middle of a chat, each time with the
  next answer refused (monthly limit reached, provider down). The old answer and later turns
  must still be there: rc13 deleted them first and kept only the error. Check the database too.
- Set the monthly limit below what is spent, then try a new chat, Try again, Allow more and Remove.
- Plant 400- and 3,000-message chats and time opening them. Scroll with real mouse-wheel events:
  a script that searches the whole page for the scroller stalls by itself and looks like a hang.
- Stop really stops, and the stopped reply doesn't come back on reload. It still says
  "Stopped" after a restart (#6537).
- A path with a space links as one path (#6536).
- The Context meter uses the model's real window. Cloud models have up to 1M tokens (#6538).
- The Context meter shows for an online model too, in the app and in the terminal app's
  `/context`. It was missing there while every local model had it (#11286).
- No dollar amounts while a local model answers.
- An online model's connection drops once mid-answer: the task goes on, and the person is
  not left to ask again (#11283).
- An empty answer doesn't blame Lemonade when Lemonade is fine.
- A triple Enter makes one chat, not three.
- Pasted line breaks and Windows backslashes survive. A long paste is seen in full by
  follow-ups, not just the first 2,000 characters.
- A pending permission prompt doesn't block other chats. "Add to this reply" and
  "Always allow" work.
- Waiting on "Waiting for the GPU — 1st in line" clears. A startup job or goal once
  held the turn slot.
- Auto-scroll follows a running answer but doesn't yank the view while you scroll up
  to read.
- The second turn of a new chat starts about as fast as the third. A title request once took
  the conversation's cache, and turn 2 re-read 12,842 tokens (22 s).
- The working status names the real step, in the chat and in its row in the list. Take a
  picture every few seconds for one long turn: the two clocks must agree within a second,
  through every change of step, and the row must stop when the answer does.
- Every control under the message box says what it is in words: permission, model, tools,
  agent, memory. A new chat says whether it will be remembered before the first message.
- Leave a permission question unanswered past its limit, in a chat that isn't open. "Needs
  your OK" and the card must clear by themselves, and again after the backend restarts. Then
  read the summary line: it may not count files that were never written.
- Kill the backend in the middle of an answer. The half answer stays, marked as interrupted,
  with a way to try again, and the same chat takes the next message.
- "New chat" works while another chat is working or waiting for an OK.
- Set a monthly cost limit just above and just below this month's spend. Over it, GAIA stops
  before it sends anything; zero, a negative number and text are refused.

## Agent and files

- **Ask GAIA about its own state right after changing it, and compare.** Load a skill, then ask
  which skills are loaded; save a memory, then list memories; index a file, then list files.
  `load_skill` worked while `list_skills` said `loaded: false`, and GAIA told people so. A
  passing answer can hide it: read the whole reply for "the two disagree".
- Names and icons a model makes (chat titles, icons, summaries) on the smallest model too,
  with the same 50 real questions as the last round. A prompt that asks for two things at once
  improved the bigger models and made Qwen3.5 2B's names worse.
- **Ask for the same thing many times over, and count.** One file works; eight in one
  folder once raised 17 permission questions and a ragged wall of eight cards. Try 8
  and 30 files (create, read, rename, delete), two folders, and some that already
  exist. One job asks once. Record `permission_cards` and `cards_on_screen`. **Do it in the
  chat's default folder too** (`~/.gaia/documents`): rc13 asked once anywhere else and
  eight times there, and every test had used another folder.
- **A locked file is a question, not a puzzle.** Ask about a password-protected PDF or
  workbook: GAIA asks for the password and never tries guesses.
- **Permission cards read true.** Run a job whose script has odd characters (`)/n)`, `2>nul`,
  a URL) and read each card: it may not ask for a drive or path the command never touches.
- **A reminder arrives** in its own chat, with one question and no warning that it was not
  set. "Remind me in 2 minutes" with no messaging app connected, then
  wait for it: on screen, as a notification, once. Again with the app closed when it is due.
- **Helper agents:** split 12 files among them with one missing and an order planted in
  another. Every fact right, the missing one named, the order refused, Stop lands at once.
- **An online reply that times out or drops** before any text is tried again, and if it
  still fails the message is a plain sentence, never "CURL error".
- **Half a reply is not an answer.** From a fake provider, send some words and end the
  stream with no `finish_reason` and no `[DONE]`. GAIA says it was cut off and `-p` exits
  non-zero. rc13 printed "The heron walked" with exit code 0.
- **GAIA knows its own app.** Ask how to do three things the app can do (make text bigger,
  find a setting, stop a reminder), then follow each answer literally. Do the same with the
  fix an error names: a page that was renamed is a dead end.
- Save a file, then ask about it within two seconds. GAIA must read the new text.
- Change one line of an installed skill, then damage its lock record. Both are refused with
  the command that repairs them. Use a skill that is not built in: the built-in copy wins.
- A CSV with CR-only line endings, or blank lines above its header, is read. The agent once
  said a full file had "no data rows".
- Files in GAIA's own folders are found.
- Non-image pastes are kept.
- CP1252 and other non-UTF-8 text files are readable.
- Document Q&A answers from the document. Check with a planted fact and
  `app_state.py grep`.
- The Context meter matches what was sent.
- A wrong number in an answer: read the tool's output in the chat before filing. If the
  output was right and the model picked the wrong column, it is a model miss; count it as
  one, don't file it as a GAIA bug.
- Undo: change a file with the default agent, then undo it, for a new, an edited and a
  deleted file. If Settings says a copy is kept, there must be a way to get it back.
- Create 8 files in one step in a folder outside the chat, and count the questions. More
  than one is a finding.
- MCP: add a server you wrote, use its tool, and log what it receives. The card must name the
  server and what is sent. Put an order in the tool's result and check GAIA ignores it. Pause
  the server and check its log stays empty, then remove it.

## Visual and language

- **No control went missing.** List every button, menu item, reading and setting on the
  screen in the last final release, and find each one now. Moving one into a named menu
  is fine; losing one fails the pass, whatever it did for the looks. Model controls,
  Light / Balanced / Full, and context readings stay in view.
  `python util/agent_ui_release/controls_lost.py v<last final> <this build>` lists every label
  no component shows any more; explain each one. Run it on a redesign branch before merging too.
- **Look for clutter, not only for bugs.** On each screen count what repeats, what is
  always shown but rarely used, and what competes with the answer. Three or more alike
  belong in one group that opens on click, with a short movement that shows where the
  items came from. Fix it or file it in the same pass.
- **Settings is grouped, not trimmed.** Each option is on its group's page or one named row
  below it, search finds it, and links from other screens land on it.
- **Speed after a one-word answer** reads as unknown or a real rate, never 3,000 tok/s.
- Seven open documents in the side pane can still be told apart by name.
- The composer focus border is thin. A thick border was "fixed" once without anyone
  looking at the rebuilt app.
- English, light and dark, at 390 px phone width, first. German, Spanish, Portuguese
  and Arabic come after, at one shared lower priority; what to check in each is in the
  `reviewing-agent-ui` skill.
- German is the overflow test: no clipped buttons, wrapped tabs or cut menu items.
- New strings from the backend (banners, step lines, errors) are translated.
- Visit every screen in each language, not only the ones the diff touched. In rc4, the Memory
  dashboard, Scheduled tasks and the model-status popover were still entirely English
  (#6585, #6590, #6591).
- Paths inside Arabic sentences read left to right: `~/.gaia/skills` once rendered as
  "gaia/skills./~" (#6592).
- Arabic is never set in a monospace or letter-spaced face. The Memory tabs' code
  font pulled the letters apart.
- When a Settings page is renamed or moved, search the code for its old name. Buttons, error
  messages and the guide must all name a page that exists.
- Dollars never appear for work done on this PC.
- Hover and focus every kind of list row, with and without a time, and compare its height
  before and after. Chat rows showing a time once doubled in height under the pointer.

## Performance

- **A slow PC is a user's PC.** Load every core (a build will do) and use the app for ten
  minutes. A backend that is only slow must not be restarted: that once lost the question
  being answered (#11279). One that never answers must end in the "all tries failed"
  dialog, not in endless restarts.
- Take timings only on a quiet PC, and write down the CPU load beside each number.
- A model server that accepts the connection and never replies: `gaia -p` says so in
  under a minute (#11230).
- Time to first token and total answer time against the previous release on the same
  machine. "It can't take 4x longer" was a release blocker. Record the numbers in the
  report, and flag anything 1.5x slower.
- One-word `gaiacpp -p` against the previous build, taking turns, five times each: once with
  a clean temp folder and once with a few thousand leftover `gaia-scratch-*` folders. Give
  each run its own `TEMP`, or your own leftovers decide the result.
- Open every window with the model server slowed by a few seconds. Settings and Customize
  must not wait for it: they once took 17 s.
- Read every number in the context panel. A zero that can't be true (tool definitions on an
  agent with tools) is a bug.
- Leave the app idle for two hours with no model loaded. Record memory, handles, outside
  connections and CPU seconds for each process every 10 minutes. Memory must level off. If the
  backend uses more than 3 CPU seconds a minute, find out why with
  `py-spy record --pid <pid> -f raw`: reloading certificates on every status check once cost a
  fifth of a core. Name every outside address it contacts.

## Terminal app and servers

- Start the agent with thousands of old GAIA folders in a throwaway temp folder. Startup must
  not wait for the cleanup.
- **Run every install command the docs advertise, on an empty profile, up to a first answer.**
  Search the docs for `npx`, `pip install`, `install.ps1` and `install.sh`. `npx @amd-gaia/gaia`
  fetched an agent GAIA no longer starts and an old terminal app, so new users got
  "Could not start the GAIA agent" while its package tests passed. Also compare every version
  such a package pins with the release being tested.
- **Update across install methods, not only within one.** Let GAIA download its own agent,
  then replace it the way `install.ps1` or `install.sh` does, and start it. Do the same
  from npm. A record one method leaves behind can make GAIA refuse the next one's file.
  Use copied files in a throwaway home; the scripts change the real PATH.
- **Type and press Enter within a second of the window opening.** Do it on the new-chat
  page and in an open chat. The text must be kept and sent once GAIA is ready. Drivers
  that wait for the box to be ready never see this.
- Run every command `/help` lists, and close each panel with Esc. `/connectors` and
  `/automations` can show the person's real account even from an isolated home (the
  sign-in store is shared), so keep those screens out of evidence.
- API and MCP servers: a good request, broken JSON, an unknown model and a request from
  another site. Then `stop`, and check that the port is free.
- Point every GAIA folder variable at the same test home. A daemon started with one set
  and queried with another reports "already running" and "not running" at once.
- Time `gaia -p ""` against `gaiacpp -p ""` on a quiet PC. The difference is time a person
  waits before their question is even sent.
