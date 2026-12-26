# Egress check and chat retention

> **Status:** implemented in both harnesses (egress) and in the Agent UI, the TUI and
> the messaging adapters (retention).

## 1. Egress check: ask before private data leaves through a web tool

**Problem.** Within one turn the agent can read private data (mail, memory, past chats,
the clipboard, connectors and MCP servers, documents, files outside the chat's
folders) and then call a web tool that never asks: a fetch with a query string, a
search, a page opened or typed into. Content the agent reads can tell it to do exactly
that. Nothing tied what leaves to what the turn read.

**Options.**

| Option | Catches | Cost |
|---|---|---|
| A. Ask for every web call once anything private was read | Everything | A prompt on most research turns: "read my mail, then look up the sender's company" asks every time. Approval fatigue, rejected. |
| B. Block web tools after a private read | Everything | Fails the task instead of asking. Against "gates ask, never fail". |
| C. **Ask only when the outbound call carries text the turn read from a private source** | Copied, re-encoded or split private text | Content matching per call; misses a paraphrase |
| D. Taint the model's whole context and track flows | In theory everything | Not possible with an LLM in the loop |

**Choice: C, behind a per-turn flag.** A turn starts clean. Each private read sets the
flag and keeps the text it returned. While the flag is off, no web call is examined.
Once it is on, a model-initiated outbound call asks first when its payload holds that
text. The payload is the URL (host labels, path segments, query keys and values,
fragment), a search query, text typed into a page, or an MCP tool's string arguments.
A `browser_batch` call is judged by its steps, in order, as if each were its own call. Its one approval card names every place private text would go.

What counts as holding private text:

- **A run of 16 letters or digits** that also appears in a private read, compared with
  case, spaces and punctuation removed. A sentence copied into a query or a path matches;
  a two-word search that happens to share words with a mail does not.
- **A distinctive token** of any length that appears in a private read: an email
  address, a run of 9 or more digits (phone, account and card numbers), or a word of 8
  or more characters that mixes letters and digits (keys, codes, passwords).
- **Decoded forms.** Each fragment is also checked after percent-decoding, base64
  (standard and URL-safe) and hex decoding, so re-encoding does not hide the text.
- **Splits across calls.** Fragments that are new this turn are appended, in order, to a
  per-turn stream, and runs that end in the current call are checked against it. A secret
  cut into pieces over several fetches to the same site is caught when the piece that
  completes it is sent. Fragments that repeat (the host, a fixed parameter name) are not
  appended, so they do not break the run apart.

It never asks:

- **Under Full access.** Nobody is asked about anything.
- **For a call the user's own message requested.** That means a URL the message names,
  or a web search, page visit or form fill the message asks for in words ("search the
  web for…", "open that link", "fill in the form"). The phrase must not be negated.
- **For text the user typed.** Runs and tokens that appear in this turn's message are
  not private.
- **For a link the private source itself contains,** fetched exactly as written: the
  page receives only what its own sender put in the link.
- **For plain search or fetch** whose payload holds none of the turn's private text.

The prompt is a one-time approval with a risk note naming the source ("text this turn
read from your mail"). "Always" is not offered: a grant cannot cover future content.
In an unattended run the call is reported as not run for lack of approval, like any
other gated call. Image-only reads (a screenshot) set the flag but have no text to
match.

**Where it lives.** gaiapy: `gaia.agents.base.egress` holds the matcher. `Agent`
records private reads where every tool result is already noted (`note_seen`), resets
them at the start of each turn, and asks through a confirmation hook that adds the risk
note. gaiacpp: `gaia/egress.h` holds the same matcher. `GaiaAgent` builds the private
text from the turn's own tool-call records, and the registry gained a per-call gate
(`setCallGate`) that sends an otherwise ungated call through the normal approval path.

**Known limits.** A model that paraphrases or translates private text, reverses it, or
cuts it below 16 characters per piece and reorders the pieces is not caught. These
take deliberate, multi-step effort from injected content, and catching them would need
option A's prompts. Shell commands are not a web tool here; they keep their own gate.

## 2. Chat retention: "Delete chats older than N days"

**Problem.** Chats in the Agent UI, TUI sessions and the transcripts messaging adapters
keep are stored until the user deletes them one by one.

**Options.** (a) a fixed default expiry: deletes data users expect to keep; (b) a
per-chat expiry: more UI for little gain; (c) **one opt-in, global setting.**

**Choice: (c).** `chat_retention_days` in `~/.gaia/config.json` (`gaia config set
chat_retention_days 30`). `0`, the default, keeps everything. Settings › Privacy in the
Agent UI and `/retention` in the TUI read and write the same key.

- **Agent UI.** On start, every six hours, and right after the setting changes, chats
  whose last activity is older than N days are deleted through the same path as the
  Delete button: memory, undo copies and summary go with them. Pinned chats and a
  chat with a turn running are kept.
- **TUI and messaging adapters.** Both keep transcripts under `~/.gaia/tui/history/`.
  The TUI at start and on `/retention`, and the messaging bridge at start, remove the
  transcript and its index files when every one of them is older than N days and no
  agent holds the session open.
- **Deletion removes the data.** The Agent UI database now runs with SQLite
  `secure_delete`, so a deleted row's bytes are overwritten, and a sweep truncates the
  write-ahead log afterwards. A transcript file is overwritten with zeros before it is
  removed. (An SSD may still keep old blocks; full-disk encryption is the answer to
  that, not GAIA.)
