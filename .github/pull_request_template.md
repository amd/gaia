<!--
Thanks for contributing to GAIA! Every PR must reference a GitHub issue —
see CONTRIBUTING.md (https://github.com/amd/gaia/blob/main/CONTRIBUTING.md)
if you don't have one yet.
-->

## Why this matters

<!--
Two or three sentences: what was broken or missing before, and what works now.
Lead with what a user or reviewer notices, not with what the code does. See
"PR Descriptions" in CLAUDE.md.
-->

## Linked issue

<!--
Required. Use a closing keyword so the issue auto-closes on merge.
Example:  Closes #123
If this PR only partially addresses an issue, use `Refs #123` instead.
-->

Closes #N <!-- replace N with the issue number, e.g. Closes #123 -->

## Test plan

<!--
How can a reviewer verify this works? Specific commands beat vague prose.
Mix automated and manual checks as needed.
-->

- [ ]

## Evidence

<!--
Real-world proof matched to the surface you changed — GAIA tests on the surface a user
actually touches. Green unit tests alone are not evidence. **Embed screenshots here in
the description** as `![caption](https://raw.githubusercontent.com/<owner>/<repo>/<branch>-evidence/…png)`
so they render on the PR — use a raw.githubusercontent.com URL (an R2/assets.amd-gaia.ai
image gets camo-proxied and often won't render inline). Not a bare link, not comment-only.
Mark a surface N/A (with a reason) if the change doesn't touch it; delete the whole section
only for pure internal/docs/CI changes.
-->

- [ ] **Agent exposed in the Agent UI** (Chat, Email, …) — live browser (Playwright) **screenshot(s)**, before→after (required; text evidence does not substitute)
- [ ] **MCP tools / servers** — a live MCP client call + response (Agent UI MCP: `gaia mcp serve`)
- [ ] **CLI** — the `gaia <subcommand>` you ran and its actual output
- [ ] **HTTP API / REST** — the real request and the response (status + body)

## Checklist

- [ ] I have linked a GitHub issue above (`Closes #N` / `Fixes #N` / `Refs #N`).
- [ ] I have described **why** this change is being made, not just what changed.
- [ ] Nothing new leaves the user's PC without their yes ([Privacy First, Always](../CLAUDE.md#important-privacy-first-always)).
- [ ] I have run linting and tests locally (`python util/lint.py --all`, `pytest tests/unit/`).
- [ ] I have attached **real-world evidence matched to the surface I changed** (see Evidence above), or marked each surface N/A.
- [ ] I have updated documentation if user-visible behavior changed (see [CONTRIBUTING.md](../CONTRIBUTING.md)).
- [ ] A change to the desktop app updates its user guide (`docs/guides/agent-ui/`), or says here why none is needed.
