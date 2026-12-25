# Flagship baseline: Qwen4-35B-A3B on Loom, Strix Halo

The scenario-eval baseline for `Qwen4-35B-A3B-UD-Q4_K_XL-Loom`, Qwen4 compiled for AMD's Loom
runtime: the Loom build GAIA offers, tagged Experimental, where Lemonade runs Loom and it
fits beside other apps, such as a 128 GB Strix Halo. It is measured on the Strix Halo pool by
[`eval_flagship.yml`](../../../../.github/workflows/eval_flagship.yml) when a dispatch picks
it (`-f model=Qwen4-35B-A3B-UD-Q4_K_XL-Loom`); otherwise the pool's tiers score `halo_model` in
[`eval/ci_tiers.json`](../../../../eval/ci_tiers.json).
[`gaia-flagship-qwen-loom-gaiacpp/`](../gaia-flagship-qwen-loom-gaiacpp/) holds the same
for the gaiacpp harness.

**It has no scorecards yet.** Until it does, every category is reported as NO
Qwen4-35B-A3B-UD-Q4_K_XL-Loom BASELINE YET and is not compared. That is not a pass: a full sweep
reports it, and any other dispatch fails.

`meta.json` already names the model, the Claude driver and judge (`eval_model`) and the
pool. A run must match them: the workflow refuses a baseline directory whose `model` is
not the model under test, and `gaia eval agent --compare` exits 3 for a scorecard measured
with a different agent model or eval model. The GGUF baseline in
[`gaia-flagship-qwen/`](../gaia-flagship-qwen/) is never used for a Loom run.

## Capturing it

Only from a real run on the pool. Never write, estimate or edit a number here.

1. Take a **full sweep** on the Loom build:
   `gh workflow run eval_flagship.yml --ref <tag> -f tier=full -f model=Qwen4-35B-A3B-UD-Q4_K_XL-Loom`.
   A smoke run covers 30 scenarios and is not a baseline. The ref must pin Lemonade
   2026.50.10 or later (`LEMONADE_VERSION`), the first that serves Qwen4 on Loom, and each
   lane's **Live checks for the model under test** step must have passed.
2. Check it measured everything: each lane's integrity gate is clean, no lane ran out of
   Claude quota (zero-token errors fail the run), and each scorecard's
   `config.agent_model` is `Qwen4-35B-A3B-UD-Q4_K_XL-Loom` and `config.model` matches `eval_model`.
3. Download each lane's `eval-<lane>` artifact and copy `<category>/scorecard.json` here,
   unedited, as `scorecard_<category>.json`.
4. Fill in `meta.json` from that run: `commit`, `date`, `source_run` (the run URL),
   `iterations`, `categories`, `scenarios`, `passed`, `pass_rate`, and replace `purpose`.
5. Open a PR with the files and the run link. One run is one sample, so re-run any lone
   PASS-to-FAIL against it before calling it a regression.

The full sweep leaves out the weekly backlog's `leaves_full` scenarios
([`eval/ci_tiers.json`](../../../../eval/ci_tiers.json)), so this baseline has none of
them. That is deliberate: they always fail, and the weekly run's trend artifact is their
measure. To change `eval_model`, re-capture every scorecard.
