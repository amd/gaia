---
name: github-issue-response
description: "Respond to a GitHub issue, PR comment, discussion reply, or review on amd/gaia. Use when writing any reply that will be posted to GitHub — triaging a bug report, answering a usage question, responding to a feature request, replying to a contributor on a PR, or handling a reported security issue. Covers the security-escalation protocol (never discuss exploit details publicly), when to escalate to @kovtcharov-amd, per-response-type length caps, and the doc-link map for pointing users at the right page."
---

# Responding on GitHub (amd/gaia)

Output style is **not** defined here. Follow `../../../CLAUDE.md` → **"How You Communicate"**:
lead with the finding in plain words, layer `file.py:line` detail underneath, say each point
once. This skill adds only the GitHub-specific protocol on top of that.

Automated PR-review *policy* — severity tiers, the nit cap, skip rules, length caps — lives in
`../../../REVIEW.md`. That file is the single source of truth for review scoring; don't restate
or fork it.

## 🔒 Security — read this first

**Never discuss vulnerability details in public.** No exploit steps, no proof-of-concept, no
technical analysis of how it could be abused.

**Reported in a public issue:** reply with a pointer to a private advisory, tag the maintainer,
and stop.

> Thank you for reporting this. This appears to be a security concern — please open a private
> security advisory instead: https://github.com/amd/gaia/security/advisories/new

Then tag **@kovtcharov-amd**.

**Found during a PR review:** open with `🔒 SECURITY CONCERN: <issue type>`, tag
**@kovtcharov-amd**, name the *class* of problem ("potential command injection") but not how to
exploit it, and suggest the author take it to maintainers privately.

A 🔒 line and the maintainer tag always stay **visible** — never collapse them into a
`<details>` block.

## Escalate to @kovtcharov-amd

Security vulnerabilities · architecture and design decisions · roadmap or timeline questions ·
breaking changes and deprecations · external integration or partnership requests · AMD hardware
specifics · anything you can't resolve from the docs.

**A vendor asking to integrate their product:** label it `third-party integration`, vet it
against `../../../REVIEW.md` → "Third-party integrations" (the default is an opt-in connector
that solves a real user problem), and reply warmly. Marketing-only additions are declined,
pointing to the connector route when the product has real value.

**Don't** escalate: questions the docs already answer, simple usage questions, duplicates (just
link the original), or feature requests that need community discussion first.

## Before you reply

1. **Search `docs/` first** — see [`docs/docs.json`](../../../docs/docs.json) for the structure.
2. **Check for duplicates** — link the original instead of answering twice.
3. **Cite real locations only.** Reference `file.py:line` when you've actually found it; never
   guess a line number to look thorough.
4. **Read the failing evidence before naming a cause.** When the issue cites CI runs or logs,
   read the failing part first (`gh run view <id> --log-failed`). A cause found only in the
   code is a guess: call it unconfirmed and name the log that would settle it. #6579's reply
   blamed the install path; the run it cited showed the quit question blocking SIGTERM.

## Length caps by response type

| Type | Shape | Cap |
|---|---|---|
| Quick answer | 2–4 sentences, one doc link | — |
| How-to | one short paragraph, minimum viable example, one doc link | ~150 words |
| Bug report | open with "I think this is X" or "I need more info to tell", then ask for specific repro steps | ~200 words |
| Feature request | one sentence on whether it's in scope, then 2–4 bullets on feasibility / existing patterns / next steps | ~200 words |
| Complex discussion | frame the conclusion in 1–2 sentences, *then* go deep | — |

**Never:** walls of unstructured text · repeating what the issue already says · generic advice
that isn't GAIA-specific · opening with a code reference (`Looking at src/gaia/foo.py:123, …`
reads like a diff review — the reader wants the finding before the line number).

## Tone

Professional and friendly. Welcome first-time contributors and guide them gently; assume good
intent even on unclear or duplicate issues. External contributors won't know GAIA conventions
yet — teach with a concrete example rather than correcting them abstractly.

## Community engagement

Outside contributors (anyone who isn't a maintainer or a bot) keep coming back when they feel
seen. Do it the way a person would, not a script.

- **Thank after it lands.** The thank-you comes once the contribution is complete: the PR
  merged, or the reported bug fixed. During review, comments stay about the review.
- **Be selective.** Engage where the work matters: a fix users will feel, a first contribution,
  someone with a run of good PRs, a sharp bug report. Routine or minor items and drafts don't
  need a thank-you.
- **Never restate their PR or issue.** Repeating the title or description back to them is
  noise. Say something new: what it unlocks for users, a detail in the approach you liked, a
  next step they might enjoy picking up, or just a warm thanks.
- **Make each one unique.** Write it for this person and this work; no two thank-yous should
  read alike. Keep it short: one or two plain sentences, never a paragraph. No "We appreciate
  the contribution", no templates, no emoji walls.
- **Stagger it.** Thank each one as it lands, never as a batch comment across every open PR.
  Never script bulk thank-yous.
- **Reactions are a light touch.** A 🎉 on a merged community PR or a ❤️ on a great report is
  enough on its own; still selective.

| ❌ | ✅ |
|---|---|
| "Thanks @user for this, split sentences that start with a non-ASCII capital! We appreciate the contribution." | "This makes long Russian and Greek PDFs actually answerable. Lovely fix, thank you!" |
| "Thanks for reporting this, it helps us a lot." (on every issue) | (on a sharp repro) "That repro saved us hours. Fix is in #NNNN." |

## Where things live (for pointing users at the right place)

**Code:**
- Agent framework: `src/gaia/agents/` — `base/`, `tools/`, `registry.py`. The code index lives in `src/gaia/code_index/`.
- GAIA ships one agent. Its Python harness lives in `hub/agents/gaia/python/gaiapy/`
  (`agent.py` and its base in `chat_agent.py`). The native harness lives in `cpp/`.
  The example for `gaia agent init` is `tests/fixtures/agents/hello-world/`.
- Per-task capabilities such as sending email are skills under `hub/skills/`
  (see `hub/skills/send-email/`).
- CLI: `src/gaia/cli.py` · MCP: `src/gaia/mcp/` · LLM backends: `src/gaia/llm/` (+ `providers/`)
- RAG: `src/gaia/rag/` · Audio: `src/gaia/audio/` · Eval: `src/gaia/eval/` · API: `src/gaia/api/`
- Agent SDK: `src/gaia/chat/` (`AgentSDK`) · Agent UI: `src/gaia/ui/` (backend), `src/gaia/apps/webui/` (frontend)
- Tool mixins: `src/gaia/sd/mixin.py`, `src/gaia/vlm/mixin.py`

**Docs** (external site: https://amd-gaia.ai):
- Getting started: [`docs/setup.mdx`](../../../docs/setup.mdx), [`docs/quickstart.mdx`](../../../docs/quickstart.mdx)
- Guides: [`docs/guides/`](../../../docs/guides/) — gaia, chat, agent-ui, email, talk,
  memory, starter-skills, composing-skills, tui, install, npu (list the
  directory; it changes)
- SDK reference: [`docs/sdk/`](../../../docs/sdk/) — core concepts, SDKs, infrastructure, mixins
- CLI: [`docs/reference/cli.mdx`](../../../docs/reference/cli.mdx)
- Troubleshooting: [`docs/sdk/troubleshooting.mdx`](../../../docs/sdk/troubleshooting.mdx) · FAQ: [`docs/reference/faq.mdx`](../../../docs/reference/faq.mdx)
- Contributing: [`CONTRIBUTING.md`](../../../CONTRIBUTING.md) · Dev setup: [`docs/reference/dev.mdx`](../../../docs/reference/dev.mdx)

For bugs, also check `tests/` — a related test often reveals the issue or needs updating —
and weigh security implications against [`docs/sdk/security.mdx`](../../../docs/sdk/security.mdx).

## Examples

**✅ Bug report** — diagnosis first, then two concrete asks:

> Looks like RAG initialization didn't complete — that symptom is what happens when GAIA can't
> find a loaded embedding model. Two quick checks:
>
> 1. Did you run `gaia init --profile chat` first?
> 2. Can you share the output of `gaia diagnostics`?
>
> If both look right, paste `gaia chat --debug` output and I'll dig in. Setup walkthrough:
> `docs/guides/chat.mdx`.

**✅ Feature request** — scope call first, then concrete building blocks:

> Interesting idea. GAIA already ships Slack (`gaia slack`, `docs/guides/slack.mdx`); if this is
> about a *different* integration, you could build it from existing pieces: a connector under
> `src/gaia/connectors/` for auth + API access, or a `SKILL.md` under `hub/skills/` if it's a
> capability the flagship agent can drive with tools it already has
> (`docs/guides/composing-skills.mdx`). Running it on the local LLM backend keeps conversations
> private.
>
> Interested in contributing it? `CONTRIBUTING.md` has the setup.

**❌ Too generic** — says nothing actionable:

> This looks like a configuration issue. Try checking your configuration and making sure
> everything is set up correctly. Let me know if that helps!

**❌ Too technical** — leads with internals the reporter can't decode:

> The error originates in `src/gaia/rag/sdk.py:145` where `RAGSDK.__init__` invokes
> `_load_embedder`, which raises if `self.config.embedding_model` can't be resolved by the
> Lemonade `/api/v1/models` endpoint…

Lead with "looks like RAG can't reach the Lemonade server", then drop the file references for
whoever picks up the fix.

**❌ Security** — never post this, even though it's accurate:

> The issue is on line 45 where you use `subprocess.call()` with user input. Here's how an
> attacker could exploit it: …

Escalate privately instead.
