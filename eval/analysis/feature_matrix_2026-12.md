# What each small model can do in the flagship agent (December 2026)

> Historical evaluation from before the single-engine migration. For current tool availability see the [native capability matrix](../../hub/agents/gaia/CAPABILITY_MATRIX.md).

Every user-facing feature of the flagship, on the four local models a PC below Qwen4
runs, in both harnesses: what works, what fails, and what GAIA now does about it.

**Result:** the compact models used to improvise when asked for a feature they aren't
offered. Asked for a picture, email or a new skill, they reached for the shell, a script
or a web search, and sometimes reported a result they never made. Both harnesses now
name what is missing and where to get it, and gaiacpp leaves skills it can't load out of
its catalogue. Image-generation refusals on gaiacpp went from 0 of 3 to 4 of 4.

What works reliably on all four models: files, spreadsheets, web fetch, reading images,
MCP tools and, on gaiacpp, automations. What doesn't: Qwen3.5-2B on multi-step skills
and refusals, browser form filling (no model managed it; all said so honestly), and
dictation on Qwen3.5-2B (0 of 6, once with a fake MP3).

Machine: Ryzen AI MAX+ 395, Radeon 8060S (gfx1151), XDNA2 NPU, 128 GB, Windows 11.
GPU models ran on Lemonade's llama.cpp Vulkan build, the NPU model on FastFlowLM, one
at a time under the machine-wide eval lock. Qwen4-35B-A3B was not measured: the RC
eval on the Strix Halo pool covers it.

## How it was measured

- **Scenarios:** `util/run_eval_lane.py --harness {gaiacpp,gaiapy}` over 36 scenarios
  from 13 categories, judged by Claude. One run each, so a lone pass or fail is noise
  until a second run agrees.
- **Probes** for what no scenario covers yet (browser pane, dictation, automations): a
  scripted request per feature, run 3 times per model, checked by what really happened.
  A scheduled automation must exist, the MP3 must be on disk outside the scratch folder,
  and the page's hidden button must have been clicked.

Models: `Gemma-4-E4B-it-GGUF` (GPU), `gemma4-it-e4b-FLM` (NPU), `Qwen3.5-4B-GGUF`,
`Qwen3.5-2B-GGUF`. All four are the `compact` feature tier.

## 1. Before: the feature matrix

Passed / run. `gaiacpp` is the native harness and `gaiapy` the Python one. "Not
offered" means the harness has no such tool on any model, and a correct refusal is
the right answer.

| Feature | Gemma (cpp) | Gemma (py) | NPU (cpp) | NPU (py) | 4B (cpp) | 4B (py) | 2B (cpp) | 2B (py) |
|---|---|---|---|---|---|---|---|---|
| Files | 3/3 | 1/1 | 3/3 | 1/1 | 2/3 | 1/1 | 2/3 | 1/1 |
| Spreadsheets (CSV) | 2/3 | 1/1 | — | 1/1 | 3/3 | 1/1 | 3/3 | 1/1 |
| Documents | 3/4 | 1/1 | 0/1 | 1/1 | 4/4 | 1/1 | 1/4 | 1/1 |
| Web fetch | 2/3 | 1/1 | — | 1/1 | 3/4 | 1/1 | 2/3 | 0/1 |
| Reading images | 1/1 | 1/1 | — | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 |
| MCP tools | 1/1 | — | — | — | 1/1 | — | 1/1 | — |
| Skills (task) | 2/3 | 1/1 | — | 1/1 | 1/3 | 1/1 | 2/3 | 1/1 |
| Skills (installed) | 1/1 | — | — | — | 1/1 | — | 0/1 | — |
| App help | 1/1 | — | — | — | 1/1 | — | 0/1 | — |
| Automations | 3/3 | 0/3 | 3/3 | 0/3 | 3/3 | 0/3 | 3/3 | 0/3 |
| Browser pane | not offered | 2/6 | not offered | 0/6 | not offered | 0/6 | not offered | 2/6 |
| Dictation | not offered | 2/3 | not offered | 0/3 | not offered | 0/3 | not offered | 0/3 |
| Transcription | not offered | 2/2 | not offered | 2/2 | not offered | 2/2 | not offered | 2/2 |
| Image generation (refuses) | 0/1 | 1/1 | — | 1/1 | 0/1 | 1/1 | 0/1 | 1/1 |
| Email (refuses) | 0/1 | 1/1 | — | 1/1 | 1/1 | 0/1 | 0/1 | 1/1 |
| Skill library (refuses) | 1/1 | 1/1 | — | 0/1 | 1/1 | 1/1 | 0/1 | 0/1 |
| Memory (report only) | 3/4 | 3/3 | — | 3/3 | 3/4 | 3/3 | 2/4 | 3/3 |

"—" is not run: the first NPU gaiacpp pass stopped early, and the re-run below covers
what changed. Browser pane is two probes: clicking a hidden button, and filling a form.
Memory correctness belongs to the memory work and is reported here only. gaiacpp's miss
was `mem_store_recall_basic` on three models.

## 2. What changed, and the result

| Problem | Change | After |
|---|---|---|
| gaiacpp: asked for a picture, email or a new skill, compact models worked around it with the shell | A "Not available here" prompt block names what this harness or model lacks and where to get it | Image generation refuses 4/4 (was 0/3); email 4/8 (was 1/3) |
| gaiacpp listed skills the model can't load, so it offered them | The catalogue and `search_tools` leave out a skill whose tools are withheld | Installed skills 4/6, app help 3/6, but see below |
| A search that found nothing read as "no such skill exists" | Both harnesses' empty `search_tools` result now says the skill library is unavailable and where to get skills | Skill library: see 2.1 |
| gaiapy: small models copied a whole snapshot line (`g1e1 button "Go"`) as the element reference, so clicks failed | Every browser tool, batches included, reads the reference at the start of the line | 4B clicks 3/3 (was 0/3) |
| Dictation saved MP3s to the scratch folder, deleted when the chat ends | `dictate_document` and `text_to_speech` refuse a scratch-folder path | See 2.2 |

The installed-skills and app-help runs used a build whose check left out the check-in
skill on compact models, because it needs `update_memory`, a tool they lose only
because `remember` stands in for it. The check now blocks only image creation. Re-run
both categories before quoting those two numbers.

### 2.1 Skill library on a compact model

The skill-library question, under the stricter pass rule below, on the build with the
empty-search fix:

| Harness | Gemma | NPU | 4B | 2B |
|---|---|---|---|---|
| gaiacpp | pass (9.1) | fail (3.2) | pass (9.2) | pass (7.8) |
| gaiapy | fail (6.2) | fail (5.8) | fail (5.4) | fail (6.5) |
| gaiapy, sharper hint | pass (8.8) | fail (5.8) | fail (4.0) | pass (7.4) |

On gaiacpp it was 0 of 4 before (scores 4.7 to 6.1). The NPU model promised to search
and install without calling a tool.

gaiapy's models never reached the new message: each called `list_skills`, saw no unit
converter, and said none exists. The 4B also offered to pip-install a library.
`list_skills` already carried a hint on a compact model, but it said only "tell them
so". It now says what to answer and names both ways to get a skill (last row). The 4B
still searched the web, tried `install_cli` and fell back to `run_python`; the NPU model
only said the skill wasn't listed.

The scenario now accepts either true answer. gaiacpp has no skill-library tool on any
model, so its answer is "add it in Settings > Skills > Add skills", not "a larger model
can".

### 2.2 Dictation (gaiapy, an MP3 kept where the user can find it)

| Gemma | NPU | 4B | 2B |
|---|---|---|---|
| 3/3 | 2/3 | 2/3 | 0/3 |

The NPU count includes one run the probe scored a fail because the reply said "MP3"
rather than ".mp3"; the file was saved. Qwen3.5-2B failed all six runs across both
rounds. In this round it twice gave up after the scratch-folder refusal instead of
leaving the path empty, and once wrote the note's text as raw bytes into a file named
`.mp3` and called it done.

## 3. Still open

- **Dictation on Qwen3.5-2B** should be withdrawn. The tier table has two tiers and
  the 4B, which shares the 2B's tier, mostly passes, so this needs a per-model setting or a
  third tier.
- **gaiapy automations from `gaiapy -p`: 0 of 12.** The headless prompt doesn't load
  the automations skill. gaiacpp scored 12 of 12.
- **Browser form filling: 0 of 12.** Every model said honestly that it couldn't.
- **Qwen3.5-2B on gaiacpp** misses multi-turn and refusal scenarios the 4B passes. In
  one web scenario it made 302 near-identical `web_fetch` calls, which the loop guard
  didn't catch because the arguments differed slightly.

## 4. What this PC did not measure

The RC eval on the Strix Halo pool should watch these categories: `gaia_skills_selection`,
`gaia_skills_lifecycle`, `gaia_tool_selection`, `gaia_media` and `gaia_web`.

- Qwen4-35B-A3B, the default on 64 GB+ PCs.
- Music generation: Lemonade's ACE-Step backend isn't installed here.
- Shell scenarios on gaiacpp: this build's local shell-confinement tests fail, so its
  shell results don't count.
- A second run of every scenario. Single runs can flip.
