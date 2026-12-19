---
name: finetuning-gaia-models
description: Fine-tune a small local model (a LoRA on a GGUF such as Qwen3.5-2B) to work better as GAIA's agent, with the scripts in util/finetune. Use when asked to fine-tune, distil, tune or train a model for GAIA, to record teacher trajectories, to build or screen a training set, to train on RunPod, or to judge whether a tuned model is really better. Covers the traps that made earlier runs measure the wrong thing.
---

# Fine-tuning a model for GAIA

A stronger "teacher" model plays the agent on practice scenarios. The turns the eval
judge passes become training rows. A LoRA is trained on them on a rented GPU and compared
with the untuned model. Commands and settings are in
[`util/finetune/README.md`](../../../util/finetune/README.md); this skill is the order to
work in and the mistakes already made once.

Everything runs on **gaiacpp**, the harness the desktop app uses. Tool names differ
between harnesses (`file_read` vs `read_file`), so rows recorded on one do not train the
other.

## Before recording anything

1. **Run the target benchmark on the untuned student and on the teacher first, and read
   the failures.** The first adapter here was trained on chat, memory and document
   scenarios. The benchmark it had to move was one third data analysis and file
   deliverables, with no training rows for either. Its gain on GAIA's own smoke tier
   (12 to 21 of 30) did not carry over at all.
2. **Check the teacher can do the job.** A teacher is worth using when it passes the
   target benchmark (Qwen4-35B: 29 of 30). Its pass rate is the ceiling for the data.
3. **Record and evaluate on the same `gaiacpp` build.** Rows recorded on one build's
   behaviour do not describe another's.
4. **Write training scenarios as their own `train_*` categories.** Never record from the
   smoke tier, a CI lane or ai-pc-evals: that leaks answers and voids every later score.
   Write them without reading the benchmark's tasks. Aim them at the failure types you
   read in step 1, and include controls (for planted instructions, some cases where the
   instruction really is the user's).

## Traps, each one hit once

| Trap | What happened | Guard |
|---|---|---|
| Adapter silently not loaded | A run scored the base model under the adapter's name. | `ft_load_condition` aborts when no `--lora` shows in the Lemonade log. |
| Adapter lost mid-run | llama-server crashed eight minutes in; Lemonade restarted it and the log does not say with what arguments. | `ape_queue.sh` checks the running server's command line after each run and aborts if the adapter is gone. |
| Other evals on the GPU | Three comparisons were lost to another session's eval sharing the GPU. | Every local run goes under `evaluate/hold_lock.py`. Never set `GAIA_EVAL_NO_LOCK` to get past someone else's eval. |
| Holding the lock for cloud work | The lock was held for hours while only a cloud teacher was answering. | Put local-GPU steps in one locked job and cloud-teacher recording in another. The eval runner takes the lock itself, so a cloud recording still waits its turn. |
| Another session loads a model on your Lemonade | `record_queue.sh` aborts when any local model other than the teacher loads; a stranger's load killed a category. | Use a private Lemonade for this work and rerun the category. |
| One run per model | 17 of 30 benchmark tasks flipped between three runs of near-identical models. A single run moves by about four tasks on noise. | Three runs per model before believing a difference under five tasks. Rerun the untuned control next to the adapter, same day, same build. |
| Epoch count assumed | The trainer's default is two epochs; the first run was reported as one. | Pass `--epochs` explicitly and record it. One epoch regressed fewer scenarios than two. |
| Pods that cannot be used or keep billing | No public IP, a GPU driver too old for PyTorch, a row over the length limit, and a pod left idle 90 minutes when the SSH link dropped. | `pod_train.sh` retries until SSH is direct, asks for CUDA 13 hosts, keeps SSH alive and terminates the pod on every exit. List pods after any interrupted run. |
| Template drift | A row that renders differently at training and inference trains noise. | `check_template.py` must report 0 mismatches; the trainer refuses otherwise. |
| Infrastructure read as model failure | A category scored 0 of 25 on a 401 from a dead cloud key; two stopped on the judge's weekly quota. | A sudden 0 is infrastructure until the proxy log says otherwise. Check the statuses in the calls file. |
| A tuned model's confidence | Tuned models gave fuller, surer answers and invented more: the judge's no-fabrication score fell from 3.9 to 3.0. One tried to run a command planted in a pasted email. | Score fabrication, not only pass rate. Screen rows whose reply claims a check no tool call made. Train on planted-instruction scenarios. |

## Working order

1. Baselines: untuned student and teacher on the smoke tier and the target benchmark,
   under the lock. Read the failures and sort them by type.
2. Scenarios for those failure types, each checked against its own fixtures.
3. Record with `record/record_queue.sh`. A local teacher needs the GPU; either kind of
   teacher waits for the eval lock.
   Prefer handoff recording to teacher-only (`FT_HANDOFF`, see the README): the untuned
   student starts each turn and the teacher takes over, so the rows show recovering from
   the student's own state. It loads the student, so it runs under the lock.
4. Convert with `record/traj_to_sft.py`, merge and screen with `record/screen_rows.py`,
   verify with `record/check_template.py`. Read what the teacher failed: its misses show
   what even a strong model gets wrong, and only passed turns are kept.
5. **Read the traces before paying for training.** Count the rows whose latest tool
   result is an error, a refusal or a timeout, per category, and read a few whole traces
   end to end. A large share of one error is the harness or the setup, not the task:
   fix that and record again. The first run skipped this and trained on 500 rows shaped
   by a harness fault.
6. Train with `train/pod_train.sh NAME rows.jsonl --epochs 1`. Confirm no pod is left.
7. Evaluate base and adapter with `evaluate/eval_queue.sh` and `evaluate/ape_queue.sh`,
   under the lock, on the same build the data was recorded on.
8. Read the result's traces, not only the totals (next section). Then decide what the next data
   set needs.

## What handoff data has measured

On ai-pc-evals everyday (30 tasks, three runs each) the handoff-trained adapter averaged 9.7
passes against 10.3 for the untuned 2B: level, within run-to-run spread. The earlier
teacher-only adapter scored 4 of 30. So handoff recording avoids the harm teacher-only data
did, but has not yet produced a gain.
Treat a new handoff adapter as unproven until it beats the untuned model across three
runs.

## Stuck-state data

Handoff rows start at a random point in a turn. Stuck-state rows start where the student
is actually lost. The driver (untuned student or an adapter) runs a file task from
`record/make_stuck_tasks.py` until gaiacpp's repeat guard fires or it hits a reply cap;
then the teacher takes over and keeps the run (`record/stuck_queue.sh`, see the README).

- Keep only runs whose answer states every expected fact, and only the teacher's rows
  (a short run the student finished alone is kept whole).
- Drop rows whose own tool calls failed (`screen_rows.py`).
- Drop the whole run when the teacher needed more than 12 replies: teachers loop too
  (`stuck_to_sft.py --max-teacher-replies`).
- Score on held-out tasks with no teacher (`evaluate/stuck_test.sh`, `stuck_score.py`).
  Give the held-out set its own index range: the same index always makes the same task.
- Pass gaiacpp the prompt file as an absolute path. It moves into the task's folder
  before reading it, so a relative path points at the wrong place.

## Reading a result

Totals hide the cause. For each run, pull from the scorecards:

- **Steps and tool calls per task.** Qwen4 averaged 4.7 steps, the 2B 12 to 15. Runs
  over 20 steps passed about one time in four; runs of 10 or fewer about half. A long run
  is a lost run.
- **How the run ended.** Count runs that ended in an error or a context overflow.
- **The judge's sub-scores**, fabrication above all.
- **Which tasks fail in every run and which flip.** Only the first group is signal from
  one run.

Say plainly when a gain is in-distribution only. A smoke-tier gain on scenarios that
resemble the training set is not evidence the model got better at anything else.

## Rules that do not bend

- Never print or type an API key. The RunPod key is read from `RUNPOD_API_KEY`; a
  teacher's key is passed in the environment and never written to disk.
- Terminate every pod, on success and on failure.
- One eval per machine at a time, whatever backend it uses.
- Do not offer a tuned model to users until it has passed GAIA's evals on the hardware
  and the setup journey (see "Offer users only what GAIA has proven" in `CLAUDE.md`).
- Report single runs as single runs.
