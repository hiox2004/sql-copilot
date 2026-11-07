> Full end-to-end steps, decision rules and known gaps: [docs/results/022-finetune-runbook.md](../docs/results/022-finetune-runbook.md) (UNTESTED).

# QLoRA fine-tune on Colab / Kaggle

**Status: UNTESTED on GPU (all of training/).** Written on a machine with no GPU; nothing here has been run on Colab or Kaggle. Expect at least one fix (library versions, GPU dtype, Colab paths). Record what you
changed in `docs/results/` so the next run starts from the fixed version.

Goal: fine-tune `Qwen/Qwen3-4B-Instruct-2507` (the primary model, see the bake-off entry) on
`data/training/train.jsonl`, then serve the quantised GGUF locally and score it on the dev split.

## Why the heavy deps stay out of pyproject.toml

torch, transformers, trl, peft and bitsandbytes need a CUDA GPU and are about 3 GB. The laptop
only serves the model (llama.cpp) and runs the eval. Keeping them out of `pyproject.toml` keeps
`pip install -e .` light and the local venv free of CUDA wheels.

## Input data

`data/training/train.jsonl`, one JSON object per line, already in chat form:

```json
{"messages": [
  {"role": "system", "content": "..."},
  {"role": "user", "content": "..."},
  {"role": "assistant", "content": "{\"sql\": \"SELECT ...\", \"assumptions\": [\"...\"]}"}
]}
```

- The system and user messages come from `t2sql.generation.prompt.build_messages`, the same builder
  production and eval use, so training and serving match. The script does not rebuild prompts.
- The last message (assistant) is the target. Loss is computed on it only (completion-only loss).
- Generate the file from the repo root: `python -m training.data_gen.build_dataset`.
  (Check that this module exists in `training/data_gen/` before running. At the time of writing that
  folder was empty, so the command is the intended entry point, not a verified one.)
- Split train/test by query template, not by row. The test templates must not appear in train.

## Steps

1. **Generate data** (on your PC, repo root): `python -m training.data_gen.build_dataset`, which
   writes `data/training/train.jsonl`. Exclude any item whose template is in the dev or test split
   (`t2sql.validation.splits.split_of`).
2. **Push the repo** to a Git host the Colab runtime can clone (public, or use a token). Or upload
   `data/training/train.jsonl` and `src/` to `/content/SQL_generator/`.
3. **Open a Colab notebook** (or Kaggle), set Runtime to GPU (T4 is enough for 4B in 4-bit).
   Paste `training/qlora_colab.py` cell by cell, using `# %%` as cell separators. Or upload it and run
   `%run`.
4. **Edit the settings cell**: `REPO_URL`, and the paths if you are on Kaggle.
5. **Run cells top to bottom.** Cell 1 installs the pinned libraries. Expect this to take 5 to 10
   minutes on a T4. Training on about 1k to 2k rows for 2 epochs should take under an hour.
6. **Download** the adapter folder (`/content/qwen3-4b-sql-lora/adapter`) to your PC, so you can
   re-merge later if needed.
7. **Export GGUF** with the shell commands at the bottom of the script: `convert_hf_to_gguf.py` to
   f16, then `llama-quantize` to Q4_K_M. Download `qwen3-4b-sql-Q4_K_M.gguf`.
8. **Place the GGUF** in `models/<your-finetune>/` on your PC. `models/` is gitignored.
9. **Serve it** (the same llama.cpp setup as the baseline, base URL from config, OpenAI-compatible):
   `MODEL=models/<your-finetune>/qwen3-4b-sql-Q4_K_M.gguf bash scripts/start_llama.sh`
10. **Evaluate on dev:** `python scripts/run_baseline.py --split dev`. Compare with the Qwen3-4B base
    number in `docs/results/` (dev n=96, 63.5% without repair). Write a new results entry; never edit
    old ones.
11. **Test split:** spend it rarely, only once a dev result is worth reporting.

## Known risks

- **Memorisation:** the training and eval share one schema. High dev scores can come from memorised
  schema facts, not SQL skill. Read the test split numbers, not dev, before claiming progress.
- **Quantisation drift:** score the Q4_K_M GGUF that is served, not the 16-bit merged model.
- **Library versions:** trl's SFT API changes often. The pins in cell 1 are a guess; if
  `SFTConfig` or `SFTTrainer` arguments fail, check the installed trl version's docs first.
- **T4 has no bfloat16:** the script uses fp16. On A100/L4, switch to bf16.
- **Colab disk:** the merged 16-bit model is about 8 GB. Make sure the runtime has room, or skip
  the merge and convert the adapter-merged model directly on Kaggle.

## Where to run (UNTESTED on real Colab/Kaggle)

- **Colab (T4, 16 GB):** free sessions disconnect. Needs Google Drive mounted (`ckpts/` folder) or a
  private HF repo (`HF_TOKEN` + `HF_REPO`). Checkpoints are published to every backend; resume is
  automatic when you re-run the training cell.
- **Kaggle (T4/P100, 12 h sessions):** weekly GPU quota applies. Check the current number on
  Kaggle yourself, it changes. Output goes to `/kaggle/working/ckpts` (durable within the session
  only; download it or push to HF before the session ends).
- **Local 4 GB GPU:** backup only. The 1.5B model at most, with short sequences. Not for the 4B.
- **Which to choose:** Colab with Drive for the 4B (the primary model). Kaggle when Colab quota is
  gone. Local only for a smoke test of the 1.5B.

## Checkpoints and resume (training/storage.py)

- Every `SAVE_EVERY` steps (default 50) the trainer writes a checkpoint to local disk, then the
  checkpoint is copied to each backend. The copy goes to a temp name, is checked by size (and
  SHA-256 for files up to 64 MB), gets a `COMPLETE` manifest written last, then is renamed.
- A checkpoint without `COMPLETE` is never resumed. The newest complete one wins, across backends.
- Retention: the last 2 complete checkpoints per backend.
- A failing backend (Drive I/O error, HF down) is printed and skipped; training continues.
- Tokens are read from the environment only and never printed (error text is scrubbed).
- Val loss is computed once per epoch; the best adapter (lowest val loss) is saved to Drive by
  a callback. `load_best_model_at_end` is off because it is incompatible with mid-epoch saves.
- Max loss on disconnect: up to `SAVE_EVERY` optimizer steps.

## Files

- `training/sweep.yaml`: model keys (`qwen3-4b`, `qwen2.5-coder-1.5b`), shared hyperparameters
  (4-bit NF4 with double quant, fp16 compute, 4096 tokens, r/alpha/dropout, cosine, 3% warmup),
  and the sweep grid (lr 1e-4/2e-4, r 16/64, epochs 2/3).
- `training/masking.py`: loss only on the final assistant answer plus the end-of-turn marker.
  Over-long rows are DROPPED (count and first 3 offenders printed), never truncated.
  Qwen3 adds a reasoning wrapper to full renders, so the target is never taken from a full render.
- `training/storage.py`: checkpoint backends (local, Drive, Kaggle, optional HF).
- `scripts/make_colab_bundle.py`: builds `dist/colab_bundle.zip` and a `.sha256` file from
  `data/training/{train,val,train_25,train_50}.jsonl` plus the prompt builder source and pins.
  Use `--strict` to fail on any missing file.

## Pins

Checked by web search on 2026-11-07: PEFT 0.19.1 (April 2026 release listing), Transformers 5.x
(PEFT guide), TRL 1.0+ (not used; the loop is a plain Trainer), Accelerate 1.4+ (minimum from TRL
metadata). bitsandbytes: NOT verified, check PyPI before use. Every pin is marked "verify" in the
notebook cell and in `scripts/make_colab_bundle.py`.

## Running the GGUF export and evaluation

The notebook prints the exact export commands (convert_hf_to_gguf.py, llama-quantize Q8_0 and
Q4_K_M, optional imatrix) and the local eval command (`--model LABEL=PATH --only LABEL`).
The llama.cpp clone uses tag b12175, the same engine the laptop serves (`scripts/setup_llama.sh`).
UNTESTED on GPU.

## Smoke test first

Run with `SMOKE=1`: 50 rows, 20 steps, prints peak GPU memory. Pass criteria: no OOM at
`max_seq_len` 4096 and loss decreases. Only then run the full grid point.

## Arms and the phrasing-memorisation check (UNTESTED on GPU)

Each experiment arm (A1..A4) lives in `data/training/arms/<ARM>/` (made by the data worker):
`train.jsonl`, `val.jsonl`, `val_paraphrase.jsonl`, `train_25.jsonl`, `train_50.jsonl` and
`manifest.json`. Bundle one arm with `python scripts/make_colab_bundle.py --arm A1`, which writes
`dist/colab_bundle_A1.zip` and a SHA-256 file. Upload the zip to Drive, unzip it, and set `DATA_DIR`
(the notebook does not read the repo's gitignored `data/training`) and `ARM`. The run ID includes
the arm name.

Phrasing-memorisation check: every eval logs two losses. `eval_val_loss` (on `val.jsonl`) picks
the best adapter and is the only number that does. `eval_val_paraphrase_loss` (on
`val_paraphrase.jsonl`, same answers with reworded questions) is logged separately, and the
notebook prints the gap (paraphrase minus val). A large positive gap means the model learned the
exact wording of training questions rather than the SQL. A gap near zero is the goal. Read the gap
together with the dev score, not alone: a small gap with a low dev score means underfitting, not
generalisation. `SMOKE=1` requires the paraphrase file so this path is exercised.
