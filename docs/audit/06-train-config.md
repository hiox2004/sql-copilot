# 06 - Training config audit (arm A1, Qwen3-4B, QLoRA)

Read-only audit, 2026-11-11. No code changed. Scope: `training/qlora_colab.py`, `training/sweep.yaml`,
`training/masking.py`, `training/storage.py`, entries 022, 025, 026, 027.

Tags: **MEASURED** (a run or a file count we did), **READ FROM CODE** (line read, not run),
**COMPUTED** (arithmetic on measured or code numbers), **NOT VERIFIED** (needs a run or a library check).

## 0. Facts checked before the rest

- **val.jsonl is already template-disjoint from train.** MEASURED on `data/training/arms/A1/`: 571 train
  templates, 71 val templates, overlap 0; SQL overlap train vs val.jsonl 0 / 357 rows. The brief's
  "val shares templates with train" is true only for **val_paraphrase.jsonl**: 36 of its 36 templates and
  75 of 75 rows have their SQL in train. So the current val loss (0.0049) is already a template-held-out
  number. It is low because token loss measures format, not whether the SQL is right.
- **Step time.** MEASURED (entry 025): 20 smoke steps in 15 m 17 s, including 2 evals and 2 checkpoint
  publishes, so at most about 46 s per optimizer step. COMPUTED: 384 steps x 40 to 46 s = 4.3 to 4.9 h per
  full run, plus eval time (NOT VERIFIED on full data; smoke rows are the first 50 rows, not a random draw).
  Entry 026 confirms a multi-hour run resumed from checkpoint-300.
- **Eval cadence.** READ FROM CODE: `eval_strategy="epoch"` (qlora_colab.py:238), `eval_steps=None`
  (:239). So the run has 2 val evals (MEASURED in 026: epoch 1 0.0097, epoch 2 0.0049). The val loss was
  still falling at the end, so it gives no sign of overfitting.
- **Retention.** READ FROM CODE: `publish(..., keep=2)` (qlora_colab.py:275). In `storage.py:226`,
  `keep > 0` gates deletion, so **keep=0 keeps everything**. No storage.py change is needed to keep all.

## 1. Settings that raise overfitting risk

| # | Where (file:line) | Current | Recommended | Why |
|---|---|---|---|---|
| a | sweep.yaml:13, qlora_colab.py:215 | `lora_dropout: 0.05` | **0.1** | More regularisation on 3066 rows (READ FROM CODE; effect NOT VERIFIED). |
| b | sweep.yaml:18, qlora_colab.py:234 | `weight_decay: 0.0` | **0.01** | No decay now. Small effect on LoRA expected (NOT VERIFIED). |
| c | qlora_colab.py:56 (env LR), sweep.yaml:45 | `LR 2e-4` | **1e-4** first, then 5e-5 | Highest-leverage knob. Smaller updates keep the base model's SQL habits. |
| d | qlora_colab.py:57, sweep.yaml:46 | `R 16`, grid includes **64** | Keep 16; **drop 64 from the grid** | Capacity is what memorises templates. |
| e | qlora_colab.py:58, sweep.yaml:47 | `EPOCHS 2` | Keep 2, but read epoch 1 (step 192) from a per-25-step checkpoint | Gives the epoch axis without a second run. Not the same as a 1-epoch run (LR schedule differs). |
| f | qlora_colab.py:238-239 | epoch eval only, 2 points | `eval_strategy="steps"`, `eval_steps=25` (non-smoke) | 2 points cannot show the curve or support early stopping. |
| g | qlora_colab.py:63 | `SAVE_EVERY 50` | **25** (same as eval) | Selection needs checkpoints at the eval steps. Cost: section 2b. |
| h | qlora_colab.py:284-287 | best adapter by `eval_val_loss` only | select on held-out metric (section 2c) | Token loss does not measure SQL correctness. |
| i | qlora_colab.py:246 | seed 42, one run | Second seed on the best config (sweep R4) | Variance is unknown, so one run cannot separate noise from effect. |
| j | qlora_colab.py:233 | `warmup_steps=S["warmup_ratio"]` (0.03) | Check in the Colab install | The comment says transformers 5.x treats a float < 1 as a ratio. NOT VERIFIED here (transformers is not in `.venv`). If it is read as 0 steps, warmup is missing. |
| k | (absent) | no NEFTune | optional `neftune_noise_alpha=5` after :246 | Regulariser; NOT VERIFIED on transformers 5.x. Not in the first sweep. |

Data side, not config (READ FROM 027): A1 has 3066 rows but only 1599 distinct SQL, so the same SQL is
seen several times. This is a larger overfitting source than any setting above.

masking.py: no overfitting setting. Loss covers only the answer plus `<|im_end|>` (READ FROM CODE).

## 2. Code changes needed

### 2a. Keep ALL checkpoints
- qlora_colab.py:275: `keep=2` -> `keep=0`. No other code change (storage.py:226 already handles 0).
- Drive cost, COMPUTED: LoRA params for Qwen3-4B r=16 on all 7 modules = about **33.0 M** (from the
  recalled architecture: 36 layers, hidden 2560, intermediate 9728, 32 q / 8 kv heads x 128; NOT VERIFIED
  against config.json). A checkpoint has fp32 weights (132 MB) plus two Adam states (264 MB), so
  **about 0.4 GB per checkpoint**.
  - Save every 50: 7 checkpoints, about **2.8 GB** per run, plus best_adapter (about 0.13 GB).
  - Save every 25: 15 checkpoints, about **6 GB** per run.
  - Four sweep runs at every-25 would need about 24 GB. Google Drive free is 15 GB shared, so this does not fit.
- Cheaper history: keep adapter-only copies (about 0.13 GB) for every checkpoint and the full
  optimizer state only for the newest. This needs a `copy_checkpoint` ignore pattern for `optimizer.pt`
  in storage.py. It breaks exact resume from older steps, so use it only for history.

### 2b. Held-out selection set
- Build: `training/data_gen/build_dataset.py` (around :361-441) must write a third file with a different
  template salt, holding out templates from both train and val.jsonl. Dev golden items must stay out
  (`split_of`, difflib > 0.9).
- Bundle: `scripts/make_colab_bundle.py:31-35` lists the files. Add `val_heldout.jsonl`.
  `scripts/audit/leak_audit.py:33,269` should also check it.
- Load: qlora_colab.py:136-147 (new `held_rows` / `held_ds` with the same `encode_all`); add it to
  `eval_sets` at :306 as `"val_heldout"`. Trainer then logs `eval_val_heldout_loss` (same naming
  path as `eval_val_paraphrase_loss`, which is MEASURED in 025).
- Selection: in `DurableCheckpoints.on_evaluate` (:278-302) use `m.get("eval_val_heldout_loss")`
  instead of `eval_val_loss`. Keep val.jsonl logged for the curve.
- Note: val.jsonl is already template-disjoint, so val_heldout must differ from it in some way (a different
  template family or a join-heavy slice), or it adds nothing. Decide this before building it.

### 2c. Early stopping
- Do not use HF `EarlyStoppingCallback`. It needs `load_best_model_at_end=True`, which conflicts with the
  mid-epoch saves (:243 comment), and its patience counter does not survive a Colab resume.
- Instead, in `DurableCheckpoints`, keep a `bad_evals` counter. Store it in `best.json` next to the best
  loss (:296-300). Stop with `control.should_training_stop = True` after N evals (suggest N = 4, i.e.
  100 steps) with no gain.

### 2d. lora_dropout, weight_decay, NEFTune
- Dropout and weight decay are already read from `sweep.yaml` (:215, :234). Only the values change.
- NEFTune: one line in `TrainingArguments` (after :246). Add it only after the first sweep.
- All three must go into the run identity (section 3).

## 3. Resume risks per change (READ FROM CODE)

1. **RUN_ID composition (qlora_colab.py:59).** It is `ARM_model_lr_r_e[_smoke]` only. Dropout, weight
   decay, the eval set and NEFTune are missing. `fetch_newest` (:319) finds the newest checkpoint under
   the RUN_ID-keyed roots (:92-96), so a changed config under the same RUN_ID silently resumes the old
   checkpoints. **Risk: high.** Fix: append a short hash of the full config dict and write `config.json`
   into RUN_DIR. Keep the legacy name for the A1 run, because entry 022 step 6 uses it for the merge.
2. **best.json is keyed to no metric (:265-270, :296-300).** After switching to the held-out metric, a
   resumed run would compare the held-out loss against the old val loss (about 0.005). The best adapter
   would then never update, or update wrongly. **Risk: high.** Fix: store `metric` in best.json and
   ignore the file on a mismatch.
3. **Silent scratch restart (storage.py:255-265, :91-92).** `fetch_newest` returns None on any error, and
   the trainer then starts from step 0. `copy_checkpoint` returns early if the target is already complete.
   So a scratch run under the same RUN_ID keeps the OLD `checkpoint-50` on Drive and never replaces it.
   **Risk: medium, existing bug.** Fix: fail loudly when the RUN_DIR already has checkpoints but
   `fetch_newest` returns None.
4. **Early-stop counter (section 2c).** Lost on resume unless stored in best.json. **Risk: medium.**
5. **Keep-all retention.** No resume risk on its own. It does raise the cost of a Drive copy failing
   silently (storage.py:214-231 never raises). **Risk: low.**
6. **Changing EPOCHS or steps under one RUN_ID.** The cosine schedule is fixed by the total steps, so
   the schedule jumps on resume. EPOCHS is already in RUN_ID, so this is safe as long as nothing else
   changes.

## 4. Sweep proposal (at most 4 runs, free T4)

Cost per run, COMPUTED: about 4.5 to 5 h of T4 time, plus about 15 evals. Each dev check also needs a
merge (about 11 min, entry 025) and GGUF/quant (about 5 min) before the dev run. Four runs are about
20 h of T4 across several sessions. Colab quota is NOT VERIFIED.

Order by information value. Every run uses `eval_steps = save_steps = 25`, keep-all (or adapter-only
history), the held-out selector, dropout 0.1, weight decay 0.01, and a new config-hashed RUN_ID.

1. **R1: A1, LR 1e-4, 2 epochs, seed 42.** Answers: does a lower LR keep the base SQL habits? Gives the
   checkpoint axis (steps 25 to 375) for free. Pick the step on held-out loss, then run dev on 2 to 3
   candidates.
2. **R2: A1, LR 5e-5, 2 epochs.** Brackets R1. Shows whether the trend is monotone or whether the
   minimum is near 1e-4. Skip if R1 already beats the base.
3. **R3: the best of R1/R2 on a different data arm (A2, or the join-heavy arm), after checking its join
   share against 027.** Answers whether data or config is the bigger lever. Run only if R1/R2 leave
   a gap to the base.
4. **R4: seed 1 of the best config.** Measures run-to-run noise. Without it, a difference of 2 to 4
   points on dev n=136 cannot be attributed to a setting.

## 5. Not verified

- All COMPUTED Drive sizes (architecture recalled, not read from config.json).
- Effects of dropout, weight decay and NEFTune on this task.
- transformers 5.x handling of `warmup_steps` as a float.
- Colab free session limits and quota.
- Step time on full-length rows (smoke was 50 rows).
