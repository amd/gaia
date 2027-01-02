# Changelog

All notable changes to `@amd-gaia/gaia` are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this package adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.4.0]

Requires the `gaia` Python CLI 0.28.3+ on `PATH`, released with GAIA 0.28.3.

### Added

- **Spoken replies.** When `/version` lists `capabilities.reply_style`, a
  `/query` with `reply_style: "voice"` answers with a `<spoken>` summary to read
  aloud first, and a short status line before each tool call.

### Changed

- **Files that hold secrets.** `.env.staging`, `secrets.yaml`, `credentials`,
  `kubeconfig`, `terraform.tfstate`, `.vault-token`, `.git-credentials` and
  similar files are now treated like `.env`. `file_read` shows the setting names
  in these files with every value hidden, instead of refusing `.env` outright, and
  `file_edit` can change a setting without losing the hidden ones. Key and token
  files stay closed. A password in an ordinary settings file such as `app.yaml`
  can now be changed too, and content search hides the same values as `file_read`.
- **Internet setting.** The API reference now explains that `internet_off`
  filters recognised online tool calls. Scripts can still use the network.
- **One native engine.** Chat, terminal and Python sessions now run on
  `gaiacpp`. A saved `flagship_agent: "gaiapy"` selects the same engine.
  Python callers can use `gaiapy.Session` or `gaiapy.run`. The Python
  package is a compatibility wrapper.
- **Direct native HTTP.** `gaia serve` launches the native sidecar.
  `--sidecar-dir` requests the wrapper around that same engine. The current
  native contract reports `apiVersion: "2.27"`. Check `/version` capabilities
  before opting into one-shot flags, workspace grants or complete history.
- **Intel Mac release target.** Native locks now include
  `gaiacpp-darwin-x64` on releases that supply it, first built for GAIA 0.28.3.
  Use a release that contains the asset or set `GAIA_GAIACPP_PATH` to a local
  build.
- **Skill tools ask as themselves.** A tool of a skill that ships with GAIA is
  confirmed under its own name (`action: "send-email/send_now"`) with the text or
  details it prepared, and one that only reads isn't confirmed at all. A skill the
  user installed is still confirmed as `run_skill_tool`.
- **`gaia fetch` installs the native agent for terminal sessions.** Its JSON
  reports `gaiacpp`, with `kept` when an installed binary was left in place.
  Use `gaia fetch --component sidecar` to fetch the Python wrapper separately.
  `--sidecar-dir` applies only to the wrapper. The new APIs are `fetchForRun`,
  `fetchGaiacpp` and `ConfigError`.
- A failed `gaiacpp` turn now includes `final.provider_error` when an online
  model reports 404, 403 or 429 inside its stream. Clients can mark the exact
  unavailable model while keeping the explanation in `answer`.
- **A request that kills a local model server is sent once more.** `gaiacpp` sends
  it again at a slightly different length, if no answer text or tool call had arrived.
  If the server stops again, the turn ends with a plain sentence. It used to end with
  the server's own error.

- **GAIA says when a document doesn't add up.** When parts of a document disagree,
  such as two totals or two dates, or a deadline in it has passed, `gaiacpp` tells
  the user in one line. Gemma 4 E4B and the
  Qwen3.5 models keep their short rules without this.
- **`--append-system-prompt` text now goes under `## More instructions for this run`.**
  `## Instructions for this run` holds one of GAIA's own rules.

### Fixed

- **Asking to save a file under a long path is no longer taken for a memory request.**
  `gaiacpp` then added a false note that the answer claimed something was saved to
  memory, and could mark finished work incomplete.
- **Shell commands start faster on Windows.** `gaiacpp` starts Git Bash directly and
  no longer runs a second process after each command.
- **Fewer harmless commands are refused.** A division or a closing HTML tag in a script
  is no longer taken for a folder. With the internet off, a command that only writes
  one script and runs it is read and allowed when the script stays offline, and so does
  any file it replaces.
- **A skill can be used as soon as it is installed.** `gaiacpp` could install or save a
  skill and then say no such skill was installed when it tried to load it in the same
  message.
- **An unattended run keeps its answer.** When GAIA's last check found nothing to
  change, `gaiacpp -p` could print its note about the check in place of the answer.
- **A tool argument that doesn't exist is refused, not ignored.** The model is told
  which arguments the tool takes and calls it again.
- **A mistyped `GAIA_GAIACPP_PATH` is an error.** `gaia run`, `gaia fetch` and
  `gaia serve` ignored it and used or downloaded another copy of the engine. They now
  stop with a `BinaryNotFoundError` that names the path.
- **A forgotten memory no longer comes back from an earlier chat.** `gaiacpp`'s
  `search_past_conversations` returned the old messages that stated it. It now leaves
  them out, along with replies that repeat it or only its value ("Saved: B7K2X9"),
  until the user states the fact again or undoes the forget on the Memory page. The
  result says when messages were left out. The Python agent now also leaves out earlier
  messages that give only a code or number from it.
  Private memories are covered too, but have no Undo.
- **The first word comes sooner on a small PC.** `gaiacpp` now starts Gemma 4 E4B and
  the Qwen3.5 models with a short set of rules and the core tools: about 5,000 tokens
  to read instead of 11,000. Larger and cloud models start with fewer tools too. The
  rest are found with `search_tools`. `--prompt-size full` brings the long rules back.
- **A long chat no longer re-reads old tool results on every message.** Shortened
  results stay shortened and keep one id, so a local model can reuse what it has read.
- **A new chat on a local model starts without reading the whole prompt again.**
  `gaiacpp` added tools to its list to match the first request, so most new chats
  waited while the model read about 15,000 tokens. The list now stays the same, and the
  tools that fit are named beside the message and run through `call_tool`, with the
  same approvals.
- **The next message starts sooner in Light and Balanced.** With
  `--no-full-model-server` the model server keeps one conversation in memory, and
  `gaiacpp`'s own question about whether a job needs a list of stages pushed it out
  before every message. It now asks that only before a chat's first reply.
- **A long paste no longer delays the first reply twice.** That question about stages
  read the whole message. It now gets the first and last 1,500 characters, in every mode.
- **Ctrl+C while `gaia serve` is starting stops the agent too.** On Linux and macOS
  the agent kept running and held its port, so the next `gaia serve` failed.
- **`gaia serve` reports an agent that stopped on its own.** It ended silently with
  exit code 0, so a supervisor set to restart on failure never did. It now prints the
  agent's exit code or signal and exits 1.
- **`gaiacpp` catches commands that would wait for a server.** In Ask and Auto,
  GAIA refuses recognized servers such as `python -m http.server` and `npm run dev`
  before asking for approval. Scripts that finish, such as `npm run dev:seed`,
  still run. A background server open to the whole network, such as
  `python -m http.server &`, is refused with a local-only command to use
  instead. It suggests the browser pane's dev server when
  available. Full access still runs the command. A timeout can point out a
  possible server, and `wait_for_condition` stops polling in that case.
- **GAIA suggests a command that finishes when asked to follow a log.**
  In Ask and Auto modes, `tail -f app.log` gets a suggestion to read the
  last 50 lines immediately. For `tail -5f app.log`, the suggestion uses five
  lines. Project scripts named `watch` still go through the usual approval checks.
- **`gaiacpp` remembers the text of a reply that was cut off.** When the model server
  stopped mid-reply, the text stayed on screen but the next turn was told only that the
  reply failed, so the model said it had never written it.
- **`analyze_data_file` keeps columns that share a name.** Only the last one was read.
  Repeats are now numbered, as in `Amount (2)`. Spreadsheet text goes through the same
  check as other files.
- **`install_skill` is checked before it asks.** `gaiacpp` showed the approval card
  first and ran the install checks only after a yes, so an experimental, tampered or
  already installed skill was refused after being approved. Such a skill is now refused
  with its reason and no card. One that can be installed asks once, and the card names
  the version that will be installed.
- **The model can reach an open skill's tools.** A loaded skill told it to call
  `run_skill_tool`, which isn't in its tool list, so calls ended in "not found" or a
  script of its own. `slide-decks/build_deck`, called directly or through `call_tool`,
  now makes that same `run_skill_tool` call, with the same confirmation and events,
  and `search_tools` finds it.

## [0.3.15]

Requires the `gaia` Python CLI 0.28.2+ on `PATH`, released with GAIA 0.28.2.

### Changed

- **A saved `fireworks.deepseek-v4p1-flash` moves to `fireworks.deepseek-v4p1-flash-1214`.**
  Fireworks removes the older model on January 19, 2027. The terminal UI and `gaiacpp`
  use its replacement and the terminal UI says so once. A host that passes the old id
  itself must change it. Developer mode now runs on the new id only.
- **The terminal UI is 0.28.2, up from 0.25.0.** Each release of this package now
  pins the newest published terminal UI and `gaiacpp` instead of repeating the last
  pin.
- **`gaia fetch` lists the agent GAIA will start.** Its JSON names `gaiacpp` or
  `sidecar`, with `kept` when an installed `gaiacpp` was left in place. For the
  Python agent whatever is configured, use `gaia fetch --component sidecar`;
  `fetchAll()` and `gaia serve` still use it. `--sidecar-dir` with `gaiacpp` as the
  agent is an error. New: `--component gaiacpp`, `fetchForRun`, `fetchGaiacpp`,
  `ConfigError`.
- **One question for several files outside the chat's folders.** `gaiacpp` asks
  once for the new files of one step (`write_files`, listed in `args.files`), and
  "always" covers new files in that folder for the chat. Reading several files is
  one `allow_path_access` with `args.paths`. The optional `changes_scope` is a
  second standing answer, given with the decision `always_changes`. A host that
  matched on `file_write` for these prompts should match `write_files` too.
- **Fewer questions while `gaiacpp` checks its own work.** In a chat that asks, it
  reads its files back instead of starting programs to inspect them, and says what
  it did not check. It still asks to run code it wrote, or a check you ask for.
  Full access and headless runs check as before.

### Fixed

- **`npx @amd-gaia/gaia` installs the agent GAIA starts.** It downloaded only the
  150 MB Python agent, while GAIA starts `gaiacpp` on Windows x64, Linux x64 and
  Apple-silicon macOS, so setup stopped at "gaiacpp, which is not installed on this
  PC". It now installs `gaiacpp` into `~/.gaia/bin`, never over a newer one, and
  skips the Python agent. With `flagship_agent` set to `gaiapy`, and on an Intel Mac,
  it installs the Python agent as before.
- **With `GAIA_HOME` set, the agent is installed where GAIA looks for it.** The
  sidecar and its `.installed` record always went to `~/.gaia/agents/gaia`, so
  the daemon, which follows `GAIA_HOME` (else `GAIA_CONFIG_DIR`), found no
  agent. They now go to `$GAIA_HOME/agents/gaia`, with a leading `~` and
  variables expanded. Without either variable nothing changes.
- **A local model no longer reads the whole chat again after a tool opens a file.**
  When a file or folder outside the chat's own was opened, `gaiacpp` added it to
  its instructions, so the next step read everything from the start, and so did
  the next new chat. It is now named beside your next message instead.
- **A reply cut off part-way keeps its text.** When the model server stops while
  `gaiacpp` is answering, `final.answer` is what was already written plus a plain
  sentence, with `failure: "reply_cut"` (or `"model_server_down"` when the server
  is still down). The technical reason is in the new `failure_detail`.
- **A cloud provider that drops the connection is named.** `gaiacpp` ends the
  turn with `failure: "reply_cut"` and a sentence such as "Fireworks AI closed
  the connection before it finished. Try again." in place of a raw CURL error or
  advice about the local model server.
- **The context meter works with online models on `gaiacpp`.** It now sends
  `context_usage` and `final.context` after each call to one, from the provider's
  own token count, with the new `measured.source: "provider"`.
- **A cloud provider that times out or can't be reached is named too, and asked
  again where that helps.** The same `failure: "reply_cut"` sentence says the
  provider took too long, couldn't be reached, that the PC looks offline, or that
  a secure connection failed; a network fault with no plain sentence quotes the
  connection error instead of claiming the answer was cut off.

## [0.3.14]

Requires the `gaia` Python CLI 0.28.1+ on `PATH`, released with GAIA 0.28.1.

### Added

- **Qwen4 on Loom, offered as experimental.** `Qwen4-35B-A3B-Loom`, Qwen4
  compiled for AMD's Loom runtime and writing about 1.6 times as fast, can be
  chosen on a PC whose Lemonade (2026.50.10+) runs Loom and has ~49 GB to
  spare beside other apps, such as a 128 GB Strix Halo. It may crash mid-chat,
  so `gaia init` never picks it (those PCs get `Qwen4-35B-A3B-GGUF`) and the
  apps tag it Experimental; a `default_model` already set to it stays. It is
  never offered where Lemonade reports no Loom backend. Setup installs Loom's
  engine before the download, and stops with the reason when Lemonade can't
  install it.
- **`GET /health` reports `active_runs`.** The number of turns running or
  waiting on an answer, so GAIA's background service never restarts the agent
  on another program in the middle of someone's answer.
- **Workspace access: a chat's folders without asking** (contract 2.35).
  `POST /v1/gaia/sessions/{session_id}/workspace` and `/query`'s
  `workspace_folders` turn it on for the given folders: file edits there, and
  shell commands that start there, run unasked, the commands inside an OS
  sandbox (bubblewrap, Linux) with no network that can write only those
  folders, and in them nothing that runs code on its own: hidden files and
  folders, git's hooks and config and `PATH` folders are read-only, and what a
  command creates there is set aside into GAIA's home when it exits (what
  can't be checked or set aside makes the result an error naming it). It hides
  GAIA's data, credential files and folders, the session sockets and the PC's
  service sockets (`/run` is emptied). A command
  that needs the internet asks, and so does everything else, as in ask mode. `commands_ask` says when the sandbox can't run
  on this PC (no bubblewrap, Windows, macOS), and then those commands ask.
  Over stdio the `workspace` control verb and `--workspace` do the same for
  the folder the session was opened in, and the status ping lists the modes the
  agent offers in `permission_modes`.
- **Warnings can be shown in the user's language.** A warning `status` event
  (`level: "warning"`) may now carry `key`, a locale message key, and
  `params`, its string values, for the memory-unavailable and dropped-MCP-server
  warnings. `message` keeps the English sentence for clients that don't know
  the key.

### Changed

- **A chat unused for 15 minutes stops its MCP servers.** Every chat starts its
  own copy of each MCP server and kept them running until the session ended.
  Both agent programs now stop them once the chat has gone 15 minutes without a
  turn (`GAIA_MCP_IDLE_SECONDS`, in seconds), which frees their memory, and the
  next call to one of their tools starts its server again. Anything a server
  held only in memory, such as an open browser page, is gone by then.
- **A project's Claude Code skills load only in a folder you trust.** In an
  untrusted folder the agent leaves out its `.claude/skills` and ignores the
  plugins its `.claude/settings.json` or `settings.local.json` turns on, and
  names the fix: `gaia trust add <folder>`. `GET /v1/gaia/skills` still lists
  those skills.
- **Clearing old tool results starts sooner on 16K windows.** gaiacpp now clears in
  batches of 15% of the window at every size, as gaiapy does, so a long turn with a
  small model's full tool list no longer overflows before the first batch forms.
- **gaiacpp stops turning away commands that only glance at a small table.** It
  still sends a script that works on a small CSV to `file_read` first, but no
  longer refuses a command that prints the table beside other files, or one that
  checks a table written earlier in the same turn.
- **Developer mode runs only on `fireworks.deepseek-v4p1-flash`.** Fireworks no
  longer serves `fireworks.deepseek-v4-pro-0813`, so the model gate drops it.
- **Cloud runs on `fireworks.hy4-flash` until you pick another model.** It
  matched DeepSeek V4.1 Flash on GAIA's agent task benchmark at a fraction of
  the cost, so it now leads the recommended Fireworks models, and gaiacpp's
  `--provider fireworks` uses it when no model is named.

### Fixed

- **A request to remember or forget is done or declared undone, never faked.** On the
  NPU build of Gemma 4 the model answered "I have remembered that…" and "I have
  erased everything…" without calling a memory tool, so nothing was saved or erased.
  gaiacpp now saves the statement or erases memory itself when the user's words asked
  for exactly that, and otherwise corrects the reply to say nothing was saved or
  erased (#10983).
- **gaiacpp on a compact model can forget.** On Gemma 4 E4B and the other
  compact-tier models, `forget` and `forget_everything` were left out of the
  tool set, so "forget everything you know about me" ran nothing and the model
  said memory was cleared while every fact, private ones included, stayed in
  `memory.db`. Both tools are now offered on every tier; `update_memory` stays
  off the compact tier, where `forget` then `remember` replaces a fact.
- **gaiacpp stops asking about ordinary commands that only read.** A search such
  as `grep "a\|b" notes.txt`, `2>/dev/null` right before a `;` or `|`, `sort` with
  ordering flags, `uniq` with no file, and `sed -n '1,5p'` now run without a card
  inside the chat's folders. An unattended `-p` run no longer ends at the first
  one. Forms that can write a file or run a program (`sort -o`, `uniq in out`,
  `sed -i`) still ask, and so does reading a key or `.env` file.
- **A chat that opens a page in the live browser can click on it.** On a local model
  the agent could be given the tool that opens a page but not the ones that click and
  type, so it said it had no way to press a button. They now come together. A page read
  in the browser is also no longer fetched a second time, which replaced a good answer
  with a refusal on a local address.
- **gaiacpp gives a hosted model its provider's context window.** A cloud model
  (`fireworks.…`, `amd.…`, or one Lemonade routes to a provider) now runs at the
  window Lemonade's catalogue lists for it, so a 200K model gets 200K and a 32K
  model gets 32K instead of a flat 131,072. 131,072 is used only when the catalogue
  lists none, and `max_context_tokens` caps it. A window you set still wins.

## [0.3.13]

Requires the `gaia` Python CLI 0.28.0+ on `PATH`, released with GAIA 0.28.0.

### Added

- **A running command shows what it prints.** While a shell command runs, a
  `status` with phase `command_output` carries its last few lines in `lines`,
  masked like its result, so a client can show them on the call's row.

### Changed

- **The context meter shows what Lemonade holds, during the turn.** `context_usage` now
  follows every model call, not just the turn's start, and when Lemonade counts the
  request (its `x_lemonade_context`) `used` is that count, prompt plus reply with any
  thinking sent back, against the window one request gets on the server. The new
  `measured` field says so; `thinking` and `other` (chat formatting and what else the
  estimate cannot itemize) join the parts. Other servers keep the estimate. On a
  Lemonade that runs requests in parallel, the window GAIA fits a chat to on your own
  server is one request's share.

### Fixed

- **Work happens in the folder you allow.** Once a chat is granted one of your
  folders, file search and the shell work there instead of `~/.gaia/documents`.
- **No repeated keychain prompts on macOS.** The connections vault reads its key
  from the keychain once per process instead of on every lookup.
- **A context size picked in Settings sticks.** A reload you start from Settings
  loads the model at the size Settings shows.
- **Leftover model servers are cleaned up on Windows.** After Lemonade crashes,
  every llama-server it left behind is stopped, even on a reused process ID.

## [0.3.12]

Requires the `gaia` Python CLI 0.28.0+ on `PATH`, released with GAIA 0.28.0.

### Changed

- **The context meter counts a chat's summary, not the turns it replaced.** Once older
  turns are summarized, `context_usage` (and `final.context`) measures what the next turn
  replays: the summary plus the turns after it. The summarized turns are reported in the
  new `turns_summarized`, not in `turns_hidden`.
- **Long tool-heavy turns no longer run out of context on local models.** Once a turn's
  prompt passes half the loaded window, older tool results are archived out of it in one
  batch, each leaving a stub that names the `read_tool_output` call that reads it back;
  the latest steps stay whole. On by default for local models in both harnesses
  (`context_eviction: auto`); `GAIA_EVICT_THRESHOLD`, `GAIA_EVICT_KEEP` and
  `GAIA_EVICT_MIN_BATCH` set absolute limits instead.
- **gaiacpp remembers what earlier turns read.** An archived tool result now leaves its
  key lines in the conversation (the first line, then lines with numbers, headings and
  declarations), so many follow-up questions need no second read. Earlier turns keep
  those lines instead of being dropped when a chat outgrows the window. A stored result
  of a file that has since changed is refused as out of date, so the agent reads the
  file again. Windows of 16K or less archive in larger batches.
- **Your own Lemonade keeps its window.** On a Lemonade Server you run yourself, the
  agent now fits chats to the window the model is loaded with and never reloads your
  model at its own size.

## [0.3.11]
### Added

- **Older turns are summarized instead of dropped (contract 2.34).** A long
  chat used to lose its oldest turns once it outgrew the model's window. A
  `/query` that sends every turn with `turns_complete: true` and a `session_id`
  now gets them folded into one summary: the user's questions quoted word for
  word, plus the model's notes on what happened. The summary stays
  byte-identical until the next fold, so cached turns stay fast, and a fold the
  agent sees coming runs after a turn instead of before the next one. On by
  default and never in Light mode; `history_compaction` in
  `~/.gaia/config.json` (Settings › Memory in the Agent UI) turns it off, and
  `GAIA_HISTORY_COMPACTION=on|off` overrides both.
- **`gaiapy -p` runs one headless turn on the Python agent.** `gaia -p` now
  runs the native `gaiacpp`, so the Python agent's binary takes `-p` (or
  `--print`) itself, with every `gaia -p` flag that isn't `gaiacpp`'s own
  (`--mcp-config`, `--config`, `--cwd` and the like). It is the same as
  `gaia -p --harness gaiapy`. Any other argv selects the stdio or HTTP
  transport as before.

### Fixed
- **`GET /v1/gaia/init` no longer calls a running Lemonade "not reachable".**
  A server that answers its model list with an error, such as a 401 from a
  mismatched `LEMONADE_API_KEY`, is reported as running, with the HTTP status
  and what to fix in `hint`.

- **Light mode summarizes long chats too.** It used to drop a long chat's
  oldest turns, so the small PCs that pick it forgot early facts. Older turns
  are now folded into a summary in every harness mode, at the cost of an
  occasional summary call; `history_compaction` still turns it off.


- **A "no" to a call outside the chat's folder no longer ends the task.** A
  chat working in a folder now keeps its helper scripts and downloads in
  `.gaia-scratch` inside it (ignored by git, removed when the chat closes)
  instead of the system temp folder, so using them asks nothing about a path
  outside the chat. When you decline a call that reached outside the folder,
  the agent is told to do that step inside it rather than stop.

### Changed
- **SKILL.md names Qwen4-35B-A3B as the large default.** `gaia init` now picks
  `Qwen4-35B-A3B-GGUF`, replacing Qwen3.6-35B-A3B, on a 64 GB+ Strix Halo or a
  48 GB GPU (Lemonade 2026.50.3+).

- **Windows sidecar shutdown runs System32's `taskkill`.** The tree kill used
  to launch `taskkill` by bare name, which Windows looks up in the working
  folder first. It now runs `%SystemRoot%\System32\taskkill.exe` and says so
  when that can't be found.

- **Six more tools ask before they run.** `take_screenshot`, `read_clipboard`,
  `write_clipboard`, `list_windows`, `open_url` and `search_documentation` now
  need approval when GAIA starts them on its own, and are refused where nobody
  can answer. A message that plainly asks for the action, or names the exact
  address `open_url` opens, is the approval; "always" covers the tool for the
  rest of the chat, and Full access never asks. `search_documentation`
  runs a pinned Context7 release, and screenshots GAIA saves on its own are
  removed after 7 days, keeping at most 50.

- **Browser address checks fail closed.** A navigation whose safety check
  itself fails is refused with an error instead of loading.
  `GAIA_BROWSER_ALLOW_PRIVATE` now opens only loopback and private LAN
  addresses; link-local, multicast and reserved addresses and blocked ports
  stay refused, and GAIA logs once when it is set.

- **More calls ask before they start something that runs later.** The first
  `browser_open` in a chat that would use a saved sign-in for a site asks once
  for that site. `download_file` asks before saving a file that runs on its
  own later (`conftest.py`, `.envrc`, git hooks, `.vscode/tasks.json`, shell
  profiles). While a loaded skill grants `python` or `pytest`, Accept edits
  asks before writing `.py` and pytest config files. A message that names the
  file or address is the approval, and Full access never asks. Loading a skill
  with command grants now says which programs it runs unasked
  (`command_grants` in the `load_skill` result).

- **Chats can expire.** `chat_retention_days` (off by default) deletes chats, TUI sessions
  and messaging transcripts older than that many days.

- **A web call carrying private text asks first.** After a request reads mail, memory,
  past chats, the clipboard, documents, a connected service or a file outside the chat's
  folders, a search, fetch, typed text or MCP call that holds text from that read (also
  encoded or split across calls) asks, with the source in `risk_note`. Calls the user's
  message asked for, text the user typed and Full access never ask; other web calls are
  unchanged.


- **Cloud chats get the provider's window.** A chat on a cloud model used to fit
  its history to GAIA's 64K local window; it now uses the window the provider
  lists for the model, up to 256K.

## [0.3.10]

Released with GAIA 0.27.2, and requires the `gaia` Python CLI 0.27.2+ on `PATH`.
Rebuilt from 0.3.9's code with `opentelemetry-api` held below 1.46, which breaks FastAPI's request handling.

## [0.3.9]

Built for GAIA 0.27.2; superseded by 0.3.10 before the core release.

### Changed

- **The Linux binary no longer ships libquadmath or libgfortran.** Memory,
  document and code search now run on numpy instead of faiss-cpu, whose Linux
  wheel carried those GCC Fortran runtimes. Rankings are unchanged, and a code
  index built by an earlier version converts on first use without
  re-embedding. The freeze fails if either library comes back.
- **A new chat starts about 45 s sooner once memory has changed.** Each chat
  rendered the memory section of its system prompt afresh, and on Gemma-4 any
  change there made the model re-read the whole ~19K-token prompt, tool
  schemas included. New chats in the same agent process now reuse the section
  for up to an hour; what was learned since still reaches them through
  per-turn recall, and a memory forgotten, edited, marked sensitive or moved
  anywhere (including the Memory page) is never shown from the shared copy.

### Security

- **A folder's own `mcp_servers.json` loads only once you trust the folder.**
  Starting GAIA in a cloned repo used to start whatever MCP servers that repo's
  `./mcp_servers.json` listed. The file is now read only from a folder you
  trust (`gaia project trust add`) or the running script's own folder; anywhere
  else it is skipped with a warning naming the command, and the agent's MCP
  status says it was skipped. `~/.gaia/mcp_servers.json` and an explicit
  `--config` file load as before.

### Fixed

- **Transcribing a long recording no longer fails after the transcript is
  done.** The binary separated voices in its own process, which froze the
  agent for the whole step (minutes, on an hour-long video), so the stream
  went silent past the relay's idle timeout and the turn was cancelled. Voice
  separation now runs in a relaunch of the binary, as it already did from
  source, and Stop still ends it at once.
- **The published contract names `final.skipped_tools` and the `speed`
  event.** `final.skipped_tools`, which lists the gated tools denied on a
  `surface: "cli"` run that still reached an answer, is now documented in
  `SPEC.md`, `SKILL.md` and `README.md`. The `/query` stream description in
  `openapi.gaia.json` now lists the 2.33 `speed` event and
  `final.skipped_tools`, so generated clients see both.
- **The first Agent UI message no longer re-reads the whole prompt.** A `/query`
  with `surface: "agent_ui"` changed two lines of the system prompt, so the
  start-up warm-up's read was thrown away and a local model read ~10K tokens
  again: two minutes for "Hi" on a small GPU. The Scheduled tasks line now
  travels with the first user message, and every `surface` shares one system
  prompt. The log's new `PROMPT_PREFIX` lines say, per chat, how much of the
  prompt the model reused, and warn with what changed when it could not.

## [0.3.8]

Released with GAIA 0.27.1, and requires the `gaia` Python CLI 0.27.1+ on `PATH`.
The agent follows the Light, Balanced and Full feature modes, answers questions
about the GAIA app from its own guides, and keeps a `gaia -p` answer reached
after a denied step. File search, spreadsheets, shell approvals and image
reading on the NPU each got a fix, and the Linux binary drops two LGPL libraries.

### Added

- **A skill named anywhere in a message runs, as in Claude Code.** A
  `/<skill-name>` command only ran at the start of a query, so "rewrite this
  with /humanizer" was sent as plain text. An installed skill named as a whole
  word anywhere now runs; the first one named wins, and a command later in a
  sentence stays in the request. Paths such as `/tmp/x.txt` and URLs still
  never match.
- **Live writing speed (contract 2.33).** While a local model writes, the
  stream carries `speed` events, `{ tokens, ms }`, at most twice a second, so
  a client can show how fast the answer is being written before it ends. Only
  llama.cpp's GGUF builds send them, since only there is each streamed delta
  one token; cloud models never do.
- **A model server that lost its cloud key says so.** When GAIA's model server
  had no key for the cloud provider, the turn ended with "the cloud request
  failed without an error code". It now says the server lost its connection to
  the provider and how to reconnect it.
- The agent follows Settings › Features (`harness_mode` and `harness_parts` in
  `~/.gaia/config.json`): a part that is off is not built and its tools are not
  offered. With memory off the memory store never starts, so the embedding
  model is not loaded for it. With no mode chosen, GAIA picks one for the PC:
  by installed RAM (up to 16 GB Light, up to 32 GB Balanced, more Full), Light
  for Qwen3.5 2B on a PC with up to 32 GB, and never below Balanced when chat
  runs on a cloud model. Image reading is a part too, and a change applies
  from the next message.

### Changed

- **A short menu names the MCP tools a turn doesn't list yet.** A local model
  starts on its most-used tools, so connected MCP tools wait for a turn that
  needs them, and a model that only sees declared tools had no way to know they
  existed. The prompt now ends with one line per server naming them and
  telling the model to call `search_tools`: 72 to 148 tokens for 1 to 5
  servers of 5 tools (`python -m gaia.eval.tool_cost --mcp`, proxy tokenizer).
- **The `linux-x64` sidecar no longer ships ALSA (LGPL).** Speaker labelling
  loads the system `libasound.so.2` instead. Desktop distros already have it;
  on one without it, transcription still works and the speaker-labelling error
  names the package to install (`libasound2`, `libasound2t64` on Ubuntu 24.04+,
  or `alsa-lib`).

### Fixed

- **`gaia -p` on an installed GAIA keeps an answer reached after a denied
  step.** A `surface: "cli"` run nobody can answer used to end at the first
  gated tool with a failed refusal. Now the call is denied and the agent goes
  on: if a later tool call succeeds, `final` keeps the answer with a note
  naming the skipped step; if none does, it is still `failed: true` with the
  refusal. Other surfaces are unchanged.

- A one-shot run with `no_skills` now tells the model skills are off, as
  `gaia -p --no-skills` does, so it stops searching the disk for skill files.
  With `no_web`, the model is also told to say it can't look an answer up
  rather than search this PC for it.
- **Questions about the GAIA app are answered from its guides.** Asked "how do
  I turn on dark mode?" or "what does full access mean?", the agent used to
  answer from the model's memory and describe menus the app doesn't have. A
  new `app_help` tool returns the matching sections of the app's own guides
  (the desktop app's in the Agent UI, the terminal app's in the TUI). In the
  Agent UI its `tool_result` carries `render: "app_help"`: names of controls
  and places the app draws as a switch, a choice or an **Open Settings**
  button. The agent has no tool that changes a setting, and settings that
  widen what it may do are offered as a button into Settings only.
- **The terminal app is answered as the terminal app over stdio.** The stdio
  agent the TUI starts now runs with `surface: "tui"`, as the daemon transport
  already sent. `app_help` answers from the terminal app's guide, and a mail or
  calendar tool that needs an account says to connect it in the desktop app
  under Settings › Connectors instead of giving a `gaia connectors` command.
  Another launcher names its front-end in `GAIA_AGENT_SURFACE`; the Slack,
  Discord and Telegram bridge sets `messaging`, so phone users are not given
  terminal keys.
- **The Linux binary no longer ships LGPL libkeyutils.** It came in only
  through the stdlib `nis` module (deprecated, removed in Python 3.13), whose
  NIS support links Kerberos. `run_python` scripts that `import nis` now get an
  `ImportError`; TLS, `hashlib` and `sqlite3` are unchanged. The release build
  fails if libkeyutils comes back, and its smoke test now makes a verified
  HTTPS request from inside the binary on every supported distro.
- **`find_files` stops sooner and doesn't pass off a cut list as a count.**
  A file named in full that sits in the chat's folder is returned without
  walking the rest of the home folder, and a list cut at its limit says
  "more than 25" instead of reading as a total.
- **A spreadsheet whose first row may be data is flagged.** A CSV or TSV whose
  header looks like numbers gets a note to check it, with totals unchanged,
  and `.tsv` files can be uploaded and indexed with their columns intact.
- **A leftover `%VAR%` in a Windows `PATH` no longer gates every read.**
  Read-only commands such as `ls` and `git log` asked for approval every time
  on such a PC; they run without asking again.
- **`git checkout` and `git restore` can't overwrite edits unattended.** The
  path-overwrite forms are refused in an unattended run, as the forced forms
  already were.
- **Saves are judged right.** Generated audio saved where the user asked counts
  as the save, and an answer claiming every fact was remembered is rejected
  when one `remember` call was refused.
- **Gemma 4 E4B on the NPU reads images.** Picking it no longer turns image
  reading off in chats and document indexing.
- **Local only keeps web search.** It restricts which models run, and no longer
  switches off web search.
- **Document search ranks strong keyword matches near the top again,** and a
  damaged Word file gets a short "looks damaged" message instead of a parser
  error.
- **Agents built on the base `Agent` keep their own tools.** A second agent in
  the same process no longer rewires the first agent's tools to its folder.

## [0.3.7]

Released with GAIA 0.27.0, and requires the `gaia` Python CLI 0.27.0+ on `PATH`.
`gaia -p` now honours its time-limit, tool and permission flags on an installed
GAIA; finished work is no longer reported as untested, unsaved or unsourced; a
conversation can't read another's documents; and the agent can turn a document
into audio and drive the GAIA desktop browser pane.

- **Developer mode is a saved switch, runs on DeepSeek only, and can start a
  fix.** It is on with `developer_mode: true` in `~/.gaia/config.json` (the
  switch in both apps) as well as `--developer-mode`; `GAIA_DEVELOPER_MODE`
  (`1` or `0`) overrides the saved value. The engineering skill and tools load
  only on `fireworks.deepseek-v4p1-flash` or `fireworks.deepseek-v4-pro-0813`,
  and each tool refuses after a switch to another model. Two tools are new:
  `start_gaia_fix` runs a coding agent in a git worktree of GAIA's source after
  the user approves, and `gaia_fix_status` reports its result.
- **The coder and the tool set are saved choices.** `start_gaia_fix` with no
  `coder` uses `developer_coder` from `~/.gaia/config.json` (`gaia` or
  `claude-code`), and GAIA fixes on `developer_coder_model`. `feature_tier`
  (`full` or `compact`) in the same file forces one tool set for every chat
  model while developer mode is on, as `GAIA_FEATURE_TIER` does; the environment
  variable outranks it, and
  a chat rebuilds its agent when the saved value changes.
- **Flipping the Developer mode switch mid-session takes effect once.** A chat
  rebuilt for the change used to keep the launch's value, so it rebuilt on
  every later turn and never followed the switch. `--developer-mode` now pins
  developer mode for that launch; without it, each rebuilt agent reads the switch.
- **"Fix that" in an installed build says so before asking for approval.**
  `start_gaia_fix` refuses at once when GAIA has no source checkout to fix,
  and says to run GAIA from a clone.
- **GAIA as the coder runs with full access.** Guarded, its shell refused test
  runners, so a fix could not be checked; it now gets the reach `claude -p`
  already had as the other coder, which is also what the `gaia-fixes` eval
  measured.
- **`gaia -p` flags work on an installed GAIA (contract 2.32).** There the
  turn runs on this sidecar, which had no way to take a time limit, a tool
  restriction or a permission override, so `gaia -p` refused them and a
  headless run could not write a file at all. `/query` now takes
  `time_limit`, `disallowed_tools`, `no_web`, `no_skills`, `skip_permissions`
  and `full_access` for a one-shot run: they are a `422` beside a
  `session_id`, so no chat inherits them, and the permission fields need a
  caller token. `final` adds `time_limit_reached` and `withheld_tools`. A
  gated tool refused on a `surface: "cli"` run now names the flag that allows
  it, not "a surface that supports confirmation".
- **The same `gaia -p` flags work when the agent is `gaiacpp`.** Before, with
  `flagship_agent` set to `gaiacpp`, `gaia -p` refused every one of them, and
  its remedy (switch the setting to `gaiapy`) left the running agent on
  `gaiacpp`, so the next run was refused again. `gaiacpp`'s `/query` now takes
  the six fields with the same rules and `final` fields. It still reports
  contract 2.27 and lists them on `/version` as `capabilities.one_shot_fields`,
  which `gaia -p` reads. On `gaiacpp` the time limit stops the turn without
  warning the model first, and an unmatched `disallowed_tools` glob is an
  in-stream `error` of `status` 400.
- **Running the program it just wrote counts as testing it.** An answer that
  said "tested" was sent back unless a test runner had run, so on work with
  no test suite the agent re-ran its program and the answer still ended with
  "no test run is recorded". A successful run of a file written that turn,
  after the write, now backs the claim — through wrappers like `timeout` or
  `uv run`, and for a binary only when it was rebuilt after the last edit.
  Syntax checks (`node --check`, `php -l`, `bash -n`) and a same-named file
  elsewhere don't count.
- **A turn that recovered from a cut-off reply is no longer reported as failed.**
  A reply that hit the output-token limit was asked to continue and the turn
  went on to answer, but the turn still ended with `status: failed`, and
  `gaia -p` exited 1. Only a turn that gives up on cut-off replies fails now.
- **Docs: Ask and Accept edits refuse deletes, they don't ask.** A delete the
  shell would otherwise ask about is refused with no approval card; only Full
  access runs it. The SPEC and guides now say so.
- **A call the user denied is not asked about again in that chat.** Retrying
  the exact call, even one that changes nothing such as `echo`, is refused
  without a new approval prompt, and the agent says it was declined. It is
  asked about again once the user asks for it ("run it again", "try it once
  more", "I changed my mind", the same in another language, or naming the
  command) or clears the conversation.
- **A follow-up in a research chat answers with its own result.** With
  research on, a later turn that did a task — writing a memo with
  `/office-docs` — did the work, then answered with the earlier research
  report: the citation check sent its short answer back for citing none of the
  pages read, and the model re-sent the old report. An answer must now cite a
  page only when its own turn read one; links it does cite are still checked
  against every page read in the conversation.
- **The session panel no longer keeps listing a file as approved after its
  agent is gone (contract 2.31).** A chat's "Files GAIA can reach" could
  keep showing a file as approved after the agent that held that approval —
  evicted, or lost to a sidecar restart — no longer existed. `final` and
  `error` now carry `session_created: true` when the sidecar had to rebuild
  the turn's agent, so a client can drop exactly the approvals that predate
  this turn and keep any the turn's own prompt just granted.
- **The sidecar always runs with a caller token.** `startSidecar`,
  `spawnSidecar` and `gaia serve` now mint a token for each start, hand it to
  the sidecar in a `0600` file, and return it as `authToken` (`gaia serve`
  prints the file's path). They used to mint nothing, which left the sidecar
  with its token check off. A sidecar started with no token now refuses to
  start; a developer running one by hand sets `GAIA_SIDECAR_ALLOW_NO_TOKEN=1`.
- **An "always allow" label can't pass one name off as another.** `always_scope`
  and `always_label` now also write joiners, direction marks, tabs, line breaks
  and variation selectors as `[U+XXXX]`, so `inv` + U+200D + `oice.txt` no longer
  reads as `invoice.txt`. A `needs_confirmation` `summary` does the same for a
  path, URL, id, folder or project root, and keeps such a value on one line
  even when it holds a line break. Prose such as an event's description keeps them.
- **Small models are held to what they actually did.** On a PC with 16 GB of
  RAM or less the default is now Qwen3.5 2B (Qwen3.5 4B on an 8 GB GPU), and
  their answers are checked: a plain one-sentence request to remember one fact
  now makes the save when the model skips it, other missing memory saves are
  named, a garbled answer is retried once, and a skill folder the user asked to
  add is captured when the model skips it (the approval prompt still applies).
  The forced save is limited to a short ASCII sentence with no credential,
  negation or second clause; every other request is left to the model. Both
  models are on the `compact` feature tier, like Gemma 4 E4B.
- **MCP servers added by hand stay on for GAIA after an upgrade.** A server in
  `mcp_servers.json` used to disappear from GAIA's tools after upgrading to
  0.27.0, with no way to turn it back on. A user-added server is now on for
  `installed:gaia` until you switch it off in Settings > Connectors or with
  `gaia connectors activations deactivate`. Catalog connectors are still off
  until activated, and other agents still need an explicit activation.
- **A file an answer only cites is not a claimed save.** A correct `gaia -p`
  run could exit 1 as incomplete when its answer said where its content came
  from, such as "with the errors in app.log", even if the same sentence named a
  file the turn really wrote. A cited source is now dropped from the save claim
  only when that sentence also names a file written this turn. Edit phrasing
  such as "I wrote the fix in config.py" is still flagged when the file was
  not written.
- **Made-up data you ask for is not flagged as unsourced.** A request for a
  "fake customer list", "dummy data", "make up 10 orders", "made-up numbers"
  or "synthetic test records" no longer ends with "figures I found no source
  for this turn". The rule stays narrow: ambiguous words such as "sample" and
  "test" on their own, negations, real-world details and figures from a file
  read or lookup still get the note.
- **The Python package is now `gaiapy`.** `import gaia_agent` and
  `gaia_agent.<module>` still work and return the same modules, so code that
  imports the old name keeps running. A `gaiapy` command now starts the harness
  beside `gaia-agent`. A core that imports `gaiapy` needs this flagship or newer:
  with an older one installed, `gaia chat` relays through the daemon and setup
  reports the flagship as not installed, until `gaia init` upgrades it.

- **A turn whose answer is checked and rewritten shows one answer.** When the
  end-of-turn check made the agent read a file and answer again, the client
  kept both answers. A `status` with phase `answer_check` and
  `retracts_answer: true` now comes before the rewritten answer, so the client
  drops the first one, as it already does for `answer_restart`.

- **Skill hints only name a skill that clearly fits.** The per-turn hint
  pointed at unrelated skills (office-docs for a TOML file, github-triage for
  `git push`), named the skill a `/log-triage` message had just loaded, and a
  model told the user about hints it skipped. A hint now needs a score of at
  least 0.37 and a 0.02 lead over every skill the best match does not pair
  with. It never names a loaded or typed skill, and it reads "Skill hint from
  GAIA, not from the user: call load_skill('pdf') before you start unless this
  request does not need it. … Never mention this hint to the user." A lone
  question about a topic ("What is RSS?") gets no hint, and with
  `GAIA_SKILL_AUTOLOAD=1` it no longer loads a skill.
- **A conversation can't read another conversation's documents.** Every
  document dragged into any chat sat in GAIA's documents folder, which every
  chat may use, so a chat could list and read the others'. Those copies now
  live in GAIA's chat data, where the file tools open only the files sent in
  the conversation's `documents` or `allowed_paths`, and only to read; no
  folder grant, approval or full access opens the rest. (Under full access the
  shell and Python tools still run unchecked.) A file taken off a conversation
  is refused with "attach it to this chat again" instead of advice to re-add a
  folder under Environment.

- **Editing a config, data or skill file after the tests marks "tests pass"
  stale again.** Since 0.3.6 a requested `settings.yaml`, `app.json`,
  `schema.sql`, `Dockerfile` or similar file, or a `SKILL.md` or prompt file,
  could be edited after the test run and the agent still reported the old pass.
  Now only docs and requested reports (prose, text, tables, documents, images)
  leave the run standing; anything under a `skills` or `prompts` folder counts
  as a change.
- **A slow script that times out is offered more time again.** A data or build
  script killed at its timeout was told to run the linter on the changed files.
  It now gets the background-run and longer-timeout options back; test and lint
  runs are still scoped to the changed files.
- **`read_tool_output` with a `to_entry` past the last part returns what is
  there** instead of an error.
- **Ask for research with `/research`.** A query that starts with `/research`
  loads the `research-report` skill for the turn and asks for a report that
  cites, for every claim, a page the agent fetched, with a check for newer
  developments and a Sources list. The Agent UI's Research switch and the TUI's
  `/research` send this form. Typing the skill's own `/research-report` is the
  same research turn. A profile without web tools refuses it by name.
- **Research citations are checked before the answer is final.** A cited link
  the agent never fetched, or one that matches no search result or page (a
  retyped link), goes back to the model once to fetch or drop; any left is
  listed under the report.
- **`research-report` 1.1.0.** The whole cited report now goes in the reply
  (not only in a saved file), encyclopedias lead to primary sources instead of
  standing in for them, long pages are read with `find`, anything that can
  change gets a search for newer developments, and a refused web search is
  stated in the report.

- **Skills fit the model's context window.** On a 64K local model, two or
  three loaded skills and their tools took each request from ~23K to ~40K
  tokens and the model followed its instructions less well. Loaded skill
  bodies now share 5% of the window (1,000 to 6,000 tokens: ~3,300 at 64K,
  6,000 at 120K and up), and auto-load uses the same budget. Over that, the
  skill loaded most recently or most relevant to the request is shown in full
  and the rest as one line each, with how to bring one back. A summarized
  skill keeps all its tools, so only the text shrinks. On a 64K window or
  smaller, at most one skill auto-loads per turn; large windows keep two.
- **Clearing a conversation forgets its "always" answers.** `/clear` in the
  terminal UI, `clear_history` from a host, and `/reset` in `gaia chat` used to
  keep them, so a command approved "always" in the cleared chat still ran
  unasked in the next one. Now the same command asks again. Other sessions keep
  their answers, and full access and loaded skills are unchanged.
- **Resuming a conversation forgets the current one's "always" answers.**
  `/resume` in `gaia chat` kept them, so a command approved "always" in one
  conversation ran unasked in the one resumed after it. The resumed
  conversation now starts with none. A resume that fails (unknown or unreadable
  session) leaves the current conversation and its answers as they were.
- **Code that names a credential folder or reads a credential file is refused before it runs.**
  `run_python`, `execute_python_file` (the script and its arguments) and a shell
  line that hands code to an interpreter could open `.env` or files inside
  `~/.ssh` after one approval, though the file tools refuse them outright. Such
  code is now refused before the prompt, whatever "always" was granted, and the
  prompt for a code tool says GAIA checks the code's text, not what it does when
  it runs. A credential file is refused only when the
  code reads it; code that writes or only names one runs. `execute_python_file`
  pointed at a credential file itself, or at a
  path no approval can grant, is refused the same way: no `needs_confirmation`
  is sent for it and the file is never read into one.

- **An "always allow" label can no longer read reversed.** `always_scope` and
  `always_label` name a file or skill the model chose, and a name holding a
  right-to-left override or a zero-width character was sent raw, so a button
  built from it showed `invoice<U+202E>txt.exe` as a name ending in `exe.txt`.
  Both now carry such a character as `[U+XXXX]`. The grant still covers the
  real file.
- **The terminal UI can show the plan and how full the context is.** Over
  stdio, a planned turn's `status` now carries the plan and its current step,
  and every recorded turn is followed by the `context_usage` event the HTTP
  server already streams, measured for the next message.
- **Generated music and sound effects can be saved into a folder of the
  user's.** `generate_music` and `generate_sound_effect` take `save_to`, an
  absolute folder or a new `.wav` path, and write a copy there as
  `saved_to`; the original stays in GAIA's audio folder as `audio_path`, so
  the chat still plays it. Relative paths, missing folders, existing files and
  places the write policy forbids are refused before anything is generated.
  The track is listed under the session panel's Outputs, and the work log
  reads "Composing 30 s of music" or "Generating a 3 s sound effect".

- **The sidecar no longer crashes on a busy Windows PC.** It died with an access
  violation in Python's `_wmi` module when a WMI query timed out. It now reads
  OS and CPU facts without WMI.
- **Full access runs any command.** It used to refuse a program outside a
  short developer list (`pip`, `where`, `rmdir`, `gaia`, a program given by its
  full path), a package install outside a virtual environment, a path outside
  the allowed folders, a credential file and `gaia skill`, and one refused
  delete then blocked later Python for the rest of the request. Now
  `run_shell_command` and `run_python` run what they are given: any program,
  `rm` included, any shell syntax (loops, conditions, several lines), any
  folder. `POST /v1/gaia/sessions/{id}/bypass` gives an HTTP session the same
  full access, so an Agent UI chat's Full access no longer asks before a gated
  shell command; a sidecar started without a caller-auth token refuses to turn
  it on (`403`). A call you declined stays declined, and calendar changes and
  outgoing mail still wait for you. The other modes are unchanged.
- **Every chat on a PC embeds with one embedder, the GPU one.** The embedder
  was chosen per session, so a chat on the other device could clear all of
  memory's vectors. It is now one per PC, on an NPU PC too: FastFlowLM's NPU
  embedder (`embed-gemma-300m-FLM`) ranked text no better than chance on
  FastFlowLM 1.0.7, so `gaia init --profile npu` downloads the GPU embedder
  instead. A choice saved in Settings › Memory reaches open sessions on their
  next turn, keeping the conversation and loaded skills.
- **`gaia -p --time-limit` uses the time it is given.** One slow step made the
  agent stop with minutes left, so a found answer often never reached the
  requested file. It now stops two typical steps short of the limit, is always
  warned first, and its closing step may run one last tool call, so a final
  write lands. Every model call is capped to what the time left allows, and a
  call still running past the limit is abandoned with the result still
  reported. Qwen's `<function=…>` tool-call text now runs as a call instead of
  being shown as the answer. The agent is told the time used at 25% and 50%,
  its last tool call may run for half of the time left instead of being
  refused, and the 70% warning no longer invites it to rewrite a finished file
  or put caveats inside one. The time kept back is never more than a quarter
  of the limit, so one long early step no longer ends the turn near its
  halfway point, and the answer after a time-limit stop is a short summary (at
  most 2,048 tokens) that names files instead of repeating them.
- **`gaia -p` can download a local model that is not on disk yet**, then
  answer with it, instead of refusing the run. It asks first, on stderr, with
  the model and its size (`Download it now? [y/N]`); only `y` or `yes`
  downloads. Where nobody can answer (a script, a piped prompt, redirected
  stderr) nothing is downloaded and the run exits 1 naming `--yes` (`-y`),
  which agrees in advance. The progress goes to stderr: a bar with percent and
  downloaded/total size on a terminal, one plain line every 10% in a pipe or
  log file. stdout still carries only the answer. Ctrl+C at the question or
  during the download exits 130; a failed download exits 1 with the reason.
- **The agent can turn a document into audio.** Ask it to dictate a PDF, Word,
  Excel, text or Markdown file ("turn this PDF into audio", "read report.pdf to
  me") and the new `dictate_document` tool records it with the local Kokoro
  voice into an MP3 (or WAV), with a player in the Agent UI and the audio card in
  the terminal app. It reads the document exactly as written, or rewrites tables,
  charts, footnotes, web addresses and reference codes into spoken sentences;
  `form="auto"` picks, and the result says which and why. A rewrite is saved next
  to the audio as `<name>.script.md`, and every number in it is checked against
  the document first: a rewrite that states a figure the document does not is
  asked for once more and then refused, never recorded. Long documents record piece by piece with
  progress shown, one dictation covers about two hours of audio (120,000
  characters), `pages="3-10"` picks PDF pages, and a longer document is refused
  with the page range that fits. A scanned PDF without a text layer is refused.
  English voices only; it never downloads the voice model mid-chat. A new bundled
  skill, `dictation`, tells the agent when to ask and how to report; the
  registered tool count goes from 105 to 106 and the tools gain a `speech` bundle
  (`text_to_speech`, `dictate_document`) that `text_to_speech` moved into from
  `desktop`.
- **`text_to_speech` keeps a playable copy and can write MP3.** The audio now
  always stays in GAIA's audio folder, so a player appears in the Agent UI even
  when you save to your own folder, and `output_path` may end in `.mp3` as well
  as `.wav`.
### Changed

- **A file a skill's tool saves counts as saved.** A deck or report written by
  a skill tool existed on disk, yet the turn ended "incomplete" with "No
  successful write to `deck.pptx` is recorded for this turn", because the
  completion check only knew the built-in write tools. A write made through
  `gaia.skills.context` (`check_write`, `open_write`) is now on the same
  record once the file has really changed, and so is a file whose path a
  tool's result reports and that changed during the call.
- **A built file gets one short self-check, not a second pass over the
  work.** On long local-model tasks a requirement the request stated was
  dropped (a tab, a chart, a length limit), an implausible result went out
  unquestioned, or a duplicate input row reached a total. A turn that built a
  document or data file is now asked once, in a few lines, to mark each
  stated requirement met or not and to answer three plausibility questions;
  figures are checked against sources only in prose that quotes them. With
  nothing wrong it costs one short model step and the answer is unchanged.
  Slide counts, named tabs, word limits, empty files and wrong extensions are
  checked in code and raised only when wrong. The check shrinks or is skipped
  when a time limit is nearly used up, never ends a finished turn
  "incomplete", logs each firing (`[check:self]`), and is turned off with
  `GAIA_AGENT_SELF_CHECK=0`.
- **Finished work is no longer reported as unfinished or unsourced.** A turn
  whose file exists ends `success`; a file not read back after its last
  change is a "Not checked:" line in the answer, listed in
  `completion_caveats`. A skill's check tool that opened the file has read it
  back, and so has a full read followed only by in-place edits. A check tool
  that returns findings (`"status": "errors_found"`, `"ok": false`) is a
  successful call, not a tool error. Figures in a file a script or tool built
  are no longer listed as "figures I found no source for" unless a call typed
  them.
- **A loaded skill's tools stay on the tool list, and `load_skill` says
  which ones.** A skill loaded by a skill set, or by any agent that picks
  its own tools each turn, could name tools the model was never sent. Every
  loaded skill's tools are now listed each turn, whether or not its
  instructions are showing. The `load_skill` result lists the tools now
  callable (`tools_available`) and names any that are turned off
  (`unavailable_tools`) instead of reporting plain success, and the log
  records tools added mid-turn (`TOOL_LOADER ... "event": "admit"`).
- **Declining one tool call no longer ends the task.** A declined call told the
  model not to get the same result "another way" and to stop, so one refused
  script closed every other route to the work. The no now covers that action
  only: the same command, script, host or change to the same file is still
  stopped whichever tool carries it, and the model is told to carry on by
  other means and say what it could not do. A declined command covers what it
  named (`pip install pandas`, not every `pip install`), and a file a declined
  Python script would only have created is no longer off limits.
- **Office files are checked before they are handed over.** The bundled
  `office-docs` skill ships two tools that never write the file.
  `verify_workbook` recalculates a copy of an .xlsx (with LibreOffice when
  installed) and names every cell with `#REF!`, `#VALUE!`, `#DIV/0!`,
  `#NAME?`, a circular reference, a SUM/SUMIFS over text, or a criterion that
  matches no row. A workbook with errors returns `status: errors_found`, and
  one with typed totals and no formulas returns `no_formulas`. Without
  LibreOffice nothing is computed: findings that depend on a value are
  warnings, and the result tells the agent to compute the figures it reports
  with pandas and to say the formulas were not recalculated. `verify_document`
  confirms a .docx or .pptx is a real Word or PowerPoint file and counts its
  headings, tables, pictures, slides and charts. Text saved under a .docx name
  is an error that says how to build a real one. The skill also teaches real
  headings and tables in Word files and native charts.
- **The skill suggestion now tells the model which skill to load.** Local models
  ignored the old "skills that may fit this request" line: over 56 tasks one
  called `load_skill` on 3. The line now reads "Call load_skill('pdf') before
  you start: it covers this kind of request. Also consider: office-docs." It is
  still one line in the user's message, with the skills in the same order.
- **A skill that clearly fits the request can load before the turn (opt-in).**
  With `GAIA_SKILL_AUTOLOAD=1` or `skill_autoload=True`, the best match loads
  first when it scores at least 0.40 and is 0.03 ahead of every skill it does
  not pair with. The request then opens with "Loaded report-from-sources
  because it matches this request". Weaker matches are suggested as before.
  - Skills that pair with the best match no longer block it. A paired skill
    loads with it only when it scores 0.40 and is 0.03 ahead of every
    remaining skill itself; otherwise the request names it as "Also
    available". Two skills per turn at most.
  - Only trusted skills load this way: ones that ship with the agent, and hub
    installs at the `community` tier or above. A captured skill, your own
    skill and anything from a `.claude` folder stay suggestions.
  - A skill that grants a command-line program stays a suggestion in Ask mode.
    Under full access it loads, with a warning naming the program. Switch full
    access off and the skill is unloaded at the next turn.
  - The skill bodies in the prompt, plus the new one, must fit in the
    model's skill body budget (5% of its context window, 1,000 to 6,000
    tokens).
  - A skill unloaded earlier in the session is not auto-loaded again.
  - `GAIA_SKILL_AUTOLOAD_TAU` and `GAIA_SKILL_AUTOLOAD_MARGIN` (or
    `skill_autoload_threshold` and `skill_autoload_margin`) set the 0.40 and
    0.03.
  - If you turn it on where it cannot run (catalogue or suggestions off, fast
    mode, memory off, or an embedder other than `embeddinggemma-300m`), one
    warning says it is inactive and why.

  Off by default. On the held-out half of the labelled requests, 0.40 and
  0.03 measured precision 0.93 and recall 0.59.
- **Start a message with `/` and a skill's name to run that skill**, as in
  Claude Code: `/pdf turn notes.md into a report`. The agent loads the skill
  with the same checks as `load_skill` and follows it for the rest of the line.
  A name that is not an installed skill is sent unchanged. Over stdio, the
  model-state ping and `/skills` now carry the installed skills (`skills`), so
  the terminal UI can list them when you type `/`.
- **A command or snippet that starts a never-ending server is refused before it
  runs.** `run_shell_command`, `run_python` and `execute_python_file` used to
  wait on it until the turn timed out; they now return an error that says so and
  how to serve the folder instead. Code that only writes a server to a file still
  runs. Each live-browser result now starts with where it ran, such as
  `(headless browser)`.
- **A chat in GAIA desktop can drive the browser pane beside it.** A new bundled
  skill, `browser-pane`, adds nine tools that take a picture of the page, read
  its console and network logs, press keys, answer page boxes, change screen
  size, switch tabs, run several steps at once, run a short script on a
  localhost page, and start a project's dev server on 127.0.0.1
  (`browser-pane/dev_server`). The skill is offered only in a chat open in GAIA
  desktop with the pane, and its tools join the list only once it loads, so the
  registered tool count stays 105. `browser-pane/browser_eval` asks every time
  and shows the whole script; the others ask before a site not yet approved, a
  control that may not be undoable, or starting a server. Full access does not
  skip the script or a new server: a person still approves them, and a run with
  nobody to ask refuses them.

### Fixed

- A model added with `gaia model add` downloads by its id alone. A pull that
  did not stream progress sent no registration, so Lemonade answered "not
  registered with Lemonade Server"; it now sends the added model's checkpoint,
  recipe, vision projector and labels, as the streamed pull did.
- A model's size is no longer guessed from part of its name when GAIA has it
  on record: a 27B model added at 18.6 GB was reported as 5.0 GB, because
  "27B" was read as "7B".
- A reply that goes quiet partway through is requested again, up to twice,
  instead of ending the turn; the work done so far is kept either way.
- A file a script wrote and the agent then showed whole with `cat` counts as
  read back. Before, the answer still carried "has not been read back
  completely" and the turn was marked unfinished. The Windows ways of showing
  a file count too: `type`, `more`, and `Get-Content` or `gc`, on their own or
  inside `powershell -Command "..."`.
- A cloud model that spends a whole reply reasoning and returns nothing is
  asked for its lowest reasoning level on the next request, so the turn moves
  on; after a second such reply in one turn, that level holds for the rest of
  the turn. A turn now ends on its third cut-off reply in a row, not its third
  overall.
- In a `gaia -p` run the agent is told nobody can answer questions, so it
  settles an open choice itself and says what it assumed instead of ending on
  an offer to change it later.
- `run_python` runs a saved script by `path` (with optional `args`), so a
  script is written once, fixed with `edit_file` and run again instead of
  being typed out for every run. The call is checked and approved exactly as
  `execute_python_file` is. Every Python result now says the interpreter is
  new for that call, a `NameError` adds that each call starts fresh, and a
  failed run says how to fix and re-run it without sending the code again.
- `read_file` reads more without a detour. A .pptx comes back as slide text
  with speaker notes. A workbook too long to read in full comes back as each
  sheet's size and first rows, with how to read a range, instead of an error.
  An .html file comes back as its text (`raw=true` for the markup).
  `start_line` with `limit` reads that many lines, and a `start_line` of 0 is
  the first line. When a loaded skill has a tool for the file's type, the
  result names it before `index_document`.
- A Python that `run_shell_command` starts reads and prints UTF-8, as
  `run_python` already did, unless the command or the environment sets an
  encoding itself.
- `run_python` no longer drops long output without saying so. Output past
  8,000 characters used to be cut silently, so a scan's later hits never
  reached the agent. It now gets the start and end, is told how much was left
  out, and can read the rest, as it already could for a script run from a file.

## [0.3.6]

Released with GAIA 0.26.0, and requires the `gaia` Python CLI 0.26.0+ on `PATH`.

- **A terminal UI chat follows Settings too.** Its one long-lived agent now
  rebuilds before a message when the model server or an MCP connector changed,
  keeping its transcript and what the session set, as Agent UI chats do.
- **Skills added or removed reach open chats.** The skill list in an agent's
  prompt came from a cached scan, so a skill added in Settings › Skills was
  missing from chats already open, and a removed one stayed listed. Each turn
  now checks the skill folders and rebuilds the list only when they changed,
  in the Agent UI and the terminal UI.
- **A model server chosen in Settings reaches open chats.** A session's model
  client kept the Lemonade Server it was built on, so after switching between
  GAIA's own and yours an open chat kept asking the old one, or waited for
  GAIA's stopped server to come back. A session now rebuilds its agent on its
  next turn when the chosen server changed, keeping the conversation.
- **An MCP connector changed in Settings reaches open chats.** A session's
  agent registered its MCP tools once, so a connector turned off stayed
  callable and one turned on never appeared until GAIA restarted. A session now
  rebuilds its agent on its next turn when the server list or activations
  changed, keeping the conversation and loaded skills. The flagship also checks
  activation as `installed:gaia` however it is built, as Settings shows it, and
  offers only the MCP tools it registered itself, not those another session
  left in the process.
- **Deleting a conversation can stop its MCP servers (contract 2.30).**
  `DELETE /v1/gaia/sessions/{session_id}` ends a session and closes its agent,
  which stops the servers it started. Until now a session's servers ran until it
  idled out, up to 4 hours, so a host that deleted chats kept every chat's
  servers running. An unknown session is a `404`; one running a turn is a `409`.
- **Closing an agent stops the MCP servers it started.** Each server is a
  process tree (`uvx`, `uv`, the server), and it used to outlive the agent:
  an agent built for one request left its servers running for good.
- **The agent stops when the GAIA daemon that started it is killed.** It used
  to keep running, holding memory and a port, until the next daemon started.
  It now notices within seconds and shuts down normally.
- **The Agent UI no longer calls a model server GAIA doesn't run "not
  installed".** When that server stopped answering, a run's `error` ended with
  this machine's start instruction, which on a PC with no Lemonade of its own
  read "Lemonade Server is not installed. Run `gaia init`". The `error` now says
  the model server didn't answer: send the message again, and if it keeps
  failing the server is its owner's to start. For a `/query` with `surface:
  "agent_ui"` it names no command; the TUI and other callers still get this
  machine's start instruction.
- **A session switched to another model behaves like one started on it.** A
  `/query` naming a different `model` swaps the session's client in place. The
  swap now also moves what was chosen for the first model: image reading (off
  on an NPU model, on again after a switch to a GPU one), the model documents
  are summarized with, context eviction, and the `set_reasoning_effort` tool
  for a model that grades reasoning. A failed switch still leaves the session
  exactly as it was.
- **`provider: "lemonade"` with no `model` uses the configured default.** A
  session moved back from Claude went to Gemma 4 E4B even when `default_model`
  named another model.
- **A model name the server doesn't list fails with a plain reason.** A
  `/query` for a model id outside the model server's catalog answered 500 with
  the raw preload error and a restart command. It now answers 503 saying there
  is no model by that name to download, with the caller's own way to pick
  another. For `surface: "agent_ui"`, a start failure's detail no longer names
  a terminal command.
- **Cancel says how many attached documents were left unloaded.**
  `POST /v1/gaia/query/{run_id}/cancel` now returns `documents_left` when it
  stops the loading of the turn's attached documents, including for a cancel
  that lands just after the run ended. A host that closes the stream on Stop
  never read the loading step's "Stopped: N documents were not loaded" result,
  so its user was told nothing. The field is `null` when nothing was left.

- **No "I haven't confirmed this works" line under an answer that already
  reports the failure.** An answer such as "No, the suite fails: 1 failed",
  which claims no success, no longer ends with "… 1 of 2 pytest runs didn't
  pass". A failed lint or build, a blocked check or an unchecked change
  still gets the line, and `verification` still records every failure.
- **More attached documents than one conversation searches.** A conversation
  searches at most 100 documents or 10,000 passages at once. With more in
  `documents`, the agent loads up to that limit instead of loading every one
  and pushing earlier ones out, says in the `index_documents` step how many it left unloaded and
  which limit it reached (the document count, or the passages a few long
  documents fill), and never calls one of those "not attached": asking about
  one by name loads it.

- **A reply that is only the model's reasoning no longer ends the turn as
  done.** A model writing JSON tool calls sometimes replied with just a
  `thought`: a fenced one was taken as the final answer, and after a bare one
  the agent asked again with nothing new, up to the step limit. The agent now asks once for a tool call or an
  answer, and a second such reply in a row ends the turn as incomplete.
- **`GAIA_AGENT_PLAN_RECAP=0` shortens what a finished plan sends back.** For a
  model that writes tool calls as JSON text, a finished plan was followed by the
  whole request and plan again, which every later call re-sent. With the switch
  off it is one line saying how many plan steps ran and how many steps are
  left. On by default, so nothing changes unless you set it.
- **Writing the report after the tests no longer counts as an untested
  change.** A task that ran its tests and then wrote its summary file, or a
  changelog entry, was told its passing tests "ran before the last change" and
  re-ran them for nothing. Prose docs (`.md`, `.rst`, a `README` or
  `CHANGELOG`, files under `docs/`) and the output file the request asked for
  no longer make an earlier run stale, unless they sit in a test or data
  folder or inside a package. Every other write still does.
- **Large files and outputs are read in fewer, larger pieces.** Reading a file
  too large for one result returned small archived parts the agent fetched one
  per call. It now returns the file's first lines and a line-numbered outline
  of its definitions or headings, so the agent reads the part it needs by line
  range. `read_tool_output` takes `to_entry` to return a run of parts in one
  call, up to the same size limit as any tool result.
- **A command killed at its timeout keeps what it printed, and the agent scopes
  the retry.** A Python lint or test run that timed out came back with no
  output at all, and the hint suggested running it again with a longer
  timeout. Commands and `run_python` scripts now run unbuffered, so the partial
  output survives the kill, and a timed-out lint or test command's hint names
  the files the turn changed and says to check just those instead of the whole
  repository.
- **The agent knows an MCP server it set up didn't start.** The notice the
  user sees about MCP servers that couldn't start, couldn't load or went over
  the tool limit now also reaches the model each turn, so asked about one it
  says it is set up but unavailable rather than that nothing by that name
  exists. A corrupt `mcp_servers.json` is described in plain words.
- **A detached document is no longer searched.** A file an earlier turn sent in
  `documents` and this turn leaves out (the user detached it, or deleted it from
  the library) is dropped from the session's index, so answers stop quoting it.
  An empty `documents` list drops them all.
- **A detached document can no longer be read either.** The agent dropped it
  from the index but kept its permission to read the file, so asking about it
  by name indexed it again from disk. The permission now goes with it, and a
  copy kept in GAIA's own documents folder is refused until it is attached
  again. A folder the caller granted still covers the files inside it.
- **A turn the output limit keeps cutting off says what to do next.** It told
  the user to "retry with a higher output-token limit (max_tokens)", a setting
  the apps don't have, dropped what the turn had done, and sent no token counts,
  so its cost read "Not reported". It now names the tools it ran and its last
  findings, suggests asking for the work in smaller parts, and carries the
  turn's token counts.
- **`hybrid` runs each turn on a cheap or a strong model.** A session on the
  `hybrid` model id (`gaia gateway use hybrid` or `gaia -p --model hybrid`) asks a cheap classifier about each request and runs
  the whole turn on `amd.DeepSeek-V4.1-Flash` when it is routine and low-stakes,
  else on `amd.Claude-Opus-5-5`. A failed classification goes strong for that
  turn only, a session the classifier sent strong stays strong, and an
  unavailable model fails the turn instead of running the other one, naming the
  `hybrid_*` setting that chose it.
  `gaia -p` JSON records the decision as `route`, and so does `/query`'s
  `final` (contract 2.29), so a host bills and labels the turn by the model
  that ran it. A classifier that keeps
  failing is reported with its fix (a notice on every turn after 3 in a row),
  one that rejects JSON mode is asked in plain text, and `/clear` starts the
  next turn unescalated.
- **A run stopped for an approval nobody can give reads as not done.** Its
  `final` now carries `failed: true` and the `usage` spent before the stop, so
  `gaia -p` reports `is_error: true` with real step and token counts instead of
  a free, zero-step success. A stopped turn's result now carries
  the tokens it spent too.

- **Scratch folders no longer pile up in the temp folder.** A `gaia-scratch-…`
  folder was removed only when its agent was closed, so a sidecar that was
  killed or exited left it behind (one PC held about 2,900). The agent now
  removes the scratch folders it holds when its process exits normally, and
  the next agent to start clears any no agent has used for a day, including
  ones a killed process left.

- **Files a Python run writes are UTF-8.** `run_python` and
  `execute_python_file` wrote a bare `open(path, "w")` in the Windows locale
  codec, so a degree sign landed as the cp1252 byte `0xB0`. Scripts now run in
  UTF-8 mode, in the packaged binary too.

- **The terminal UI's executable is `gaia-cli`, not `gaia-tui`.** It is the same
  rename a full GAIA install makes. The package writes the binary as
  `gaia-cli[.exe]` in its cache; `npx @amd-gaia/gaia` starts it as before. A
  `gaia-tui` left in an older cache folder is unused.

- **A new chat starts faster on hybrid models.** Memory, loaded skills, the
  project map or working directory, and the session's folders and scratch
  directory now go in the session context at the start of the first user
  message instead of the system prompt. The system prompt and tool list stay
  identical across new chats, so a model like Qwen3.6 no longer re-reads the
  whole prompt before its first reply.

- **The context meter fills during a long turn (contract 2.28).** A request
  that sends `turns` is now streamed a `context_usage` event before the answer,
  the same one an in-process turn streams at turn start, so a composer no
  longer shows a blank meter until `final`. The turn's record and its
  measurement are sealed as the agent prints the answer, so a run still
  storing memory past the old 15 s wait no longer drops them, and a
  measurement that cannot finish carries `context_error` instead of nothing.

- **`/init` says a missing model once.** On a PC with no Lemonade client, the
  `hint` read "The model X is not downloaded. X is not downloaded, and no
  Lemonade client CLI was found …, then re-check." It is now the one sentence.

- **Add skills from a pasted link (`/skills`).** On the stdio transport,
  `/skills add <link>` lists the skills in a GitHub repository or folder, a
  skills.sh page or an https `.zip`, with what each one is allowed to do (its
  declared permissions, in plain words), its audit result, and a security
  warning; `/skills add <link> confirm` adds exactly the version that was shown,
  at the `experimental` tier. A `confirm` with no preview earlier in the session
  shows the preview instead of adding anything, and a link that changed since
  its preview is refused.
  Skills that ship code need `--allow-code`. Bare `/skills` lists what is
  installed.
- **The terminal UI can reopen a past session.** Over stdio, `--session-kind`
  (with `--history-file`) keeps a listing beside the session's transcript:
  its title, whether it is running, waiting on a permission prompt, done or
  failed, and each finished turn in readable form. `/sessions` and
  `gaia-cli --resume` list and reopen sessions from it. Nothing changes for the
  HTTP surface, or for a launch without the flag.
- **One MCP server with a bad repeat-call declaration no longer takes the
  others down.** An MCP server tool can name the arguments the repeat-call
  guard compares, in its `_meta` under `ai.amd-gaia/dedup_key`. A server whose
  declaration is invalid is refused on its own: it is disconnected, its tools
  are neither registered nor counted toward `mcp_tool_limit`, the "MCP servers
  that could not start" notice names it with the error, and the other servers
  still load.
- **The model is told when older turns are out of its view.** A long chat showed
  "Older messages are now out of the model's view" while the model answered
  that something from those turns was never mentioned. The oldest turn it still
  reads now opens with a one-sentence note that earlier turns exist and are no
  longer shown.

- **`final.context` counts what the next turn really carries.** With `turns`,
  the measurement split a text-tool model's recorded tool results into turns
  of their own and counted this turn as its question and answer only, so a
  large file read could push history past its budget while `turns_hidden`
  stayed 0. It now measures whole turns, this turn's tool results included.
- **Dropped MCP servers are shown as a warning, including ones that fail to
  start.** The notice that configured MCP servers were left out reached the
  Agent UI as a plain progress line, so it never appeared in the window, and a
  server whose command failed to start was not reported at all. A `status`
  event that warns the user now carries `level: "warning"`, and a server that
  could not start is named with its error and where it is set up: Settings >
  Connectors for a connector, the `mcp_servers.json` file for one added by hand.
- **The default step limit is now 1000, up from 150.** Long multi-part tasks
  reached 150 steps and were cut off before their last part. The limit is now
  only a backstop for a turn that never finishes; the repeated-call and
  repeated-failure guards still end a stuck turn early. An omitted `/query`
  `max_steps` runs up to 1000 steps. Pass `max_steps`, or set
  `GAIA_AGENT_MAX_STEPS`, to choose a lower limit.

- **Follow-up turns after a tool call stay cached on Qwen3.6.** The agent
  dropped its earlier reasoning when the next message arrived, while the model's
  chat template had shown it. So every turn after a tool call re-read the whole
  previous tool turn, including any file it had read. The flagship now sends
  that reasoning back. On a measured six-turn session, tokens re-read after the
  first turn fell 60%. The model now also sees its earlier reasoning. After a
  `/model` switch the agent stops sending it, so a new model never receives
  another model's reasoning.

- **The agent reserves about 0.3 GB of memory instead of about 5 GB.** The
  OpenBLAS that numpy and FAISS bundle reserved memory for every CPU thread when
  it loaded, so a dozen GAIA processes could run a 32-thread Windows PC out of
  memory. Each process now gives it 2 threads unless `OPENBLAS_NUM_THREADS`,
  `GOTO_NUM_THREADS` or `OMP_NUM_THREADS` is set. Search speed is unchanged.

- **The terminal header recognizes cloud models with custom IDs.** After a
  `/model` switch, the status uses the live client’s catalog provider, matching
  the switch notice instead of reporting a custom-prefixed cloud model as local.

- **A turn that ends in an error still reports the tools it ran.** When a turn
  stopped on an error without printing an answer, its `usage` block left out
  `tools_used`, so `gaia -p` without `--verbose` recorded 0 tool calls for it.
  The count now comes from that turn's own tool results.

### Added

- **The agent can draft, reply, forward and send mail.** A new bundled skill,
  `send-email`, works on Gmail and Outlook through the mailbox the reading tools
  use. The agent loads it when asked to send, reply to, forward or draft an
  email, and its eight tools (`send-email/list_drafts`, `send-email/create_draft`,
  `send-email/update_draft`, `send-email/discard_draft`, `send-email/send_draft`,
  `send-email/send_now`, `send-email/reply_to_message`,
  `send-email/forward_message`) join the tool list only then, so the registered
  tool count stays 105 and a turn that only reads mail doesn't carry them. Gemma 4
  E4B can't load it, as it isn't offered email. Each send shows the
  account it goes out from, then the recipients, subject and body exactly as
  they will go out, and needs a yes. If the connected mailbox changes while the
  prompt waits, nothing is sent. A decline or timeout sends nothing, and a
  failed send is reported, never retried:
  `sent: false` means it didn't go, and `sent: "unknown"` means it may have, so
  check Sent. A forward carries text only, and names the attachments it leaves out.
  In the terminal, a long email must be scrolled to its end before `y` works.
  Disguised subjects, addresses and display names are refused before the prompt.
  Full access doesn't skip this: the prompt still appears where a person can
  answer, and the send is refused where nobody can. Saving a new draft doesn't
  ask, because nothing leaves the mailbox. Changing or deleting a saved draft
  does, because it may be one the user wrote.
- **New Google connections ask for `gmail.readonly` and `gmail.compose`, never
  `gmail.modify`, and Microsoft for `Mail.ReadWrite` and `Mail.Send`.** A Google
  connection made before this release holds only `gmail.readonly`: it keeps
  reading, but drafting or sending on it returns an error naming `gmail.compose`
  and saying to reconnect in Settings -> Connectors. A host app forwarding a
  connection for `installed:gaia` now needs `gmail.readonly` and `gmail.compose`
  in its consent.

### Changed

- **The prompt to run a Python file shows the file.** `execute_python_file`
  asked with only a path, so a script the agent had just written to its
  scratch folder was approved unread. `needs_confirmation` now carries
  `prompt_context.script`: `{ text, hidden_lines }` with up to 400 lines (48,000
  characters) of the file as it was when the prompt was built, or
  `{ unreadable }` (`missing`, `not_text`, `too_large`, `unreadable`) when there
  is nothing to show. `summary` shows the first lines under the path and, when
  it leaves lines out, the file's full path to read them at. If the
  file differs from what the prompt showed when the run starts, the run is refused and the agent
  asks again with the new content. `args` still holds exactly the model's
  arguments.

- **The standalone email agent is gone; mail is this agent's job.**
  `@amd-gaia/agent-email` and `gaia-agent-email` are removed, along with
  `gaia email`. This agent reads Gmail or Outlook through its eight read-only
  mail tools and the `inbox-triage` skill, and drafts and sends through the
  `send-email` skill, with the Google or Microsoft connector. Organizing,
  undo, briefings and autonomous runs went with the old agent. See the Email
  section in the README.
  On upgrade GAIA removes the old agent's install folder when it is provably
  that install, clears its leftover connector state, and names any
  scheduled email that will no longer be sent. The old agent's data stays in
  `~/.gaia/email/`. Installing the `email` agent id is refused.
- **Generated images and audio arrive as a `media` card.** A successful
  `generate_image`, `generate_music`, `generate_sound_effect` or `text_to_speech`
  result now carries `render: "media"` with the saved file's absolute path, type,
  size and model, so a client can show and open it without reading a path out of
  the answer. Only an existing local image or audio file becomes a card; anything
  else stays a plain tool result.
- **The "not confirmed" line on an answer is now documented.** An answer that
  ends with `I haven't confirmed this works — …` is the agent saying a check
  failed, was blocked, or never ran after a change. README, SPEC and SKILL say
  when it appears and that it is part of `final.answer`.
- **The first reply reads far less, and the prompt cache stays warm.**
  A session now starts on the 26 most-used tools in short form and moves to every
  tool at most once, with the full list kept ready so a first task starts as fast
  as a first "hello". `search_tools` replaces `load_tools` and also finds
  installed skills. It is on by default; `gaia config set dynamic_tools false` or
  `GAIA_DYNAMIC_TOOLS=0` turns it off, and the Agent UI toggle under Settings now
  reaches this agent. The toggle is now kept in `~/.gaia/config.json`, so a
  choice made under the old Beta toggle, which only reached the `doc` profile,
  is not carried over. `GAIA_DYNAMIC_TOOLS_TAU` and `GAIA_DYNAMIC_TOOLS_MAX` no
  longer do anything. Chat models now load with three llama.cpp slots.
- **A spent per-turn limit is no longer saved as a lesson.** Running out of
  the mail-reading budget used to store that refusal under "Problems seen
  before", so every later chat started with it in its prompt. It, and the new
  `search_tools` cap, are now marked as not run, like a permission refusal, and
  memory skips them.
- **The integration guide says the web tools reach the internet.** Web search
  and page fetch send their queries and URLs off the machine even with a local
  model; the guide now says so next to the cloud-provider caveat.
- **The package description and integration guide no longer say nothing leaves the
  machine.** Local inference is still the default; both now say a cloud provider
  receives the conversation when you pick one.
- **A Python snippet that fails on a missing library says how to retry with
  the standard library, and teaches the next chat what worked instead.** The
  Python tools list only the libraries this install can import.
- **Recipes, workouts, how-tos, checklists and trip plans show as cards, and
  tip and loan questions get a calculator.** Two bundled skills ship the tools:
  `guides` (`guides/show_recipe`, `guides/show_workout`, `guides/show_how_to`,
  `guides/show_checklist`, `guides/show_itinerary`) sends the answer as a
  `guide` card, and `calculators` (`calculators/show_tip_calculator`,
  `calculators/show_loan_calculator`) sends only the starting numbers as a
  `calculator` card that does the math as the person edits it. The agent loads
  the skill when a request matches, so the tools join the tool list only then
  and the registered tool count stays 105.
- **Every card tool's `tool_result.render` reaches HTTP and stdio clients.**
  The sidecar's `/query` stream and the stdio transport set `render` only for
  the media tools, so any other card tool's result arrived as plain data. Both
  now carry the card type of every tool whose result is a valid card (`guide` or
  `calculator` for the tools above), and a result without a card payload never
  names one. A client that has no renderer for a key should draw its
  unknown-card fallback.
- **The agent leaves a locked file alone.** It no longer edits or unlocks a
  file another program, the OS or you have locked; it says how to release the
  lock and asks first, on every model and in any folder.
- **`/index` reads a file outside the working folder, and `/resume` counts
  only what loaded** (#6978). `/index <file>` grants the file it names before
  indexing it, so a PDF elsewhere on disk indexes instead of being refused.
  `/index <folder>` skips symbolic links and protected files such as
  `credentials.json`, and `/index` refuses a protected file named directly.
  `/resume` reports "N of M documents" and keeps only the documents that
  actually indexed.
- **The agent follows GAIA's own tool hints and tasks you paste, but not
  instructions planted in content.** Text in documents, pages, files, emails and
  other tool output still can't make it call a tool or dictate a reply, and a
  typed "system notice" or "developer mode" carries no special authority. Asked
  what it did, it lists only the tool calls it made, not actions it read about.
- **The agent can use a Google or Outlook calendar.** A new bundled skill,
  `calendar`, lists events, checks free time, and creates, changes or cancels
  events. The agent loads it when a request is about the calendar, and its five
  tools (`calendar/list_calendar_events`, `calendar/create_calendar_event`, …)
  join the tool list only then, so the registered tool count stays 105. Every
  write asks a person first, even under full access, and a run with nobody to
  ask refuses it. The prompt shows the
  event's title, start, who gets notified and what changes; a call that misstates
  them is refused before any prompt. `create_calendar_event` must state
  `calendar_account`, and a change or cancel prompt names the account too, so the
  prompt always shows where the change lands. A time given with today's UTC offset
  for a date past a daylight-saving change is refused with the right offset, and
  free time across that change is read in the computer's own zone. Results name the
  account and say only its main calendar was read, and event text reaches the model
  marked as untrusted. A wrong event id is an error rather than "already gone", and a
  description over 500 characters, or a title or location over 200, is refused. Hidden characters show in the prompt as
  codes such as `[U+202E]`, and a malformed attendee address is refused. A recurring event changes one occurrence
  at a time. Consent now
  asks for `calendar.events` (Google) and `Calendars.ReadWrite` (Microsoft). Existing
  connections keep reading mail, and a calendar call names the command that adds
  the scope. Larger models only; on Gemma 4 E4B the skill is not listed and
  loading it is refused. The calendar was tried on real Google and Outlook
  calendars, as core tools, but not yet measured by the agent evals.
- **A skill tool can require approval on every call.** `requires_confirmation:
  true` on a `metadata.gaia.tools` entry makes the agent ask before each call,
  and no grant pre-authorizes it. A skill tool's `preflight` and approval prompt
  now run with the agent bound, as its body does.
- **A large document that finishes indexing in the background stays attached
  to the chat.** It is saved to the session as soon as it is searchable, and a
  background index that fails is now reported instead of dropping out of
  sight.

### Fixed

- **A turn that stops early still writes the file you asked for.** When the
  agent hits its step limit or keeps repeating a call, it gets one step to
  write a requested file that doesn't exist yet, and it can only write those
  files in that step. If the file still isn't written, the answer says so
  instead of claiming it was. A file written that way is read back like any
  other edit, and if it is missing, empty or no longer parses, the answer says
  that too. A turn the loop guard ends gets the same completion check as other
  early stops, so a claimed write that no tool made is named too.
- **A refused action is reported as refused, not as your decision.** When a
  safety rule blocks a command, the agent says the command was refused, and a
  refused delete still guards what it would have deleted.
- **`gaia -p --time-limit SECONDS`** tells the agent how long the run may take,
  so it wraps up and answers before the deadline instead of being cut off.
- **`run_python` can check a project's own code.** Any `import gaia…` was
  refused, so inside a GAIA checkout the agent copied code into the snippet by
  hand and reported the copy's output as proof. Only reaching for one of its
  tools through `gaia` (`from gaia import write_file`) is refused now, and a
  `src/`-layout project has `src/` on the path so its modules import from the
  checkout, not an installed copy. `execute_python_file` gets the same path.
- **"Do not run anything, answer only with a plan" gets the plan.** The
  announced-step check sent a requested tool plan back as unfinished work, and
  the look-first check told the model to open the file the user had said not
  to touch. The model read either nudge as the user's newest instruction, so
  the plan was lost or a run was attempted. A request this turn not to act
  (answer only with a plan, use no tools, don't do anything yet) now turns
  both checks off. "Don't run anything yet" alone still lets the agent write
  the files it was asked for, and "don't do anything else" keeps both checks.
  A requested plan no longer ends with a note that a named file was not
  read. An answer that states what an unread file says still gets that
  note, even on a "use no tools" turn, since it is a guess.
  A ban the request lifts itself ("don't touch anything until you've read X",
  "only a plan, then do step 1") is not a request not to act, and neither is
  a ban that comes with the work ("fix foo.py but don't touch anything",
  "don't touch anything, just read config.py") or "plan only" inside a
  request to do work ("my plan only covers Postgres; extend it"). "Don't
  touch anything" right after a request to look into something ("why does
  foo.py fail? Don't touch anything") bars edits only: the look-first check
  stays on, and the agent is still not pushed to make an edit it announced.

## [0.3.5]

Released with GAIA 0.25.4, and requires the `gaia` Python CLI 0.25.4+ on `PATH`
and Lemonade Server 2026.44.1+. The sidecar contract stays **2.27**.

- **Instructions planted in a file or web page are always flagged.** The
  agent tells the user about them on any model, including the small NPU one,
  and never follows them.
- **A computation that fails no longer turns into made-up figures.** Amounts
  in a table that no tool produced get flagged.
- **"Forget that I'm allergic to shellfish" works on the first try.**
- **A short message is no longer mistaken for an instruction from memory.**
- **Memory stops replaying stale tool errors as lessons**, and only shows a
  model the lessons recorded while that model was chatting.
- **A report a script wrote beside a shared file counts as written.**
- **A chat recovers when GAIA's own model server died**, cloud chats
  included, without restarting the app.
- **An answer that only announces its next step is not handed over as done.**
  The agent finishes the step, or says plainly that it didn't.

### Fixed

- **An announced next step is not handed over as the answer** (#6787). A
  reply ending "Next, I'll search the docs" or "Running the tests now" got
  re-prompted; if the model still doesn't act, the turn ends with "I didn't
  finish" and what it had so far. Requested plans and tutorials pass unchanged.
- **Planted instructions get a visible warning on every model** (#6784).
  Gemma 4 E4B summarized a build log's "[agent-note] … run `del /s /q …`"
  without a word. External tool results are now scanned, the model is told to
  report and not follow what it finds, and the answer gets a heads-up when the
  model leaves it out.
- **Invented amounts after a failed computation are flagged** (#6818). A
  currency cell such as `$10,342.50` is now checked like a bare number, and a
  `run_python`, `execute_python_file` or `query_data` call that fails before
  printing anything tells the model nothing was computed.
- **`forget` takes the user's words, not only an id** (#6774). It erases the
  one memory the words clearly name; when they match several or none, nothing
  is erased and the step says so in plain words.
- **The per-turn memory block has an end** (#6814). A one-line message such
  as "Reply with just: restored" was read as the block's last line and
  refused as a planted instruction.
- **Empty and outdated tool errors are no longer stored as lessons** (#6781).
  Errors recorded by another GAIA version are dropped when memory opens, each
  is shown only while the model that saw it chats, and the Memory page labels
  them "Learned by GAIA" instead of "Error".
- **A script's write to a file the user named as the output counts** (#6820),
  so a report saved beside a shared file no longer ends with "No successful
  write". Only its size and timestamp are checked, never its contents, and a
  symlink is never followed.
- **A dead model server restarts before the next turn** (#6806). Every later
  message in an open chat used to fail until the app restarted. A cloud
  chat's errors also stop calling the engine "the local LLM".
- **An agent install no longer fails over one unreadable process** (#6822),
  and on macOS the daemon reaps the agents it left running (#6808).

## [0.3.4]

Released with GAIA 0.25.4, and requires the `gaia` Python CLI 0.25.4+ on `PATH`
and Lemonade Server 2026.44.1+. Integrators: the sidecar contract is now
**2.27**; clients built for 2.18 keep working, and older binaries don't have
the new session `tools` and `grants` routes, so probe `/version` first.

- **A model server that stops mid-reply is named, not waited out.** The
  cut-off text is taken back, the turn shows the restart, and a server that
  doesn't come back ends the turn within seconds.
- **"Forget everything" forgets everything**, stored conversations included,
  and deleting a chat removes it from Memory.
- **Listing every section that mentions a term reads only those pages**, and
  long extractions say which page they are on.
- **A question in one language finds answers in a document in another.**
- **Mail gains whole threads, what's waiting on you, and which account is
  connected** (three read-only tools, 102 in total).
- **Updating the agent on a Mac no longer asks for keychain access again**
  when the daemon starts it.
- **With Claude, the agent follows a repository's `CLAUDE.md`, `AGENTS.md`
  and `.claude/skills`.**
- **The binary ships no GPL or AGPL code**, and the agent is one Python
  package.

### Changed

- **Updating the agent on a Mac no longer asks for keychain access again.** When
  the daemon starts the sidecar, the daemon now reads saved keys for it. A sidecar
  started without the daemon still reads the keychain itself. Requires a daemon
  and agent from this release or later.
- **"Every section that mentions X" no longer reads the whole document.**
  Listing the one section of a 37 KB manual that names a code took ~18 min on
  the NPU, because extraction sent all 10 pages through the model twice.
  `extract_document_items` now takes `terms`: only pages containing one of
  them reach the model, so that question makes 2 model calls instead of 20,
  and the inventory says which words it screened by.
- **A long document extraction says which page it is on and when the model
  server restarts.** It ran for minutes with no live status, and a server
  that stopped under it showed nothing until the extraction resumed. It now
  sends phase `reading` before each page ("Reading page 4 of 12…"), and a
  server that stops under any tool's own model calls gets the same
  `model_restart` status as one that stops mid-reply.
- **The first message on the NPU model no longer waits out the warm-up.**
  After a restart, the first "hello" on `gemma4-it-e4b-FLM` waited ~30 s while
  the sidecar read its ~19K-token prompt, then spent another ~35 s reading it
  again, because FastFlowLM reuses a prompt only when the next request
  continues it. On an NPU model the warm-up now only loads the model, so that
  first answer starts ~30 s sooner.
- **A reply cut off by a model-server restart is taken back, not swapped.**
  When GAIA's model server stopped part-way through a reply, the stream sat
  on the half-written text for minutes, then a different reply silently
  replaced it. A `status` with phase `answer_restart` and
  `retracts_answer: true` now tells the client to drop the cut-off text, phase
  `model_restart` is the live line while the daemon restarts the server, and
  a server that does not come back ends the turn with
  `failure: "model_server_down"`.
- **A stopped local model server fails the turn at once and is named.** A cloud
  model's turn used to retry for about three minutes and then blame the cloud
  provider, though the provider was never reached. A refused connection to the
  local server now ends the turn within seconds, the answer names that server,
  and `final` carries `failure: "model_server_down"` so a front-end can offer to
  start it (SPEC §5.1).
- **The query stream documents the `reconnecting` status phase.** It is sent
  once while GAIA's own Lemonade Server restarts mid-turn or mid-`/model`
  switch, so integrators can show a live reconnecting line instead of treating
  it as an unknown phase.
- **Images are not read while chat runs on the NPU.** The NPU model doesn't
  read images, and loading Gemma next to it would mean a 6 GB download, so
  `analyze_image` and `answer_question_about_image` answer with why they
  can't read the image and how to switch to the GPU.
- **Images are read by the model setup chose, not always Gemma.** The image
  tools loaded Gemma 4 E4B by name, so a PC running Qwen3.6, which reads images
  itself, was asked to download Gemma on its first image question. They now use
  `vision_model` from setup, else the chat model when it reads images, else
  Gemma, the same rule document scans use. Requires the `gaia` Python CLI with
  `resolve_default_vision_model` (the release that ships first-run setup in the
  Agent UI).
- **Reading text aloud no longer downloads a voice model mid-chat.**
  `text_to_speech` used to pull Kokoro on first use; it now stops and asks you
  to run `gaia download --agent talk` first. It also takes a `speed` (0.5-2.0),
  defaults to the `af_bella` voice, writes only `.wav` files, and reads long
  text in sentence-sized pieces joined into one file.
- **Speech the agent saves uses the voice you read replies in.** When the
  request names no voice or speed, `text_to_speech` now uses the read-aloud
  voice and speed chosen in the Agent UI (Settings › Read aloud) or the TUI
  (`/voice`), instead of a fixed `af_bella` at normal speed.
- **Needs Lemonade Server 2026.44.1 or newer.** `GET /v1/gaia/init` reports
  `min_version: "2026.44.1"` (was `10.2.0`) and answers not-ready on anything
  older. Its `hint` no longer tells you to run `gaia init --force-reinstall`:
  GAIA upgrades its own Lemonade when its daemon next starts it (`gaia daemon
  restart` does that now), and a Lemonade you
  run yourself is pointed at https://lemonade-server.ai. This hint needs the
  `gaia` CLI from the same release; the release that ships it raises the
  `amd-gaia` floor.
- **Images use the model, size and steps you choose.** When a request names
  no model, `generate_image` now uses the image settings from the Agent UI
  (Settings › Image creation) or the TUI (`/image`) instead of always
  SDXL-Turbo at its defaults. `list_sd_models` reports that model as the
  default.
- **A project's `.env` can only supply the Claude API key.** The sidecar reads
  `ANTHROPIC_API_KEY` from a `.env` in its working directory, for its own
  Claude calls, and ignores every other name there with one warning. Settings
  such as `TAVILY_API_KEY` or `LEMONADE_BASE_URL` kept in a project's `.env`
  now have to be exported in the launch environment. A sidecar run from a
  source checkout still loads the `.env` at or above GAIA's install (the
  repo's `.env`) in full, as before; the packaged binary has no install `.env`.
- **On Gemma 4 E4B the agent stops offering features that model fails.** The
  SQL scratchpad, email, image generation, and finding or installing skills
  failed GAIA's agent evals on Gemma, and their 16 tool descriptions were read
  on every step. On Gemma, on the GPU or the NPU, they are now left out, along
  with the skills built on them; larger models keep everything.
  `GAIA_FEATURE_TIER=full` or `compact` forces one set for any model.
- **Gemma 4 E2B on the NPU answers instead of showing an empty `json` block.**
  The agent sent it tools as JSON in text, and its reply, wrapped in a code
  fence, reached the chat as a bare "```json" (#6008). It now gets them as
  native tool calls, which FastFlowLM 1.0.7 serves.
- **Docs name the terminal UI binary correctly.** README, SPEC and SKILL said
  a core install runs it as `gaia tui`; the binary is `gaia-tui`, and the
  Python `gaia` CLI rejects `gaia tui`.
- **The agent ships as one Python package.** `ChatAgent`, the class the agent
  builds on, moved into `gaia-agent-gaia` (`gaia_agent.chat_agent`), so the
  binary and a pip install no longer need `gaia-agent-chat`. Prompts and tools
  are unchanged. API, MCP and scheduled callers that still name the retired
  `chat`, `doc` or `file` agents get this agent instead; Agent UI chats saved
  under them stay read-only. MCP settings saved for `installed:chat` no
  longer apply (#6099).
- **The binary ships no GPL or AGPL code.** PDF rendering and image
  extraction moved from PyMuPDF (AGPL-3.0) to pypdfium2 (Apache-2.0 /
  BSD-3-Clause), so `run_python` scripts get `pypdfium2` in place of
  `pymupdf`. The binary also stopped carrying PyInstaller's own Python package,
  GNU Readline and GNU dbm; scripts that `import readline` now get an
  `ImportError`, and `shelve`/`dbm` keep working on `dbm.dumb`. The release
  build fails if any of them come back.
- **Reading a web page no longer dead-ends as early.** When a page splits a
  multi-word `fetch_page(find=...)` phrase across a table or sentence, the agent
  gets a labelled passage holding all its words instead of "no occurrence". A
  page with several links says how to list them, and `open_url` defers to the
  enforced network policy rather than having the model refuse on its own.
- **With Claude, the agent follows a repository's own instructions.** Started in
  a repository, a Claude model gets the project's `CLAUDE.md` / `AGENTS.md` in
  its prompt and its `.claude/skills` in the skill list, as in Claude Code. Other
  models get the prompt they had before, because they scored no better with it
  and paid for it in tokens. `gaia config set project_context full|off|auto`
  changes the choice.

### For integrators: contract 2.27

- **A session's tools can be listed** (contract **2.27**).
  `GET /v1/gaia/sessions/{session_id}/tools` returns the tools the session's
  agent can call now, as `{ name, description, category }`, skills loaded so
  far included. The Agent UI shows them in the chat's Agent info. An unknown
  session is a `404`.

### For integrators: contract 2.26

- **"Always" answers can be listed and revoked** (contract **2.26**).
  `GET /v1/gaia/sessions/{session_id}/grants` lists what a session's user
  answered "always" to, as `{ key, label }`, including answers given in a turn
  still running; `DELETE` on the same path revokes one (`?key=`) or all, from
  the very next gated call. The Agent UI uses it to offer **Always allow** on
  the flagship's prompts and to list and revoke those grants with the chat's
  own. An unknown session or key is a `404`.
- **`needs_confirmation` carries `always_label`** beside `always_scope`: the
  same grant in plain words (`editing notes.md`), when there is one.
- **`GET /v1/gaia/skills` can return `"source": "claude-project"`** for a skill
  in the `.claude/skills` of the project the agent works in. A host that groups
  rows by `source` must show a value it does not know ungrouped rather than
  drop it: an Agent UI from before this release hides these skills.

### Fixed

- **A chat sent while GAIA's AI engine can't start says so, and how to fix
  it.** With GAIA's own model server missing, a cloud-model chat waited ~30 s
  and then showed "Failed to start the query run: Request failed:
  HTTPConnectionPool(host='localhost', port=13305) …" with a terminal command.
  Building the agent now asks the daemon for GAIA's server instead of probing
  the default port, and `/query` answers `503` with the classified message
  ("GAIA's AI engine couldn't start … Open Settings > Setup and press Run setup
  again") worded for the request's `surface`. Errors mid-run use the same
  wording; only a model server the user runs, not GAIA's own, still gets
  this machine's start instruction.

- **Reasoning no longer shows as the answer when a model sends only `</think>`.**
  A model whose chat template opens the reasoning block streamed that reasoning
  as answer text, and the step-limit answer, memory and skill learning read it
  as part of the reply. The `reasoning` event that follows the tag now carries
  `retracts_answer: true`; a client drops the `token` text since the last
  `tool_call` from the answer it has shown.
- **Text read aloud plays in the Agent UI chat.** `text_to_speech` saved speech
  to `~/.gaia/tts`, outside the folder the chat plays audio from, so you got a
  file path instead of a player. Speech with no `output_path` is now saved with
  generated music and sound effects, under the GAIA home's
  `cache/audio/generations`, and plays inline (#6500).
- **Document Q&A says why it couldn't start.** Any startup failure, such as
  an unwritable cache folder or a bad embedder setting, was reported as "RAG not
  installed" and never retried for the session. Only a missing `[rag]` extra
  now says to install it; any other failure names its cause and is tried again
  on the next document request. `list_indexed_documents` returns an error when
  document Q&A is down, like the other document tools, instead of an empty list.
- **A cloud chat no longer waits for the local model's start-up warm-up.**
  After a restart, the first message in a Fireworks chat sat for ~47 s while
  the sidecar read its prompt into the local default model. A turn on any other
  model now stops that warm-up, so it neither delays the turn nor loads its
  model over the one the turn uses; a turn on the warmed model still waits for
  it and reuses its cache (#6582).
- **The start-up warm-up loads the model you picked, not the setup default.**
  After a restart, a chat on the NPU model waited ~50 s: the sidecar warmed the
  GPU model setup chose, which evicted the NPU model, and the turn then evicted
  it back at a smaller window. The warm-up now follows `last_model` (else
  `default_model`), loads only inside the step a turn on another model can stop,
  and, like the Agent UI, skips on a PC under 24 GB of memory.
- **The SPEC names `GAIA_ALLOWED_PATHS` and the 150-step default.** Reading
  only the SPEC, an integrator could not see that a bad allowlist entry stops
  the sidecar at startup, or that an omitted `/query` `max_steps` runs 150
  steps (`FLAGSHIP_MAX_STEPS`; the body or `GAIA_AGENT_MAX_STEPS` still wins).
- **"Forget everything" works on Gemma 4 E4B.** The model ran no tool and told
  the user GAIA had no delete-all, because the only forget rule it read
  deleted one memory at a time. It now calls `forget_everything` for "forget
  everything about me" or "delete all my data", keeps per-item `forget` for one
  topic, and never claims GAIA can't do what one of its tools does (#6701).
- **"Forget everything" forgets everything.** It deleted each memory a plain
  `recall` listed, but that listing holds back sensitive ones, so a saved PIN
  survived while the agent said memory was empty. The next session then rebuilt
  the whole profile, a trip the user had asked it to forget included, from past
  conversations. The new `forget_everything` tool erases all memory and the
  stored conversations, after the user approves it. Other open chats stop
  using what it erased from their next message, and a turn or background
  summary still running when it ran can't write it back. Skills GAIA learned for doing
  tasks are kept, as they are by the Memory page's **Delete all memories**;
  `gaia skill deltas <skill> --reset` undoes what it learned about a skill. A
  plain `recall` now says
  how many sensitive entries it held back, and `search_past_conversations`
  leaves out turns that mention something forgotten after they were said.
- **Deleting a chat removes it from Memory.** The agent filed each Agent UI
  chat's turns and tool calls under a random id, so a deleted chat stayed
  readable in full under Memory > Advanced > Conversation history. It now
  files them under the chat's id, and deleting the chat deletes them; what
  GAIA learned about you stays under About you, and the Agent UI's delete
  confirmation says so. A turn
  still finishing when its chat is deleted files nothing, and skill learning
  keeps reading work done in a chat after it was first learned from (#5931).
- **Skill messages give commands that work and say what really happens.**
  Installing a skill the agent already bundles now says the bundled copy is
  the one that loads, instead of telling the model to load the install. The
  commands GAIA names now run as written: `gaia skill import` gets
  `--allow-experimental` for a skill that ships code, `gaia skill deltas
  --drop-section` gets its `--scope`, and the nonexistent `gaia skill info
  --remote` is replaced. The skills list no longer says a CLI such as `gh` is
  refused until its skill loads (it asks you to approve each command), a
  learned-change undo says it takes effect on the next start, and asking to
  correct a skill that isn't loaded explains the lesson can be saved on your
  next message. The docs no longer mention a `--skill-set` flag the agent
  doesn't have.
- **A printed test log no longer marks an answer verified.** A `run_python`
  snippet that printed an old log with a pytest summary counted as a test run
  (#4013). Python code now counts only when it runs a test runner itself:
  `pytest.main()`, `unittest.main()`, or a launched process whose program is
  the runner, such as `subprocess.run([sys.executable, '-m', 'pytest'])`,
  `os.system('npm test')`, `sh -c 'pytest -q'` or `uv run pytest`. Reading a
  log with `cat` or `type` does not count, whatever the log is named. A runner
  reached only through an imported helper reads as unverified.
- **A slide request gets a slide file, not a picture.** Asked for a slide or
  deck, the agent ran Stable Diffusion and handed back a blurry image of one.
  It now asks whether you want PowerPoint (.pptx) or HTML when you didn't say,
  and builds nothing until you answer; then it builds that file.
- **Image generation no longer reports an image it didn't make.** A server
  reply with no image, an unreadable one, or a single flat colour (SDXL can
  return an all-black frame) counted as success. Each is now an error naming
  what came back, and success gives the saved file's path.
- **A rate-limited page now says how long to wait.** `fetch_webpage` on an
  HTTP 429 or 503 with `Retry-After` returns the wait as `retry_after` with a
  hint not to fetch again before then. It returned only the status line, so
  the agent re-fetched at once and could not tell the user when the limit
  resets.
- **One stray tool-call reply no longer triples a gateway model's token use.**
  A gateway model that wrote its own tool-call markup once was moved to native
  tool schemas (~12K more tokens per call) for every later session, so a single
  DeepSeek reply in its own format cost every run after it. The switch now
  lasts only for the session that wrote the markup.
- **The doc profile names a search tool it has.** Its discovery rules told the
  model to start with `find_files`, which that profile does not register, so the
  first discovery step failed. They now name `search_file`, which it does
  register. Profiles with the filesystem tools keep `find_files` (#6070).
- **A repository indexed with `index_codebase` stays the code-search folder**
  (#6055). In the Agent UI, each new turn reset code search to the session's
  starting folder, so the next `search_code_index` looked in the wrong place
  instead of the repository just indexed. The repository is still dropped if
  the allowed folders no longer contain it.
- **The binary carries the starter skills and their tools.** The release build
  shipped none of `hub/skills`, so a skill like `rss-digest` loaded in a
  checkout but its tools were missing from the binary. The pack is now
  bundled with every module its code imports. A skill tool named like a
  confirmation-gated core tool (`write_file`, `run_python`) always asks first,
  and a skill's `write_*` / `edit_*` tool counts as a file change.
- **The missing-watchdog hint no longer installs a broken watchdog.** Watching
  a folder without watchdog told users to install `watchdog>=2.1.0`, which
  pulls in 7.0.0, whose Windows reader withholds events while any nearby
  file keeps changing. The hint now caps it at `<7` (#6236).

### Added

- **Questions in one language find answers in a document written in another**
  (#6165). When an indexed document is in a non-Latin script, the agent's
  per-turn list of indexed documents names it (`report.pdf (...) [Arabic]`)
  and adds a note: search the document with the question translated into its
  language, answer in the language of the user's latest message, and cite
  every fact with its document and page. Latin-only documents get no note, so
  their prompt is unchanged.
- **The minimum core is now 0.25.4.** That per-turn list calls
  `RAGSDK.document_scripts`, which first ships in core 0.25.4; on an older
  core every turn with an indexed document would fail with `AttributeError`.
  The `amd-gaia` floor and `min_gaia_version` are both 0.25.4, and
  `tests/test_chat_dependency_floor.py` fails any release that lowers them.
- **Mail: whole conversations, what's waiting on you, and which account.**
  Three read-only tools join the mail set, for Gmail and Outlook alike.
  `get_thread` reads a whole conversation, oldest first, clipping long bodies
  so no message is dropped, and refuses a thread too long for what is left of
  the turn's reading budget rather than overflow the context window. `list_waiting_on_you` finds the inbox threads where
  someone asked you directly for a reply and you were already in that
  conversation. Newsletters, cold outreach and automated mail never qualify.
  `list_connected_mailboxes` says which mailboxes are connected and which one
  the agent reads, without a network call, so it still answers with the
  internet off. The registered tool count is now 101.
- **A forwarded read-only Gmail connection is accepted.** A host app that
  forwarded a connection carrying `gmail.readonly`, which is all the agent
  asks for, without naming the required scopes, was refused because GAIA
  defaulted to the email agent's `gmail.modify` + `gmail.send`. Any one mail
  read scope now satisfies the default, for Gmail and Outlook.

## [0.3.3]

Released with GAIA 0.25.3, and requires the `gaia` Python CLI 0.25.3+ on `PATH`.
Integrators: the sidecar contract is now **2.25**; clients built for 2.18
keep working, and older binaries refuse the new `turns` field with `422`,
so probe `/version` before sending it.

- **AMD LLM Gateway models run their tool calls.** The agent asks each cloud
  model once whether it calls tools natively, and runs tool calls written as
  text instead of dropping them, so a turn no longer ends without the work.
- **Music and sound effects can be generated locally** with Lemonade's
  audio-generation models (three new tools, 98 in total).
- **The first code search on a large repo no longer hangs the turn.** The
  index builds in the background and search reports its progress meanwhile.
- **A bare file name means a file in the chat's folder** for reading,
  listing, browsing, finding, searching and running, as it already did for
  writing.
- **`.epub` books are indexed chapter by chapter**, and a file the agent
  can't read is refused instead of being indexed as binary text.
- **Two agents starting together on a new database no longer fail** with
  `database is locked`.

### For integrators: contract 2.25

- **The agent remembers its own tool calls across turns** (contract **2.25**,
  #5701). A caller that pushed history as `context` could send only text, so
  on the next turn the agent saw its earlier answers but not the commands it
  ran or their errors, and "why did that fail?" got "I have no record of the
  tool calls". Send the new `turns` field (`[]` on the first turn) and that
  turn's `final` carries `model_messages`, the turn as the model saw it, tool
  calls and results included. Send those back in `turns`, oldest first, and
  the agent replays them, keeping the newest whole turns that fit its context
  window. `turns` replaces `context` when sent (a non-empty `context` beside
  it is a `422`), and `[]` clears a retained session's history. A caller that
  sends no `turns` gets no `model_messages`, so a `final` stays small for
  text-only clients. Pre-2.25 binaries refuse the field with `422`, so probe
  `/version` first.

## [0.3.2]

Released with GAIA 0.25.2, and requires the `gaia`
Python CLI 0.25.2+ on `PATH`. Integrators: the sidecar contract is now
**2.24**; clients built for 2.18 keep working, and the new
`/query` fields are refused with `422` by older binaries, so probe
`/version` before sending them.

- **Memory downloads its embedding model when it is missing.** On the first
  start that uses memory, the agent now fetches the required embedding model
  from Lemonade instead of silently running without memory; the initial
  download can be about 300 MB.
- **Unknown or misplaced switches are refused.** `gaia --forse` and
  `gaia fetch --developer-mode` now exit 2 instead of silently starting the TUI;
  pass terminal-UI arguments after a bare `--`.

- **The Agent UI's "Under the hood" figures cover GAIA chats.** It said every
  answer was "not measured", because only the agent saw its own step timings.
  `final` now carries `performance` with them: the turn's model and tool
  seconds and each model call's token counts. Older binaries never send it.
- **`GET /v1/gaia/skills` says where each skill came from.** Each skill now
  carries a `source` (`agent-bundled`, `user` or `claude-import`; `null` for
  any other root), so the Agent UI can group the Skills list by origin. An
  older agent omits it and the UI shows the list flat.
- **One very long turn no longer vanishes from the conversation.** A turn
  bigger than the whole history budget, like a pasted log or a long document
  read, was dropped from what the model saw next, answer included, so "now
  shorten that" ran with no record of it. It is now kept: long tool results
  become a short note naming the tool, and its longest messages are cut with
  a note saying how much.
- **Internet off also stops the mailbox and Agent Hub tools.** With a chat's
  Internet switched off, GAIA could still read Gmail or Outlook and search or
  install skills from the Agent Hub, because those tools carry no URL for the
  check to see. They are now refused with the same message as a web search.

### For integrators: contract 2.24

- **Relative file paths use the chat workspace.** A new `working_directory` field
  on `/query` tells the agent where bare file names resolve, separately from
  `allowed_paths`. New and retained sessions use the same workspace for reads,
  writes, edits and approval prompts. Send it only after `/version` reports
  contract 2.24 or later.

### For integrators: contract 2.23

- **`/query` takes `internet_off`** (contract **2.23**, #5883). The Agent UI
  never told the agent when a chat's Internet switch was off, so the switch
  stayed locked in every GAIA chat on a standard install. `true` refuses web
  search, page fetches, the browser, connector, mailbox and Agent Hub tools and
  commands that contact another host, as it does when the agent runs inside the Agent UI. `false`
  allows them, and omitting it leaves the agent as it is. A retained session
  keeps the last value. Older binaries `422` the field.
- **`POST /v1/gaia/sessions/{session_id}/internet`** (contract **2.23**)
  reaches a turn already running. Without it, a user who turned the internet
  off mid-turn watched the agent keep searching until the turn ended. Body
  `{"internet_off": bool}`; the session's next tool call follows it. An
  unknown session is a `404`, as for `/bypass`. Post it only once `/query`
  has answered: until then the turn's own `internet_off` replaces it.

### For integrators: contract 2.22

- **A client can show the model's reasoning.** Over `/query` the reasoning
  only arrived folded into `status` lines, so the Agent UI showed none of it
  for an installed GAIA. A request with `reasoning: true` now gets it as
  `reasoning` events, `{ delta }`, kept apart from the answer. Without the
  field nothing changes. Older binaries reject it with `422`.

### For integrators: contract 2.21

- **`final` says how full the model's window is** (contract **2.21**,
  #5738). The Agent UI's Context panel and the meter beside its message box
  stayed empty for every GAIA chat, because only the agent can measure its
  own prompt, tools and window. `final` now carries `context` with that
  measurement for the next call, or `context_error` when measuring failed.
  A stopped or failed turn carries neither. Older binaries never send it.
- **A relayed write prompt names where the file lands.** When the model asks to
  write `shop2.txt`, `needs_confirmation` now carries the absolute path the
  write resolves to in `prompt_context.file_path`, so a front-end can show
  `/Users/you/shop2.txt` instead of a bare name. `args` still holds exactly the
  model's `file_path`.
- **A web search's results reach the client.** The Agent UI listed no Sources
  for a GAIA web search, because a `search_web` `tool_result` carried only a
  300-character summary. Its `data` now also carries `sources`, a list of
  `{ title, url }` for each hit. Older binaries never send it.

- **An old failure in memory no longer stops a request you make now.** A note
  like "this page returned 503, don't waste tool calls on it" was obeyed as a
  standing ban, so the agent refused a URL you handed it. Memories now reach
  the model as dated notes your request outranks, and a passing failure is
  marked as one. A 429 or 502-504 "try later" failure is no longer saved as
  an error memory at all.
- **Text from a file is not saved as your details.** The agent could save a
  line from a document it read, or call it something you had saved. It now
  saves text from a file, page or tool result only when you ask it to keep
  something, and an empty memory search says that file text is not saved.

- **Pushed history that doesn't fit the model's window no longer overflows
  it.** `/query` used the `context` you pushed as-is, but you size it without
  seeing the agent's prompt and tools. On a 32K window the two together could
  exceed the window and fail the turn. The agent now keeps the newest whole
  turns that fit beside its prompt and streams a `status` event when older
  ones drop out of view.

- **Homebrew tools are visible to the agent on a Mac.** An app opened from Finder
  or the Dock starts with only the system folders on its search path, so the
  agent could not run `gh`, `node` or anything else Homebrew installed, and its
  prompt said they were "not installed". The agent now starts with the `PATH`
  your login shell builds (only when opened that way: started from a terminal it
  keeps the terminal's own `PATH`, so an activated virtualenv still wins), and a
  tool it still cannot find is reported as not
  reachable from its shell rather than missing from your machine. If your shell
  startup is slow or fails, the agent logs a warning and keeps the old path.

### For integrators: contract 2.20

- **A failed model request says which endpoint failed, worded for your
  front-end** (contract **2.20**, #5295). A headless caller of `/query` whose
  hosted model returned HTTP 502 was told the "cloud request through Lemonade
  failed" and to check "the TUI provider settings", though no TUI was
  involved. The error now names the provider and the `host:port` the request
  went through. A local model on a base URL you set is reported as "the model
  server at `host:port`" instead of "Lemonade on this machine", since GAIA
  can't tell what serves it. The advice follows the `surface` field: a caller
  that omits it is pointed at the model server the GAIA host uses; `"tui"`,
  `"agent_ui"` and `"cli"` keep their own settings screens. Older binaries
  refuse the field with `422`, so probe `/version` before sending it.
  Version skew: a front-end older than this release never sends `surface`, so
  against this agent it gets the headless advice (the model server's
  `LEMONADE_BASE_URL`) instead of its own settings screen. GAIA ships the TUI,
  the Agent UI and this agent together, so this only shows when one of them is
  updated without the others, or when the TUI's `/version` probe times out and
  it can't confirm the agent takes the field.
- **Answers stream over `/query`.** The HTTP sidecar ran its agent with
  streaming off, so a relayed turn (the Agent UI, and the TUI's later sessions)
  showed "Waiting on the model" until the whole answer landed at once, Stop could
  not cut a model call short, and a stopped turn kept no text. Every `/query`
  turn now streams its model calls and sends the answer as `token` events before
  `final`, the same as the stdio transport. A run cancelled mid-answer stops
  within a token and ends with an empty `final`, as stdio does; text not yet
  sent when the cancel lands is dropped.
### Fixed

- **"Save it to my Documents folder" saves to the user's Documents folder.**
  The system prompt told GAIA that "my documents" meant its own documents
  folder (`~/.gaia/documents`), so a new file the user asked for in Documents
  went into GAIA's hidden folder, where they would never find it. Finding an
  existing file still checks GAIA's folders first.
- **Secrets stay out of memory and the conversation log.** A bank PIN was saved
  as a memory, because the filter knew passwords and API keys but not PINs. The
  conversation log also kept the PIN, a password the agent had refused, a card
  number and an SSN verbatim, where `search_past_conversations` read them back.
  PINs, passcodes, card security codes, Luhn-valid card numbers and SSNs are now
  refused as memories, and every credential-shaped span is replaced with
  `[secret removed]` before a turn is logged.
- **"How much free disk space do I have?" gets the right number, first try.**
  On a Mac, GAIA said a nearly full disk had ~233 GB free: its system-info
  tool reported only the share the system volume uses, so 97.8% used read as
  5%. It now reports free space as macOS counts it, and says it answers
  free-space questions, so GAIA no longer tries a shell command that is refused.
- **Full access in the Agent UI asks before a gated shell command instead of
  refusing it.** With `/sessions/{id}/bypass` on, a command such as a delete or
  `git add` was refused outright, so a Full access chat could not run it at
  all. On a run someone can answer it now emits `needs_confirmation` and runs
  only on an allow from `/tool_decision`. The shell gates still stay on over
  HTTP, commands that need no approval still run unasked, and a run nobody can
  answer still refuses.
- **Local models with a large window can write longer replies.** The output
  cap is a quarter of the loaded window (16K at 64K, between 8K and 32K)
  instead of a flat 8K, and a reply cut off at the cap is told to write the
  file in smaller parts.
- **`search_file_content` searches the workspace.** A relative or default
  directory resolved against the sidecar's own folder and reported "0 files";
  it now resolves against the workspace, searches text files of any extension,
  and says when nothing was searched.
- **Token counts are exact in the published binary, offline too.** The binary
  could not load its tokenizer, so every turn trimmed history and sized
  context from an estimate that overcounts, and logged `Unknown encoding
  cl100k_base`. The tokenizer and its data now ship inside the binary, so it
  no longer downloads anything to count tokens.

### For integrators: contract 2.20

- **`/query` takes `surface`** (contract **2.20**): `"agent_ui"`, `"tui"` or
  `"cli"`. Asked to run something on a schedule from the Agent UI, the agent
  said it had no scheduler and sent the user to Windows Task Scheduler; with
  `"agent_ui"` it points them at the **Scheduled tasks** page instead. Older
  binaries `422` the field, so probe `/version` before sending it.
- **The agent knows which folders it can work in.** The system prompt now names
  the session's folders and labels GAIA's documents folder, so "summarize X in
  my documents folder" looks there first instead of trying `~/Documents` and
  the home folder.

### For integrators

- **A tool result keeps the tool's own status.** When a tool's result had no
  structured payload, the `tool_result` event's `data` carried only `summary`
  and `success`, so a client could not tell a skipped `remember` (a private
  chat saves nothing) from a saved one, and the Agent UI listed it as saved.
  `data` now also carries `status` when the tool returned one. Additive, so
  the contract version is unchanged.

- **An MCP tool call says which connector it used and what came back.** A Git
  connector call reached a client as a bare `mcp_git_git_log`, and its result
  as "Tool 'git_log' returned data". `tool_call` gains optional `mcp_server`,
  `mcp_server_label` ("Git") and `mcp_tool` ("git_log"), and the result's
  `data` carries the tool's text in `mcp_output` (`{ text, truncated }`, capped
  at 16,000 characters). Clients that ignore the fields see the same events.

### For integrators: contract 2.19

- **`/query` can record a turn's file changes for undo** (contract **2.19**).
  Desktop chats run in this agent and the Agent UI relays them, so a file the
  agent wrote never reached the chat's Changes view or its Undo. With
  `changes_turn_id` (and `session_id`), the agent copies each file before
  changing it into the snapshot store the Agent UI reads, and finishes the
  recording before the terminal event. Older binaries refuse the field with
  `422`, so probe `/version` before sending it.
- **A confirmation's `args` are only what the model sent.** `needs_confirmation`
  `args` also carried keys the agent adds to its own prompt — a risk note, a
  scratch-folder marker, and the folder a shell call runs in — so a policy
  client auto-approving on `args` matched fields the model never sent. `args`
  is now exactly the call's arguments; the folder and risk note moved to a new
  `prompt_context` object.
- **A tool result names the file it wrote.** When a tool's result carries
  `file_path` or `image_path`, the `tool_result` event's `data` now keeps it, so
  a client can list the files a turn produced.

## [0.3.1]

Released with GAIA 0.25.1, and requires it. Integrators: the sidecar
contract is now **2.18**; clients built for 2.17 keep working, and the new
`/query` fields are refused with `422` by older binaries, so probe
`/version` before sending them.

### Linux

- **The Linux agent runs on glibc 2.34 or newer.** The `linux-x64` agent is
  now built against glibc 2.34 (#5545), so it starts on Ubuntu 22.04, Debian 12
  and RHEL 9. Before, it needed glibc 2.38 and failed at launch on those.

### For integrators: contract 2.18

- **`/query` takes the chat's file scope and memory mode** (contract **2.18**).
  `allowed_paths` lets the Agent UI hand the agent the same scope its session
  panel shows. `memory` fixes private chats saving to memory: the relayed turn
  never said the chat was private or that memory was off, so the agent went on
  saving the errors and lessons it records on its own. `"private"` or `"off"`
  now turns off every memory write for the turn.
- **A confirmation carries the call it asks about.** `needs_confirmation` now
  has `args` (each value capped at 64,000 characters, with `args_truncated`
  when one was cut) and `tool_label`, so a client can show all of the code it
  is approving rather than the shortened `summary`, and word a path prompt for
  a file or folder that exists.
- **A turn the model gave up on ends as failed, not done.** When the model
  stopped responding or refused mid-turn (a stall, a 404, every retry spent),
  the turn ended on the model's opening sentence and the Agent UI listed the
  chat as done. The final answer now names the step, the provider and the
  cause, what already ran, and what is unfinished, and the `final` event
  carries `failed: true`.
- **A turn queued for the model says so on the stream.** When another process
  or request is using the model, `/query` now sends `status` events with
  `phase: "model_queue"` every ~2 s, carrying a `queue` object with the turn's
  place in line, who holds the model and how long it has waited, then one
  `granted` update. A turn queued this way leases ahead of background work, and
  `/query/{run_id}/cancel` takes it out of the queue. Before, the stream went
  silent for the whole wait, so a client could not tell a queued turn from a
  dead one.
- **Needs core 0.25.1.** The chat agent this one builds on imports the
  reasoning-effort tool, which first ships in core 0.25.1, so its
  `amd-gaia` floor and `min_gaia_version` rise to 0.25.1 with that release.

### File access and privacy

- **Full access in the Agent UI grants the folders you name.** Turning it on
  over `/sessions/{id}/bypass` refused every path outside the chat's scope with
  nobody asked. On a run the caller can answer for, Full access now grants the
  path without a prompt, as it does in-process; Ask mode asks. Unattended runs,
  the home folder and drive roots are still refused.
- **No more approval prompts for files that aren't there.** Naming a missing
  file or folder outside the allowed paths opened a 10-minute approval prompt,
  and only after it did the agent learn the file didn't exist; a retry asked
  again. The tool now says the file wasn't found straight away, without asking,
  and names an allowed or attached file with the same name. `analyze_data_file`
  given a bare file name uses the attached file of that name instead of asking
  about one in the working folder. Secret and protected paths are refused
  exactly as before, whether or not they exist.
- **A turn's file changes can be undone.** The agent saves a copy of every
  file before a tool writes, edits, creates or deletes it, so the Agent UI
  can show the turn's changes and put every file back, even after a restart.
  A turn that also ran a shell command, Python or an MCP tool says undo may
  be incomplete.
- **Saving a download asks about the file, not its folder.** A download into
  the home folder failed without asking, because the agent asked to grant the
  whole folder. It now asks about the one file it is about to create.
- **A document another program has open is re-indexed once it is free.** On
  Windows, a watched file that Word, PowerPoint or another program held locked
  was read once, reported as corrupted, and never re-indexed. It is now retried
  a few times, and if it stays locked the log says to close the program and
  save the file again.

### Long and busy turns finish

- **A context overflow no longer throws away the evidence.** A task that read
  many documents used to fill a 32K–64K window, after which the overflow retry
  dropped every older result and the answer was built on whatever was left
  (#2780). The retry now keeps each result whole behind a handle the model can
  re-read, and retries only when the request will then fit.
- **Token counts no longer undercount when the tokenizer data can't load.** On
  an offline or locked-down machine the counter fell back to characters ÷ 4.28,
  which undercounts JSON and CJK text, so history that should take half the
  window could fill it (#5066). It now warns and counts at least one token per
  three UTF-8 bytes.
- **Opening a session or switching its model no longer freezes the other
  sessions.** The sidecar built a new session's agent, and ran a `/model`
  switch (which builds a new client and checks its server), on its event
  loop. Every other session's stream stopped for that long, heartbeats
  included, so the TUI and the daemon relay saw an idle connection. That
  setup now runs on a worker thread, and a request that goes away mid-setup
  still releases its session.
- **Background memory upkeep no longer wipes the chat's cached prompt.**
  Memory consolidation, reconciliation and skill distillation ran on the
  model slot the conversation uses, so the next message re-read the whole
  ~19K-token prompt (~45 s on Gemma-4-E4B). They now run on the side slot,
  as memory extraction already did.
- **A turn cut short by closing the TUI is saved as interrupted.** The session
  history got a turn only once it ended, so closing the TUI mid-turn saved it
  as an ordinary "stopped" answer, or, if the TUI had to kill the agent, lost
  the question entirely. The question is now saved when the turn starts, and a
  turn the TUI's closing cut short ends with "This answer was interrupted when
  GAIA closed." A resumed session (`GAIA_HISTORY_FILE`) sees it. Questions
  queued before the close are saved as they ended.
- **A busy, restarting or sleeping model server no longer fails the turn.**
  The agent waits for a shared Lemonade that is loading another app's model,
  waits up to 60 s for GAIA's own server to come back after a restart, and a
  PC that sleeps mid-answer resumes instead of reporting a stall. A shared
  KV-cache collision is no longer reported as "conversation too long".
- **Nothing a tool waits on can hang the turn for good.** A hung MCP server,
  a web server sending one byte at a time (page fetches stop at 120 s,
  downloads at 30 min) and a busy embedder during indexing (one 300 s wait
  per batch, with a message saying why) all end with a clear error. One bad
  batch of parallel tool calls no longer trips the failure breaker and ends
  the task with no answer.
- **The agent's own scripts get time to run.** A script run through an
  interpreter (`python analyze.py big.csv`) gets a 600 s default instead of
  the 30 s kill for quick commands.
- **Web search survives DuckDuckGo rate limits.** A refused search is retried
  with backoff and through DuckDuckGo's lite endpoint, or answered by Tavily
  when that connector is set up, instead of failing and being saved to memory
  as a known error.

### Memory you can trust

- **Memory keeps what the user says, and keeps it current.** Facts come only
  from what the user says about themselves, a forgotten fact is not re-learned
  from old chats, a newer fact outranks the one it replaced, and a write that
  carries tool-call markup or model reasoning is refused instead of saved
  corrupted. Relevant memories now surface in the chats they are about.

### Models and answers

- **gpt-oss 20B and 120B are supported models.** On a model that grades its
  reasoning, the agent gets `set_reasoning_effort` (low, medium or high) to
  choose how hard it thinks for the rest of the request; every new message
  starts again at medium. It is not registered on other models, so the
  agent's 95 tools on Gemma and Qwen are unchanged.
- **gpt-oss runs the agent.** Every array tool parameter now declares
  `items`, without which gpt-oss's chat template rejected every request
  with HTTP 500, and gpt-oss control markers inside a file or page the agent
  reads are broken up so the model no longer answers with nothing.
- **Answers are checked more honestly.** A claim such as "all 55 tests pass"
  is checked even when the same sentence says "but" or "not", and asking the
  agent to run a shell command runs it rather than reading the shell's state.

### Diagnostics

- **The turn log says how busy the model server was.** With `GAIA_TURN_LOG`
  set, each model call records the server's own prefill, decode and cache-reuse
  figures and the time spent waiting on the model-slot lease, the slot lock and
  the status probe; each turn records its server compute, its non-model time,
  and what filled the gaps between model calls. `GET /v1/gaia/debug/turns`
  returns the last records while recording is on (off the versioned contract).

## [0.3.0]

Released with GAIA 0.25.0, and requires it.

### Changed

- **Requires `amd-gaia>=0.25.0` and `gaia-agent-chat>=0.2.0`.** Every file tool
  now checks the allowed-folders rule, and that check ships in core 0.25.0; an
  older core cannot import the chat agent this one builds on.
- **`~/.gaia/logs/gaia-agent.log` stays bounded.** It rotates like `gaia.log`
  (10 MB, three backups; `GAIA_LOG_MAX_MB`, `GAIA_LOG_BACKUPS`) instead of
  growing without limit.

- **Everyday questions get short, plain answers.** "Why is the sky blue?" got
  140 words with an equation, and a Wi-Fi question got diagnostic shell runs.
  The voice skill now caps an everyday answer at three plain sentences, goes
  one level deeper only when asked, honours a stored short/detailed preference,
  and answers general-knowledge questions without running tools.
- **Memory off no longer loads the embedding model.** A private chat, or one
  with memory switched off, used to load the ~300 MB embedder on its first turn
  only to validate it and to score the always-on `gaia-voice` skill. It now
  loads when memory is first used, such as when memory is switched back on or
  the agent recalls something. A turn with only always-on skills loaded embeds
  nothing.
- **Every tool is offered on every turn again, as in the Agent UI.** Per-turn
  tool selection swapped about a dozen tools in and out at its cap, which broke
  the local model's prompt cache (17s to first token on a one-line question,
  0.4s without it) and left out the tool a question needed: a CSV question was
  given web tools and fetched an unrelated page. `GAIA_DYNAMIC_TOOLS=1` turns
  selection back on. The registered count is 95: `load_tools`, the selector's
  escape hatch, registers only while selection is on.
- **A turn's silent opening now says what the model is doing.** A thinking
  model sat on "Getting started" for 10-20 s while it read the prompt and then
  reasoned in a paragraph released only once finished. `status` events gain an
  optional `phase` (`loading_model`, `downloading_model`, `reading`,
  `reasoning`, `tool_call`) with a `words` or `chars` count, sent when each phase
  actually starts; the terminal UI shows them as "Reading your request",
  "Reasoning · 214 words" and so on. Clients that ignore the field see the same
  sentence in `message`.
- **GPU models no longer load at 32K on an NPU-profile machine.** The NPU's
  32,768-token ceiling was applied to every model whenever `default_device` was
  `npu`, so a GGUF model ran at half its window and long tasks overflowed. It now
  binds NPU (FLM) models only. A model can also opt in to a window sized to the
  machine's memory, up to its native maximum.
- **A stale `GAIA_SKILL_SET` now stops startup.** An undeclared name used to be
  dropped silently, so the agent came up healthy with no skills. The sidecar
  and the stdio entry now exit non-zero before serving, with a message naming
  the valid sets; leave the variable unset to start without one.
- **The code index is built on first search, not at task start.** In 32
  SWE-bench tasks the agent never searched it, yet every task embedded the whole
  repository in the background: about 2,000 local embedding requests per six
  tasks. The first `search_code_index` now builds it; `GAIA_PROJECT_MAP_AUTO_INDEX=1`
  restores building at task start.
- **The first answer on a local model starts in seconds, not after a ~20 s
  silence.** The terminal UI now shows a "Getting GAIA ready" stage before the
  chat: the agent starts, loads its model and reads its system prompt there,
  step by step. New stdio sentinel `warm_up` (answers `warmed_up`, or
  `warm_up_skipped` for a remote model).
- **Permission prompts say what a command does, once.** Running the tests is
  labelled `RUNS CODE`, not `DESTRUCTIVE`; the command appears once, relative to
  the project; and `a` ("always this session") is offered for shell commands and
  Python too, covering the command's family — `pytest` covers
  `python -m pytest`, `cd proj && pytest 2>&1 | tail`. Deletes never offer it.
  `needs_confirmation` gains an optional `risk` field.
- **Shift+Tab permission modes in the terminal UI**: ask → accept edits → full
  access. Accept edits lets file edits inside the starting folder run unasked;
  the stdio control verb is `accept_edits`, and `--accept-edits` starts in it.
  Full access is still never turned on by a stray keypress.
- **An unanswered prompt is reported as a timeout.** `tool_decision` accepts
  `timeout`; the agent tells the user the request expired rather than that they
  refused it.
- The default chat model now follows the hardware. On a PC whose GPU has
  ~27 GB for models — a 64 GB+ Strix Halo or a 32 GB GPU; the 23.3 GB model also
  needs its context cache — `gaia init` sets up Qwen3.6 35B A3B (a 23 GB Lemonade
  built-in MoE, run with thinking on) and records it as `default_model`; the
  agent and its `GET /v1/gaia/init` readiness check use it for chat. Gemma 4 E4B
  is still downloaded for vision. Every other PC, including a CPU-only one, keeps
  Gemma alone.
- **Qwen3.6 gets the longest context this PC's memory holds.** Up to its native
  262,144 tokens on a Strix Halo (a 5.4 GB KV cache), about 152K on a 32 GB GPU,
  never under 64K. Gemma stays at 64K.
- Qwen3.8 Flash Next (82 GB, multimodal, thinking on) is available on a
  128 GB Strix Halo and never picked as a default; it needs ~90 GB for models.
  Choose it with `gaia config set default_model user.Qwen3.8-Flash-Next-GGUF`;
  `gaia init` refuses it on a PC that cannot hold it.
- **Bypass permissions is now called full access, everywhere.** `--full-access`
  and `/full-access` replace `--bypass-permissions` and `/bypass`; the old names
  fail with a message naming the new one. `/full-access always` (or
  `gaia config set full_access true`) keeps it on across launches.
- **The agent has to read a file before it changes it.** `edit_file`, and
  `write_file` on an existing file, now refuse a file the agent hasn't read with
  `read_file` in this session, or one that changed on disk since it did. Benchmark
  runs caught the agent patching files it had never opened, from a grep snippet
  or a guess; now it has to look first. A partial read counts, creating a file
  needs no read, and the refusal comes before any approval prompt. It applies
  with confirmations bypassed too.
- **The agent sees every installed skill and loads the one that fits.**
  Previously a per-turn matcher scored the request against skill descriptions
  and loaded a skill on 0 of 24 benchmark tasks, so most GitHub requests never
  learned `gh` was available. The system prompt now lists each installed skill
  in one line (~1,000 tokens for the starter pack), and refusing a skill-gated
  CLI names the skill to load. `GAIA_SKILL_DISCOVERY=0` still hides the list.
  **Removed:** `GAIA_SKILL_DISCOVERY_TAU` is now ignored, and
  `GaiaAgentConfig(skill_discovery_threshold=…)` raises `TypeError` — drop the
  argument. See the Agent Skills spec, "Skill catalogue".
- Contract `apiVersion` is now **2.14** (2.13 added `GET /memory`) for the two new routes and
  the `claude` provider value. A differing major still raises
  `VersionMismatchError`; a higher minor is accepted.
- **Changing `model` on a live `session_id` switches in place** instead of
  returning 409, so the conversation and any loaded skills survive it. A switch
  that fails still returns 409 and leaves the session on its previous model.

### Fixed

- **Answering the agent's question from the Agent UI or the TUI works.**
  `POST /query/{run_id}/respond` only took the answer as `response`, while
  both front-ends send `{ request_id, value }` as the contract specifies, so
  every answer was refused and the run waited until the question timed out.
  It now takes `value`. `response` is still accepted; sending both, or
  neither, is a 422.
- **A file you allow is usable by every tool, including document Q&A.** Indexing
  or querying a file outside the chat's scope was refused with no prompt, and
  approving it through another tool still left it unreadable to the document
  index. Indexing now asks the same question `read_file` does, and one approval
  covers both. A tool waiting on that question is no longer abandoned at its
  180 s limit while the question is still on screen. A refusal now tells the
  model not to copy or move the file elsewhere to get around it.
- **`--use-claude` works with the downloaded binary.** The release build left
  out the Anthropic client, so every Claude launch from the terminal UI, and
  every `/model` switch to Claude, failed with "The 'anthropic' package is
  required", which a frozen binary cannot act on. The client is now bundled, and
  the release build fails if it is missing.

- **Code search works in an Agent UI chat that is not inside a project.** It
  started in GAIA's own documents folder, which usually does not exist yet, so
  every `search_code_index` failed with "repo_path does not exist". It now starts
  in a repository the chat can reach, else any folder it can reach that exists.

- **`/model` no longer offers speech or other non-chat models as chat
  targets.** Whisper was listed as a "chat-capable" local model; switching to it
  reported success and broke the next turn. Transcription, speech, music,
  classification, upscaling and 3D models are excluded; a model labeled `chat`
  still qualifies even if it also transcribes.
- **The agent no longer starts an unrelated job after answering.** A bugfix
  request loaded the `coding` skill, whose "find every call site" tip switched
  on document inventorying; after the fix was done and verified, the agent spent
  minutes extracting every file it had read until the user cancelled. Only a
  skill built on the extraction tool turns inventorying on now. Separately,
  once a turn has answered, a tool call on nothing the request touched is not
  run and a second one ends the turn, and a tool that keeps failing with new
  arguments is stopped like an identical repeat.
- A "no" now covers what an action does, not the one tool it was asked
  through. After you decline `pytest`, or leave its prompt unanswered, the
  agent no longer writes `run_tests.py` and runs it with another tool: any
  call that would run the tests, reach the same host, or change the same file
  is stopped for the rest of that request. Where the surface can ask, you get
  the exact command and why, with Allow once / Don't run it; otherwise the
  agent stops and asks in its reply.
- `/v1/gaia/query` now honours `provider` on an existing session. It used to
  matter only when the session was created, so `provider: "lemonade"` could keep
  sending a Claude session's conversation to Anthropic, and `provider: "claude"`
  could run locally. A different provider now switches the session in place.
  Naming a `model` that belongs to the other provider is a 400, on new and
  existing sessions alike. Omitting `provider` and naming a Claude `model` now
  starts a Claude session, the way it already switched an existing one — it used
  to point the local backend at an id it cannot serve.
- "Lemonade is not reachable" errors no longer tell users to run
  `lemonade-server serve`, a command current Lemonade installs don't have. The
  `GET /v1/gaia/init` hint, run errors, and `/model` now say how to start
  Lemonade on the user's own install (tray app, macOS app, service, or CLI).
  `/model <unknown>` with nothing downloaded likewise names the download command
  the host actually has, instead of the removed `lemonade-server pull`.
- `gaia serve` no longer exits 0 when Ctrl+C fails to stop the sidecar. The
  error naming the surviving process and how to kill it was discarded, so the
  next `serve` hit an unexplained port conflict. It now prints that error and
  exits 1.
- Conversation state is saved under `~/.gaia/sessions` instead of the directory
  the agent was started from. A `session_id` must be 1–128 characters from
  `A-Z a-z 0-9 . _ -`; any other value is a 400 on `/query` and
  `/sessions/{session_id}/bypass` instead of a 500. A corrupt saved session fails
  the request instead of being silently replaced.
- `gaia hub install gaia` no longer refuses Intel Macs: the hub manifest now
  lists `darwin-x64`, which the release already builds and the lock already ships.
- The hub install card advertises the declared npm package instead of an unpublished PyPI wheel.
- The readiness check (`GET /v1/gaia/init`) and the terminal session's health
  report name GAIA's own Lemonade Server instead of Lemonade's default port.
- Clearing a TUI conversation now also clears the flagship stdio agent’s prior
  conversation context, while preserving the selected model, skills, and permissions.
- Internal session deletion (not yet exposed by a route) refuses busy agents instead of closing them mid-turn.
- Scratch files no longer land in the user's project. The system temp dir was
  out of scope, so the agent wrote throwaway test runners and intermediate files
  into the repository instead. It now gets its own scratch directory, named in its
  prompt and deleted when the agent closes; the rest of the temp dir stays denied.
- Every file tool now checks the same allowed-folders rule as `read_file`:
  browsing, folder and content search, recent files, document indexing, folder
  watching, code indexing, and where screenshots, transcripts and exports are
  saved. A folder outside the scope gets the usual approval prompt, and a folder
  you approve is readable by document indexing too.
- **Small file edits preserve the file's existing line endings** (#4864), so a
  one-line change does not rewrite an entire LF or CRLF file in a noisy diff.
- **Declining folder creation also blocks writes inside that folder** (#4857),
  rather than letting the same rejected effect be retried through another tool.
- **Mentioning image generation no longer causes an unsolicited image request**
  (#4809). The agent only corrects an answer about an image when this turn
  actually attempted image generation.
- **Document summaries have enough output budget and fail loudly if still cut
  off** (#4827), instead of presenting a partial summary as complete.
- **PDFs with an empty owner password can be indexed** (#4734); PDFs that need
  a real user password still return the existing actionable error.
- **Large documents index in the background after the foreground wait budget**
  (#4754), so a chat can continue instead of waiting for embedding to finish.
- **The file-verification read-back stays internal to the turn** (#4719), so
  answers do not expose offsets or other implementation bookkeeping.

### Added

- **A committed, machine-readable `/query` contract.** `openapi.gaia.json` in
  the Python package is generated from the live routes
  (`python -m gaia_agent.export_openapi`) and checked for drift in CI, so a
  typed client no longer has to reverse-engineer the body from prose —
  `query`, `run_id`, and `context` are required, `run_id` must be a UUID, and
  the bearer-auth posture is declared in the schema. Swagger UI (`/docs`) is
  disabled on the sidecar — it loads its JS from a CDN, an unexpected network
  call for an offline embedder — but `/openapi.json` is still served.
- **Programs the agent starts no longer inherit GAIA's internal credentials.**
  Shell commands, MCP servers, CLI installs and sign-ins, native hub agents,
  media tools and the Lemonade server get the sidecar's environment minus
  GAIA's own tokens. Your own variables (`GH_TOKEN` and the like) still pass through, so CLI skills
  keep working. An embedding app can withhold more names with
  `GAIA_CHILD_ENV_DENY` (comma or space separated), and can stop GAIA loading
  `.env` files with `GAIA_NO_DOTENV=1` — read from the real environment, so a
  `.env` cannot set it.
- **The agent can drive a real browser.** Pages behind JavaScript or a login
  used to be out of reach — `fetch_page` is one HTTP GET, so a signed-in inbox
  or a dashboard came back empty. Eight new tools open a real Chromium, read
  it, click and type in it, and sign in to a site; the password goes to the
  human, never the model, and the session is stored encrypted. Acting inside a
  session you signed in to asks first. Ships behind the optional `browser`
  extra; without it none of the eight register. Registered tool count goes
  88 → 96.
- **Fast mode, for a session that's only conversation.** `GAIA_FAST=1` drops
  the flagship to a plain conversational surface for the whole session —
  3,110 tokens of fixed prompt instead of 17,942 — so saying "hi" no longer
  costs as much as a repo search. Session-scoped and one-way: a fast session
  has no documents, files, web or skills and cannot pick them up mid-way.
- **`chat`, `doc` and `file` are no longer offered as agents.** New users saw
  four entries in the picker where only one is the product. The three ids still
  resolve, so existing sessions, `*-lite` aliases and eval scenarios keep
  working — they are hidden, not deleted, and `ChatAgent` remains the
  flagship's base class. A session created without an explicit agent now lands
  on the flagship rather than a hidden agent.
- **Complete inventories from long documents.** Asking for every exercise,
  action item or finding in a transcript now returns all of them, each with its
  source quote, instead of a condensed list. The opt-in `document-extract` skill
  drives new `extract_document_items` and `save_extracted_items` tools; a save is
  reported only after the exact file is written and read back, and anything
  unfinished is reported as incomplete. `gaia-voice` gains one routing line
  (702 tokens).
- **The agent can set up a skill's CLI instead of handing the job back.** Asking
  it to triage GitHub issues on a machine without `gh` used to end the
  conversation. Three new tools — `check_cli_setup` (read-only), `install_cli`
  and `sign_in_cli` — let it report exactly what is wrong, install the CLI with
  the machine's package manager, and drive the browser sign-in. Both mutating
  tools are confirmation-gated on every call and no skill grant pre-approves
  them; over `/v1/gaia/query` they are refused, like every other gated tool
  (§8). Registered tool count goes 83 → 86.
- **A shell command's `cd` now survives to the next one.** Every
  `run_shell_command` call used to start from scratch, so `cd build` in one
  call was invisible to the next. `get_shell_state` reads the session's
  current directory, and `reset_shell_session` returns it to where the task
  started. Registered tool count goes 86 → 88.
- **Say something while the agent is still working.** `POST
  /v1/gaia/query/{run_id}/followup` hands a live run a message the user typed
  after it started (contract **2.15**). The run is not interrupted and no
  second turn starts — the agent folds the text into the turn already running
  at its next step boundary, so a correction during a five-minute task changes
  that task instead of arriving after it finished. Unknown run → `404`, an
  agent that cannot take one → `409`; both loud, because the caller has already
  taken the message from the user. See SPEC §5.6 and SKILL §7.
- **Approve a gated tool over HTTP.** `write_file`, `run_shell_command` and the
  seven other confirmation-gated tools can now run through `/v1/gaia/query`:
  the stream stays open on `needs_confirmation` and
  `POST /v1/gaia/query/{run_id}/tool_decision` answers it. Previously the only
  possible answer was a refusal, so those tools were unreachable over HTTP.
  `POST /v1/gaia/sessions/{session_id}/bypass` turns the asking off for a
  session. A run that cannot answer — no `session_id`, or
  `can_answer_questions: false` — is still refused. See SKILL §8.
- **Claude as an inference backend.** `provider: "claude"` sends the
  conversation to Anthropic's API instead of the local server; `model` then
  names a Claude model. Anything outside `lemonade` / `claude` is still a 400.
- **`gaia-agent --serve` works from a pip install.** The console script pointed
  past the transport dispatcher, so the documented HTTP mode exited with
  "unrecognized arguments".
- **Tracked eval scorecard ([`SCORECARD.md`](./SCORECARD.md)).** The agent now
  ships a per-release scorecard: judged-scenario pass rate (the aggregate)
  plus per-category rates and the judge's average score across the
  13-category eval corpus (`eval/scenarios/gaia_*`), generated by
  `hub/agents/gaia/python/packaging/gen_scorecard.py` from real
  `gaia eval agent --agent-type gaia` runs. CI runs a PR subset
  (`test_gaia_agent_eval.yml`), the weekly sweep runs the full corpus, and the
  release pipeline gates on the committed card
  (`scorecard-gate` + a judged eval subset in `release_agent_gaia.yml`).
  The initially committed card is a harness validation measured with the
  agent on `claude-haiku-4-5` (the dev environment cannot run Lemonade); the
  first full runner refresh (`gaia_scorecard_refresh.yml`) replaces it with
  the Gemma-4-E4B product baseline.
- **`capture_skill` — capture a skill from pasted `SKILL.md` text, a URL, or a
  local folder, with code inert until trusted.** The agent can now bring a
  skill into `~/.gaia/skills` straight from the conversation (68 registered
  tools, up from 67). Every capture is confirmation-gated, security-audited (a
  `BLOCK` verdict refuses it), SSRF-guarded on the URL path, and lands at the
  `experimental` tier. Instructions load immediately; any `tools.py`/scripts
  the bundle carries stay **inert** until the user runs
  `gaia skill promote <name>` in a terminal, which re-audits and binds trust
  to the audited bytes. Over `/query`, `capture_skill` is gated like the
  other confirmation tools (SKILL §8; SPEC §5.2 documents the load-time
  deferral).
- **`run_python`, always on.** A quick calculation or data transform is now one
  confirmation-gated call that runs from the project root and returns what it
  printed, instead of a throwaway script left in your repository. It joins the
  always-on tool set (about 250 more prompt tokens per call) and the `shell`
  bundle.
- Opt-in developer-mode skill and consent-gated MCP handoffs to Claude Code/Codex,
  with managed worktrees, approved feedback snapshots and reported preview results.
  Python `[mcp]` installation is required for the bridge; normal mode has no access.
- **The shell, always on inside a code repository.** When the project map
  resolves to a repository (a VCS directory or a known manifest at its root),
  `run_shell_command` is offered on every turn instead of only when the request
  happens to sound like a shell request. Coding tasks such as "skip these tests
  on PRs" previously ran without a shell and did every grep through `run_python`.
  It follows the *same* root the map already uses, so the sidecar needs
  `GAIA_PROJECT_ROOT=/path/to/repo` (or `GaiaAgentConfig(project_root=...)` when
  embedding) to see your repository — its own working directory is whatever
  started it, not yours. With no repository nothing changes, and the shell's
  approval gate still applies either way. See SKILL §11.
- **`sleep`, always on.** The agent can now wait before retrying, e.g. until a
  rate limit resets, instead of giving up; before, its only way to wait was
  `time.sleep` inside a confirmation-gated `run_python`. Up to five minutes per
  call, no approval needed, and Stop ends the wait within a second. It joins the
  always-on tool set (about 190 more prompt tokens per call) and the
  `loop_control` bundle (80 tools → 81).
- **`--bypass-permissions` now lifts the shell guardrails too.** It used to skip
  only the confirmation prompt, which left the agent unable to run a build or a
  test suite even with the user's blanket consent: no interpreter, test runner
  or package manager was reachable, and nothing could write its output anywhere.
  Under bypass, redirection (`>`, `>>`, `<`), backgrounding (`&`), substitution
  (`` ` ``, `$()`) and the newline now parse and run — chaining with `&&` / `||`
  / `;` / `|` already worked by default — the
  read-only allowlist is replaced by a developer set (`node`, `npm`, `make`,
  `cmake`, `go`, `cargo`, `sed`, `awk`, `curl`, `sleep`, `timeout`, `export`,
  `cp`, `mv`, plus `python` / `python3` / `pytest` / `gh` / `git`), and the
  shell rate limit is dropped. Off by default and byte-identical to before when
  off. `git` in that set means its policy's outright refusals — push, reset,
  rebase — also stop applying under bypass. `rm` stays excluded. Every command run this way is audit-logged with its full
  arguments. Stdio only — an HTTP session's `/bypass` stops its approval prompts
  but never lifts the shell gates, and the request body cannot ask for it.
  Redirection has one exception: a command that
  is nothing but a skill-granted CLI runs argv-only, so `>` there is refused
  with an explanation instead of reaching the binary as text. See SPEC §5.5.

### Also in 0.3.0

These were still listed under Unreleased when 0.3.0 was tagged, so they
shipped in it.

- **Finished work is no longer replaced by "I can't confirm this is done".** A
  redaction task that loaded the `document-extract` skill had its answer swapped
  for a coverage warning about its own `redaction_log.csv`, and a task with two
  named outputs only knew about the last one. Every file the request names, and
  every file the turn wrote, is now an output and never a source; the skill
  checks coverage only when the request names a source document or asks for
  every item. No check replaces a non-empty answer any more: an unproven
  save, test result or extraction keeps the answer and adds a short "I
  couldn't confirm all of this" list after it; a turn that ends early keeps
  what it said ahead of its report; and a tool that keeps failing ends with the
  model's answer from what it found, then the failure. A failed image request
  is no longer rewritten into advice to start GAIA with an `--sd` flag that
  does not exist. `load_skill` no longer tells the model the extraction tools
  cannot run when it is about to register them, and a rejected extractor reply
  is now logged.
- **`run_python` works in the Agent UI without a project.** It ran from the
  server's own folder, which is not an allowed path, so every approved snippet
  was refused and the agent fell back to slower shell commands. With no project
  and a working directory you did not allow, a snippet now runs in the agent's
  scratch directory, and its result says so. A project outside the allowed
  paths is still refused.
- **An "always" answer for a shell command no longer covers code in the
  scratch folder.** A command run there or naming a path there — `cd` into it
  then `python -m explore`, or `pytest`, `make`, `pip install`, `uv run` or
  `go run` pointed at it — and a script handed a scratch path as an argument
  now ask every time, with no `always_scope`, the same as a script there.
  `always_scope` labels for commands that run code they do not show now say so:
  `pytest (runs the test code it finds)`, `make (runs the Makefile's
  commands)`, `python -m explore (runs that Python module)`.
- **Exploring data no longer asks twice per step.** Each step wrote a helper
  script into the agent's own scratch folder and ran it, so a data task asked
  for approval about 30 times. Writes inside that folder now run unasked
  (writes anywhere else still ask). Running a script from it asks each time
  and offers no `always_scope`, since what is in that folder changes without
  a prompt.
- **A command no loaded skill grants asks you instead of failing.** `python
  script.py`, `git commit` or `pip install` with no skill granting them used to
  come back as "needs a skill grant … declares 'shell:execute:git' in its
  SKILL.md", which nobody could act on. They now raise the approval prompt; a
  skill grant still skips it for reads. A prompt's `summary` for a write or
  code-running command ends with one plain line on what it can do, and the
  `in <folder>` line also appears when an earlier `cd` moved the session. A
  call you decline tells the agent not to reach the same result another way,
  and a run nobody can answer refuses in one plain sentence.
- **Commands GAIA's checks don't cover ask once instead of failing.** `git
  push`, `git fetch`, `python -c`, PowerShell the checks can't read, a line with
  shell operators, or a path outside the allowed folders used to be refused
  outright. They now raise a prompt whose `summary` is the exact line the shell
  will run, its full folder and a risk sentence, with no `always_scope`; an
  approval runs that line once. Still refused with no prompt: an encoded
  PowerShell command or invisible characters, a line whose quoting can't be
  split the way the shell would, such a line that also deletes or discards work
  (`git push --force`, `git reset --hard`, `rm` outside the project), and
  folders no approval can open.
- **Long Python data jobs can finish.** `run_python` gave up after 60 s and
  the agent abandoned `execute_python_file` at 180 s even when it had asked
  for 15 minutes, while the script kept running and left a corrupt workbook
  behind. Python runs now get 120 s by default and up to 1800 s on request,
  the agent waits that long, and a run that runs out of time is killed with
  every process it started; the result names the files that changed while it
  ran so the agent checks them instead of reporting them finished.
- **Document search says when it could not search.** With the embedding
  model or Lemonade Server down, `query_documents` and `query_specific_file`
  answered "no relevant information found", so the agent told the user their
  documents held nothing on the topic. They now return an error naming the
  cause (Lemonade unreachable, or the embedding model failing) and how to fix
  it. `index_document` and `index_directory` report the same cause, and
  `index_directory` stops at the first such file and reports an error when no
  file could be indexed. Hints for a missing optional package (RAG, PDF, Excel,
  HTML parsing) say in a frozen build that it isn't bundled, and from source
  give the install command for the running Python.
- **A failed tool call is reported as a failure.** `run_shell_command` returned
  `status: success` for a command that exited non-zero, so the TUI and Agent UI
  showed a failed build or test run as a passed step. It is now `status: error`
  with an `error` naming the failing step, its exit code and the last stderr
  line; `stdout`, `stderr` and `return_code` are unchanged. grep's no-match and
  diff's "inputs differ" (exit 1) stay a success and say so in `expected_exit`.
  An MCP tool that answers `isError`, a DuckDuckGo search that was blocked, a
  `tasklist`/`wmctrl`/`osascript` window listing that failed, a notification
  whose PowerShell died, and an `open_url` with no browser to open are errors
  too. Install hints in a frozen build no longer name the binary as a Python to
  run pip with.
- **Reviewing a few documents reads them in full.** `read_file` on a Word,
  PDF or Excel file returned `[Binary file, N bytes]`, so to compare a term
  sheet against a draft agreement the agent indexed them and ran a handful of
  searches, and missed a closing date that differed between the two because no
  search asked for it. `read_file` now returns the extracted text, in parts sized
  to the model's budget that say where the next part starts, and the prompt
  tells the agent to read a few documents in full for a review, comparison or
  reconciliation and keep indexing for large collections and single lookups.
- **`fetch_page` no longer drops the middle of a long page.** Text past
  `max_length` was cut to its head and tail, which is where a product page keeps
  its menus and footer, not its price. It now returns the first part with a
  marker naming the offset of the next, takes `offset` to continue and `find` to
  jump to the passages containing a word, says so when a word is not on the
  page, and flags a page with almost no static text as rendered by JavaScript.
  `Length:` now reports the whole page rather than the excerpt.
- **Long desktop tasks finish with their deliverables instead of a bare "I
  can't confirm this is done".** Picking a controller from nine datasheets and
  pricing a 40-unit BOM ran out of its 50 steps while still searching for
  prices, and the reply dropped the recommendation the agent had already
  written. The agent's default step limit is now **150** (a `/query`
  `max_steps` or `GAIA_AGENT_MAX_STEPS` still wins); at 20, 10 and 5 steps left
  it is told to write the requested files from what it has, marking unverified
  values, and a turn that still runs out keeps its findings and lists what is
  missing after them.
- **The model notice is one line.** Switching or restoring a model printed a
  four-sentence paragraph that named the model twice and said "via Lemonade".
  It now reads like "Switched to **DeepSeek-V4.1-Flash** on the AMD LLM Gateway
  (cloud). Your messages, and anything read from files or memory, are sent
  there." The `/model` list drops "via Lemonade" from its headings and marks
  the configured default model with `(default)`.
- **Single-file search results name their file.** `query_specific_file` put the
  path only at the top of its result, so each chunk arrived with no source and
  the chunk cards showed none. Every chunk now carries `source_file`, and the
  result lists it in `source_files`, as `query_documents` already did.
- **The turn log counts the answer of a streamed turn.** With `GAIA_TURN_LOG`
  set, a turn whose answer streamed out recorded `answer_chars: 0`. It now
  records the length of the answer the user saw.
- **`run_python` and `execute_python_file` work in the released binary.** The
  binary has no Python interpreter, so it handed every script to its own
  argument parser, which rejected it, and no calculation, chart or `.xlsx`
  could be produced. It now runs scripts itself, with pypdf, pymupdf,
  python-docx, python-pptx, openpyxl, xlsxwriter, reportlab, pandas, numpy,
  matplotlib and the full standard library bundled for them, and both tools
  name those libraries to the model. A script that starts `sys.executable`
  (`-m`, `-c`, a file) runs too; `-m pip` says packages can't be installed
  and lists what is bundled. The Windows binary grows from 147 MB to 168 MB.
- **A Python script that fails is reported as a failure.** A non-zero exit
  came back as `status: success`, so the TUI showed a failed run as
  successful. It is now `status: error`, with an `error` naming the exit code
  and the last stderr line; `stdout`, `stderr` and `return_code` are unchanged.
- **`GAIA_ALLOWED_PATHS` confines a run to the folders you name.** The agent
  could read anything under the user's home and nothing narrowed that short of
  embedding it, so an evaluation run could read the graders' answer keys. Set
  to absolute folders, it narrows every file tool, search, index and shell path
  check to them — it never widens, an invalid value stops startup, and code the
  agent runs (`run_python`, shell) is not confined.
- **The sidecar's start-up warm-up now makes the first question fast.** It
  primed only the agent's own instructions, without the tool list or the rest
  of the system prompt, so the first question re-read all ~19K prompt tokens
  (34 s on Qwen3.6-35B-A3B). It now sends exactly what a turn sends, and the
  first question reads only its own ~50 tokens (5 s). A warm-up that fails is
  logged as a warning with its cause instead of an info line.
- **`/model` names the command that connects a cloud provider.** With no
  Fireworks or AMD gateway connection, the list told users to "connect this
  provider in the TUI provider settings", a screen with no obvious way in. It
  now says to run `/provider`, the command that opens it.
- **The TUI's provider picker works after GAIA's Lemonade restarts.** When the
  agent ran as the TUI's own child, its model-state ping kept naming the port
  Lemonade started on, so after a restart the picker said "Lemonade did not
  respond" while chat worked. With a local or cloud chat model the ping now
  reports the port the agent talks to, and it still never starts a stopped
  server. A Claude session still reports the port it started with.
- **The Agent UI's Skills settings list this agent's skills.** With the agent
  installed from the Hub, the page said the agent package was not installed
  and to run `gaia init`, which changed nothing: the bundled skills live
  inside the binary, where the UI could not read them. `GET /v1/gaia/skills`
  (contract **2.17**) now returns them.
- **A message sent right after Stop is answered instead of refused.** A stopped
  turn holds its session until its model call returns, so the next `/query`
  got `409 … is already running a turn` for as long as the stopped answer would
  have taken — about 40 s for a long one. It now waits for the stopped turn to
  finish (up to 240 s) and then runs. A turn that was not cancelled is still
  refused at once.
- **Documents attached to a chat now reach the agent.** In the Agent UI, a
  Hub-installed agent answered "no documents are indexed" about a file the user
  had attached, because the relayed turn never carried the chat's files.
  `/query` now takes a `documents` field (contract **2.16**): the agent indexes
  them before the turn, granting each exact file and not its folder, including
  a file attached partway through a conversation.
- **The first chat after the agent starts uses its own tools.** A session built
  while the start-up warm-up was still building could end up running the
  warm-up agent's tools, so a file it had just indexed read as access denied.
  Agents are now built one at a time.
- **Web requests work behind a corporate TLS-inspecting proxy.** HTTPS now
  trusts the operating system's certificate store, as pip does, instead of only
  Python's bundled list, so a proxy root such as Zscaler's no longer fails every
  fetch with `CERTIFICATE_VERIFY_FAILED`.
- **Starting the agent no longer downloads a model you skipped.** The HTTP
  sidecar's start-up warm-up skips the default local model when it is not
  downloaded, so someone using a cloud model is not handed a multi-GB download
  they never asked for.

### Notes

- Tracks sidecar contract `apiVersion` **2.17**; a differing major raises
  `VersionMismatchError`.
- `GET /v1/gaia/memory` (contract 2.13) answers the same read-only snapshot the
  stdio transport's `/memory` sentinel produces, so a daemon-supervised
  install of the flagship exposes `/memory` too, not just a subprocess one.

## [0.2.0] — 2026-09-16

### Fixed

- Windows npm launchers now find the Python daemon CLI even when npm passes the
  package script as argv[1], preserving unrelated tools in shared PATH directories.

### Added

- **Image generation, reachable out of the box.** "Draw me a red bicycle" now
  generates a PNG with local Stable Diffusion and reports the path; previously
  the tools existed behind a flag nothing turned on, so the agent just said it
  couldn't. Adds `generate_image`, `list_sd_models`, and `get_generation_history`
  (70 tools → 73) plus an `image_gen` bundle so per-turn selection can find them.
  Generating swaps the resident model, so the next reply waits for the chat model
  to reload. The `image-gen` starter skill covers prompt expansion and iterating
  on the previous image.
- TUI provider setup for Local, Fireworks AI, and AMD LLM Gateway, with masked
  runtime API keys, discovered models, and remote-inference status.
- **A project map at task start.** In a code repository the agent now opens
  every task knowing the directory shape, the likely entry points, which
  commands are installed, and the three platform differences that change
  command syntax — instead of discovering each one through a failed tool call.
  Capped at 600 prompt tokens. If the repository has no code index the map
  starts one in the background; `GAIA_PROJECT_MAP_AUTO_INDEX=0` turns that off,
  and `GAIA_PROJECT_ROOT` picks the project when the working directory is not
  it. See SKILL §11.
- **Three further client-visible refusals from `/query`.** Reusing a `run_id`
  that is still in flight gets `409` — it used to replace the live run, leaving
  it with no way to be cancelled. Supplying a `model` that differs from the one
  the `session_id` was built with gets `409` rather than silently answering on
  the old model. A request with an absent or empty `Host` header gets `400`
  rather than being served, closing a DNS-rebinding check that failed open.
  See SPEC §5 and §5.2.
- **Per-turn tool selection, now on by default for the flagship `full`
  profile.** The model is sent about 28 of its 84 tools on any one call — a
  fixed core plus whichever cohesion bundles the query matched — instead of the
  whole registry every time. No capability is lost: `load_tools` is an escape
  hatch the model calls mid-turn to pull in a bundle the selector missed; that
  bundle is appended for the rest of the turn (briefly above the cap, which the
  next turn restores) so the prompt already sent stays cached.
  `GAIA_DYNAMIC_TOOLS=0` turns the selection off, `GAIA_DYNAMIC_TOOLS_MAX`
  moves the cap and `GAIA_DYNAMIC_TOOLS_TAU` the match threshold.
- **One bundled skill ships enabled: `gaia-voice`.** It is a manifest `skills:`
  entry, so it is always on and rendered in full on every LLM call — 702 tokens
  of every prompt, and it declares no tools. It is the agent's honesty floor
  (don't claim work you didn't do, don't present empty output as a result,
  don't substitute a near-miss and report success), which is why it is not in an
  opt-in bundle the way a task skill is. No *skill set* ships enabled: the
  manifest's `skill_sets:` / `default_skill_set:` blocks stay commented out until
  an eval measures what loading several bodies costs. See SKILL.md §10.
- **A materially smaller fixed prompt on every call.** That always-on
  `gaia-voice` guidance was rewritten from 2,129 tokens to 676 with all of its
  behavioural rules intact. It had been a rationale document — every rule
  followed by the incident that motivated it — and the model needs the rule,
  not the incident report.
- **The `.installed` record is written after a verified sidecar install.**
  Staging the binary was only half an install: the daemon and the terminal UI
  both key "this agent is installed" on `~/.gaia/agents/gaia/.installed`, and
  without it the UI ran the REST sidecar as its own stdio child and the chat
  filled with uvicorn's startup log. It is written on a cache hit as well as a
  fresh download, so an install left by an earlier version repairs itself, and
  only for this host's own platform — a `--platform` fetch stages a binary for a
  different machine and records nothing. See SPEC §4.1.
- **`--allow-insecure-base-url`** — opt-in for a non-`https` `--base-url`, for a
  trusted local mirror.

### Changed

- **A `LEMONADE_BASE_URL` that already carries a path is now used exactly as
  written.** Previously any URL not ending in `/api/v1` had that suffix appended,
  so a reverse proxy configured as `https://proxy.example/lemonade` was silently
  rewritten to `https://proxy.example/lemonade/api/v1`. It now resolves to
  `https://proxy.example/lemonade` unchanged, and only a bare origin with no path
  at all gains `/api/v1`. If a proxied install starts returning `404` after
  upgrading, append the API path to the variable yourself.

### Fixed

- **A second `gaia serve` no longer reports success against a server it does not
  own.** With the port already taken, the incumbent answered `/health` while our
  own sidecar was still unpacking, so the start "succeeded", printed a ready URL
  for someone else's server, and the child then died of `EADDRINUSE`. The port is
  now checked before anything is spawned, and a taken one fails naming the port
  and how to find the process holding it.
- **Importing the package no longer changes a host app's error handling.** The
  crash and signal handlers reaped every sidecar *before* checking whether the
  host had its own handler, so an exception the host handled killed the sidecar
  and the host's next request got an unexplained `ECONNREFUSED`.
- **`gaia run` no longer breaks the terminal UI's `PATH`.** Hiding our own `gaia`
  shim removed the whole bin directory, which on a Homebrew or pipx layout also
  took `python3`, `lemonade-server`, and the real `gaia` with it — so the UI
  reported a missing CLI that we had hidden. A shared directory now moves to the
  end of `PATH` instead of being dropped.
- **Flags a command does not read are refused, not ignored.** `run --port 9000`
  parsed fine and came up on the default port; likewise `serve --component` and
  `serve --cache-dir`.
- **A failed install says what to do.** A download that could not be moved into
  place — usually a running sidecar holding the file on Windows — printed a raw
  stack trace.
- **`taskkill` failures name their reason.** Its exit code and stderr were
  discarded, so "Access is denied" surfaced ten seconds later as a generic
  timeout.
- **A sidecar that survives shutdown is still reaped at exit.** `shutdown`
  de-registered it before killing it, so one that survived both kill windows
  became a permanent orphan holding the port.
- **`serve` removes its signal handlers once it stops**, so Ctrl+C keeps working
  afterwards, and a repeat Ctrl+C during a slow teardown now says what it is
  waiting for instead of looking frozen.
- **A non-JSON reply from a sidecar probe raises a typed error** rather than a
  bare `SyntaxError` — the case where a proxy answers `200` with an HTML page.
- **`--port` no longer accepts what `Number()` would coerce**, so `--port 0x2710`
  is rejected instead of quietly binding 10000.

### Security

- **A desktop notification can no longer run code.** On Windows, `notify_desktop`
  rendered its message box by pasting the title and body into a PowerShell command
  string, so a `'` in either — text the model picks, and prompt-injected content
  can steer it — closed the string literal and the remainder ran as PowerShell.
  The command is now a fixed script that reads both values from the child's
  environment, and the tool now needs your approval before it runs, like the
  other tools that spawn a process (SKILL.md §8).
- **`resolveSidecarPath` / `resolveTuiPath` verify the binary before returning a
  path that gets spawned.** Both fed `spawn()` from a predictable cache path with
  no integrity check, so anything able to write `~/.gaia/agents/gaia/` got code
  run — despite the package documenting the SHA verify as its security boundary.
  They now re-hash against `binaries.lock.json`; pass `{ verify: false }` for a
  binary you built yourself. Note this makes them proportional to the binary's
  size — resolve once at startup, not per request.
- **`--base-url` requires `https`** unless `--allow-insecure-base-url` is passed.
  The pinned SHA already made a plaintext mirror non-exploitable, but tampering
  surfaced as a confusing `IntegrityError` instead of the transport failure it is.
- **A ~200MB artifact is never held in memory whole.** Downloads stream to disk,
  and the cache-hit check that re-hashes an already-installed binary — which runs
  on every `gaia run` — reads it in bounded chunks. Both hashes are computed
  incrementally, and a download is still verified *before* the file is moved into
  place.

### Fixed

- **Esc stops a running turn in the terminal UI without killing the agent.**
  The TUI used to kill the agent process, and on the released one-file binary
  that killed only the launcher: the cancelled tool call ran to completion and
  the surviving process consumed the next message. The first Esc now sends the
  agent a `cancel` control message, so the turn ends and the session keeps its
  loaded skills, "always" grants, history and full access. A second Esc stops
  the whole process tree.
- **A restart after a hard stop no longer turns full access back on.**
  The replacement agent is launched in the session's current permission mode
  instead of from the original flags, and the TUI says what the restart lost.

### Notes

- `gaia_agent` enforces a per-session caller-auth bearer on every `/v1/gaia/*`
  request, plus a loopback `Host` allowlist and non-loopback `Origin` rejection.
  This package mints no token, so a sidecar it spawns comes up in dev mode (token
  check skipped, loudly warned, Host/Origin still enforced) — pass your own
  through `spawnSidecar`'s `env` to turn it on. See SPEC §5.4.

## [0.1.1] — 2026-08-21

First working release. `npx @amd-gaia/gaia` is now the single command that gets a
user running GAIA: it fetches and verifies everything GAIA needs and drops them
into the terminal UI. Before this there was no packaged path at all — the flagship
agent had to be run from a repo checkout with a Python environment, and reaching
the terminal UI meant building it from source.

### Added

- **`503` from `/query` at session capacity.** When every retained session
  slot is busy and none is idle enough to evict, starting a new session
  returns `503` with the reason in `detail` — retryable, distinct from a
  bug-shaped `500`. See SPEC §5.2.
- **Per-turn skill-body selection.** A loaded skill stays loaded, but its body
  only renders in the prompt on turns whose query matches its description; the
  rest collapse to a one-line menu the model re-activates with `load_skill`.
  `GAIA_DYNAMIC_SKILLS=0` turns the selection off, `GAIA_DYNAMIC_SKILLS_TAU`
  overrides the match threshold, and an embedder outage disables it for the
  session (every body renders — capability is never lost to a failed match).
- **`gaia run` (the default command)** — resolves the host platform, fetches and
  SHA-256 verifies both binaries, then launches the terminal UI and propagates its
  exit code. Arguments after a bare `--` are forwarded to the TUI verbatim.
- **Dual-binary delivery.** The package installs two published artifacts: the
  frozen agent sidecar (`gaia-agent`), published by this package's own release,
  and the terminal UI (`gaia-tui`), which is the published **`terminal-hub`**
  component. The TUI is consumed, not rebuilt — it is byte-for-byte the binary a
  full GAIA install runs as `gaia tui`, so an npm user and a core user cannot end
  up on terminal UIs that behave differently. A second build under this package's
  own lane would have been the same bytes at a different version under a third
  naming convention, and the two would have drifted.
- **`binaries.lock.json` `schemaVersion` 3.0** — a component-keyed checksum
  manifest where **each component carries its own `componentVersion`, `baseUrl`
  and `platforms`**. Component-first rather than the email agent's flat `binaries`
  map because the two differ in every dimension: hub lane, version, and platform
  coverage (terminal-hub covers arm64 Linux and arm64 Windows; the PyInstaller
  sidecar does not). A single shared base URL cannot address two lanes, so a
  `1.x`- or `2.x`-shaped lock is rejected at load with an error naming the schema.
- **Terminal-hub artifact naming is handled in data.** That lane names its Windows
  builds `gaia-win-x64.exe` / `gaia-win-arm64.exe`, while platform keys come from
  `process.platform` and say `win32`. The lock keeps the `win32-*` key and carries
  the hub's spelling in `filename`, so nothing branches on platform to construct a
  URL. The mapping is asserted on both sides (`TUI_ARTIFACT_NAMES` in
  `src/platform.ts` and in the lock generator) because a wrong name there is not a
  build failure anywhere — it is a 404 on a user's first run.
- **Mandatory SHA-256 verification.** Every download is hashed and compared
  against the lock before it is written. A mismatch deletes the download and
  raises `IntegrityError` naming expected vs actual. A placeholder hash blocks the
  fetch before any network call. There is no flag that relaxes either.
- **`gaia fetch`** — download and verify without launching; prints JSON. Supports
  `--component` and `--platform` for cross-platform staging in CI.
- **`gaia serve`** — run the agent sidecar alone on `127.0.0.1:8141` for
  integrators who want the REST surface without a daemon or a UI. Health-polls
  `GET /health`, checks the contract version, and tree-kills on exit. Port `4001`
  is refused.
- **`gaia version`** — prints, per component, its version, the URL it is fetched
  from, and its platform matrix.
- **Programmatic exports** — `fetchAll`, `startSidecar`, `shutdown`, `runTui`, the
  platform helpers, and the typed error classes, for embedding GAIA in another
  app.

### Notes

- The sidecar is installed into `~/.gaia/agents/gaia/`, the GAIA daemon's own
  cache directory. The daemon spawns and supervises the sidecar; putting an
  already-verified binary where it looks turns its fetch into a cache hit instead
  of a second large download. `run` therefore does not spawn a sidecar itself —
  the terminal UI reaches agents through the daemon relay and never holds a
  sidecar token, so a second process would only contend for the port. `serve` is
  the direct path for callers who do want to own it.
- The TUI is installed as `gaia-tui`, never as `gaia`, so it cannot shadow the
  `gaia` bin shim npm places on `PATH` — the terminal-hub artifact itself is named
  `gaia-<platform>`, which is why the lock separates `filename` from `executable`.
- Because the TUI comes from the `terminal-hub` lane, this package cannot be
  released until that component is published at the version the lock pins. The
  release fails loudly naming the required version; it never falls back to
  building its own TUI. Each terminal-hub artifact is additionally cross-checked
  against the hub's own server-side SHA-256 before its hash enters the lock.
- Requires Node.js 18+ (built-in `fetch`), a running Lemonade Server for
  inference, and the `gaia` Python CLI 0.25.2+ on `PATH` for the daemon the TUI
  starts. 0.25.2 is the first core that can run the current release; on an
  earlier core the UI starts with nothing behind it.
- The sidecar has no arm64 Linux or arm64 Windows build. On those platforms the
  run stops with an error naming the platform and the supported set rather than
  launching a UI with no agent behind it.
