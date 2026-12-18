# Fine-tuning a small model as GAIA's agent

These scripts train a LoRA adapter so a small local model (Qwen3.5-2B, the bottom of
GAIA's model ladder) works better as GAIA's agent, then measure whether it did. A
stronger "teacher" model plays the agent on practice scenarios. The turns the eval judge
passes become training data. The student is trained on them on a rented GPU and compared
with the untuned model on GAIA's own evals.

It is developer tooling, not part of the product. The scripts are written for Git Bash on
Windows, where they were used. Recording and the eval queues call PowerShell, `netstat`
and `taskkill`, so they won't run as-is elsewhere. Training runs on a Linux pod.

```
record/    1-2. record teacher trajectories, convert them to training rows
train/     3.   train the LoRA on RunPod
evaluate/  4.   base vs adapter: speed, GAIA smoke tier, ai-pc-evals
env.sh     settings every script sources
```

## Cautions

- **RunPod costs money.** `pod_train.sh` rents a 48 GB+ GPU, billed by the hour
  (`train/runpod_ctl.py gpus` lists current prices). It terminates the pod on every exit path,
  including errors and Ctrl-C. A pod created by hand with `runpod_ctl.py create` bills
  until you run `runpod_ctl.py delete POD --yes`. Check https://console.runpod.io/pods
  after any interrupted run.
- **Train only on held-out `train_*` scenarios, never on eval sets.** Rows recorded from
  the smoke tier, a CI lane or ai-pc-evals would leak the answers into the adapter and
  make every later score meaningless. The `train_*` scenario categories are not in this
  directory or in GAIA's eval corpus yet. Point `FT_GAIA_CHECKOUT` at a checkout that
  has them.
- **One local eval at a time.** Two evals on one Lemonade evict each other's model (see
  CLAUDE.md). Run each GPU-using queue under `hold_lock.py`, which takes GAIA's
  machine-wide eval lock and holds it across every category of the queue:
  `python evaluate/hold_lock.py my-label -- bash evaluate/eval_queue.sh ...`.
  Create `$FT_WORK/PAUSE` to stop a waiting queue from taking the lock.
- **Record and evaluate on the same `gaiacpp` build.**
  `.claude/skills/finetuning-gaia-models/SKILL.md` lists the traps earlier runs hit.
- While recording, the student never loads: the proxy answers its calls with the teacher,
  and `record_queue.sh` aborts if any local model other than the teacher loads. A local
  teacher uses the GPU, so run that recording under `hold_lock.py` too. Handoff and
  stuck-state recording (below) load the student, so they always need the lock.

## Prerequisites

- A GAIA dev venv (`uv pip install -e ".[dev]"`) whose `python` and `gaia` are on PATH,
  or set `FT_PYTHON`.
- A built `gaiacpp` (on PATH, or `FT_GAIACPP`), and the `claude` CLI signed in (on PATH,
  or `FT_CLAUDE_EXE`). It drives and judges the eval scenarios.
- A private Lemonade Server you can reconfigure, at `FT_LEMONADE_URL`, whose directory
  (`FT_LEMOND_DIR`) holds `lemond.log` and `config/recipe_options.json`. Load the
  student in it once so `builtin.<student>` exists in `recipe_options.json`. Recording
  also needs the teacher reachable through it (e.g. a Fireworks gateway).
- For training: a RunPod account and API key in `RUNPOD_API_KEY`, `pip install runpod`
  in `FT_RUNPOD_PYTHON`, and an SSH key pair at `FT_SSH_KEY`
  (`ssh-keygen -t ed25519 -f ~/.ssh/runpod_gaia_ft -N ''`).
- For ai-pc-evals: a checkout of it with its own venv at `FT_APE_DIR`, plus anything its
  suites need on PATH.

## Steps

Run from the repo root. Every output lands under `FT_WORK`.

**1. Record.** One round across the default `train_*` categories, or name your own:

```bash
export FT_TEACHER=fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1017-flex
export FT_LEMOND_DIR=/path/to/lemonade
bash util/finetune/record/record_queue.sh 1
# -> $FT_WORK/traj/r1.calls.jsonl, r1.scorecards.txt (one scorecard dir per category)
```

**2. Convert.** Keep the calls from judge-passed turns. Then check every row renders the
same under the GGUF's own chat template. `check_template.py` exits 1 on any mismatch;
`ft_train_unsloth.py` makes the same check and refuses to train.

```bash
python util/finetune/record/traj_to_sft.py train.jsonl \
  --calls $FT_WORK/traj/r1.calls.jsonl \
  --scorecards $(sed 's#$#/scorecard.json#' $FT_WORK/traj/r1.scorecards.txt)
python util/finetune/record/screen_rows.py train.jsonl r1.jsonl r2.jsonl   # merge rounds, screen rows
python util/finetune/record/gguf_template.py /path/to/Qwen3.5-2B-Q4_K_M.gguf > template.jinja
python util/finetune/record/check_template.py template.jinja train.jsonl
```

`screen_rows.py` merges several rounds and drops duplicates, rows whose conversation holds
a shell command the harness refused for want of approval, final answers that claim a
check no tool call in that turn made, and replies whose tool calls all failed (a row that
recovers from a failure stays). It prints how many rows each rule dropped.

**Handoff recording.** Instead of the teacher answering everything, the untuned student
gives each turn's first k replies and the teacher takes over from where it left things.
k is picked per turn from `FT_HANDOFF`; 999 lets the student finish alone.

```bash
export FT_HANDOFF=1,2,4,7,999,999
python util/finetune/evaluate/hold_lock.py rec1 -- bash util/finetune/record/record_queue.sh 1
python util/finetune/record/traj_to_sft.py r1.jsonl --calls $FT_WORK/traj/r1.calls.jsonl \
  --scorecards $(sed 's#$#/scorecard.json#' $FT_WORK/traj/r1.scorecards.txt)
python util/finetune/record/screen_rows.py train.jsonl r1.jsonl
```

Then check the template and train as below. In a passed turn the teacher took over,
`traj_to_sft.py` keeps only the teacher's replies; a passed turn the student finished
alone is kept whole if it took at most `--max-self-steps` (10) replies.

On ai-pc-evals everyday (30 tasks, three runs each) the handoff-trained adapter averaged 9.7
passes against 10.3 for the untuned 2B: level, within run-to-run spread. The earlier
teacher-only adapter scored 4 of 30. So handoff recording avoids the harm teacher-only data
did, but has not yet produced a gain.

**Stuck-state recording.** Rows that show how to get out of a dead end. A driver (the
untuned student, or an adapter) runs a file task alone until it is stuck: gaiacpp's repeat
guard fired, or it gave `FT_STUCK` replies (`FT_STUCK_ON` also accepts `failed`, two
failed tool calls in a row). The teacher then takes over and keeps the run to the end.
`make_stuck_tasks.py` writes the tasks (pdf, xlsx, sweep, csv, docx, two), each with the
facts a right answer must state; task `csv-07` is the same whatever else you generate, so
give the held-out set its own index range.

```bash
python util/finetune/record/make_stuck_tasks.py tasks 20             # indexes 0-19
python util/finetune/record/make_stuck_tasks.py held 5 --first 20    # held out
python util/finetune/evaluate/hold_lock.py st1 -- \
  bash util/finetune/record/stuck_queue.sh s1 tasks base
python util/finetune/record/stuck_to_sft.py $FT_WORK/stuck/s1 tasks s1.jsonl
python util/finetune/record/screen_rows.py train.jsonl s1.jsonl
```

`stuck_to_sft.py` keeps only runs whose answer states every fact, and from them only the
teacher's replies (a run the student finished alone in at most `--max-self-steps`, 10,
replies is kept whole). It drops a whole run when the teacher needed more than 12 replies
(`--max-teacher-replies`): teachers loop too. `screen_rows.py` then drops rows whose own
tool calls all failed. Score the result on the held-out tasks with no teacher:

```bash
python util/finetune/evaluate/hold_lock.py st1t -- \
  bash util/finetune/evaluate/stuck_test.sh 1 held base $FT_WORK/ft/run1/ADAPTER.gguf
python util/finetune/evaluate/stuck_score.py held $FT_WORK/stuck/test1-base $FT_WORK/stuck/test1-run1
```

Both queues pass gaiacpp the prompt file as an absolute path: gaiacpp moves into the task's
folder before it reads it.

**3. Train.** One unattended run: create a pod, train, download the adapter, terminate.
Extra arguments go to `ft_train_unsloth.py` (`--epochs`, `--lr`, `--rank`, `--max-len`).

```bash
python util/finetune/train/runpod_ctl.py gpus        # prices; optional
bash util/finetune/train/pod_train.sh run1 train.jsonl --epochs 2
# -> $FT_WORK/ft/run1/*.gguf (the LoRA) and run.log
```

The base model is pinned in `run_pod.sh` and `ft_train_unsloth.py` (Qwen3.5-2B Q4_K_M,
a fixed Hugging Face revision and its SHA-256). Training another student means changing
both.

**4. Evaluate.** The base model and each adapter, in turn, on a fake 8 GB PC. Each run
gets a speed and memory probe on a recorded request, then GAIA's 30-scenario smoke tier
on gaiacpp. An adapter that fails to load (no `--lora` in the Lemonade log) aborts the
queue instead of scoring the base model under the adapter's name. `ape_queue.sh` checks
again after each run, because Lemonade restarts a crashed llama-server by itself.

```bash
export FT_PERF_CALLS=$FT_WORK/traj/r1.calls.jsonl
python util/finetune/evaluate/hold_lock.py q1 -- \
  bash util/finetune/evaluate/eval_queue.sh 1 base $FT_WORK/ft/run1/ADAPTER.gguf
# -> $FT_WORK/eval/q1/perf.jsonl, *.smoke.log; scorecards in $FT_WORK/eval/smoke/q1-*/

python util/finetune/evaluate/hold_lock.py ape1 -- \
  bash util/finetune/evaluate/ape_queue.sh 1 "SUITE_A SUITE_B" base $FT_WORK/ft/run1/ADAPTER.gguf
# -> $FT_WORK/ape/ape1-<name>/
```

`ADAPTER.gguf` is the file `pod_train.sh` downloaded; results are named after its
directory (`run1` above). The queues leave the LoRA off
when they finish. Run `evaluate/lora_toggle.py show|on|off` to inspect or set it by hand.

## Settings

All of them live in `env.sh`. Set any of them in the environment to override.

| Variable | Default | Used for |
|----------|---------|----------|
| `FT_WORK` | `~/.cache/gaia-finetune` | All outputs |
| `FT_PYTHON` | `python` on PATH | GAIA venv python; its directory is put on PATH |
| `FT_GAIA_CHECKOUT` | this repo | Checkout the evals run from and GAIA is imported from |
| `FT_LEMONADE_URL` | `http://127.0.0.1:13305` | The real Lemonade |
| `FT_LEMOND_DIR` | **required** (record, evaluate) | Holds `lemond.log` and `config/recipe_options.json` |
| `FT_STUDENT` | `Qwen3.5-2B-GGUF` | Model being tuned |
| `FT_TEACHER` | **required** (record) | Lemonade model id that answers for the student |
| `FT_TEACHER_URL` | unset | Another Lemonade's `/api/v1` that serves the teacher, when `FT_LEMONADE_URL` doesn't |
| `FT_TEACHER_KEY` | unset | That Lemonade's API key; required with `FT_TEACHER_URL`, never written to disk |
| `FT_HANDOFF` | unset | Handoff recording: comma list of k, e.g. `1,2,4,7,999,999` |
| `FT_STUCK` | `25` | Stuck-state recording: replies the driver gives before the teacher takes over |
| `FT_STUCK_ON` | `guard,cap` | What counts as stuck: any of `guard`, `failed`, `cap` |
| `FT_STUCK_MINUTES` | `15` | Time limit per stuck-state run |
| `FT_CTX` | `65536` | Context window the student loads with |
| `FT_GAIACPP` | `gaiacpp` on PATH | Harness binary for record and evaluate |
| `FT_CLAUDE_EXE` | `claude` on PATH | Eval driver and judge |
| `FT_RECORD_PORT` | `13397` | `record_proxy.py` listen port |
| `FT_FAKE_PC_PORT` | `13398` | `fake_pc_proxy.py` listen port |
| `FT_RECORD_UI_PORT` / `FT_EVAL_UI_PORT` | `4212` / `4211` | Eval backend port while recording / evaluating |
| `FT_FAKE_RAM_GB` / `FT_FAKE_CARVE_OUT_GB` | `8` / `2` | The fake PC's RAM and iGPU carve-out |
| `FT_HIDE_MODEL` | `Gemma-4-E4B-it-GGUF` | Model the fake PC reports as not downloaded |
| `FT_MIN_FREE_GB` | `8` | Recording pauses below this much free RAM |
| `FT_PERF_CALLS` | **required** (eval_queue) | A recorded calls file for the speed probe |
| `FT_APE_DIR` | **required** (ai-pc-evals) | ai-pc-evals checkout |
| `FT_APE_PYTHON` | `$FT_APE_DIR/venv` python | ai-pc-evals' venv python |
| `FT_APE_EXTRA` | unset | Extra `run_eval.py` arguments, e.g. `--no-grade` while the judge's login is down |
| `FT_RUNPOD_PYTHON` | `$FT_PYTHON` | Python with the `runpod` package |
| `FT_SSH_KEY` | `~/.ssh/runpod_gaia_ft` | Private key for the pod; `.pub` is sent to RunPod |
| `RUNPOD_API_KEY` | **required** (train) | RunPod API key; never printed |

A required variable that is unset stops the script with an error naming it.
