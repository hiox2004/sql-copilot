> Full runbook with preconditions, arms, decision rules and failure fixes: [docs/results/022-finetune-runbook.md](../docs/results/022-finetune-runbook.md). Status of every piece: `docs/results/020-prefinetune-status.md`.

# QLoRA fine-tune on Colab / Kaggle

**Status: UNTESTED on GPU (all of training/).** Nothing here has run on Colab or Kaggle yet. The first run will need fixes; record each one in `docs/results/`.

Goal: fine-tune `Qwen/Qwen3-4B-Instruct-2507` (primary) and `Qwen/Qwen2.5-Coder-1.5B-Instruct` (fallback) on one arm's data, export a Q8_0 and a Q4_K_M GGUF, and score the served GGUF with the frozen eval.

## Steps

1. **Build the data on the PC** (repo root, DB up). The pipeline and its order are in `docs/setup.md`, "Training data pipeline". Arms are written to `data/training/arms/<ARM>/` (`A1`, `A2`, `A3`; `A4` is blocked, see the runbook).
2. **Check the arm**: its `manifest.json` lists the row counts and hashes; `python -m training.data_gen.audit` must exit 0.
3. **Bundle one arm**: `python scripts/make_colab_bundle.py --arm A1` writes `dist/colab_bundle_A1.zip` and a `.sha256` file. It holds that arm's `train`, `val`, `val_paraphrase`, `train_25`, `train_50` and `manifest.json`.
4. **Upload the zip to Drive** and unzip it. The notebook does not read the repo's gitignored `data/training`, so set `DATA_DIR` to the unzipped folder.
5. **Open Colab** (T4 GPU) and paste `training/qlora_colab.py` cell by cell (`# %%` marks the cells). Set `REPO_URL` (placeholder in the file), `MODEL`, `ARM`, `DATA_DIR`. Optional: `HF_TOKEN` and `HF_REPO` for a private HF checkpoint copy (never printed).
6. **Smoke run first**: `SMOKE=1`. Pass means no OOM at 4096 tokens, the mask check prints the trained text ending in the end-of-turn marker, and the loss goes down. Record the peak GPU memory.
7. **Full run**: `SMOKE=0`, one grid point (`LR` 2e-4, `R` 16, `EPOCHS` 2). The run ID starts with the arm name, e.g. `A1_qwen3-4b_lr0.0002_r16_e2`. Resume is automatic: re-run the training cell after a disconnect.
8. **Export**: the notebook's last cells merge the best adapter (chosen by `eval_val_loss` only) and print the llama.cpp commands for Q8_0 and Q4_K_M (converter pinned to tag b12175, the same engine the laptop serves).
9. **Download** the GGUFs and the best adapter from Drive. Put the GGUFs under `models/<name>/` (gitignored). Do not commit them.
10. **Evaluate** with the matrix, one server at a time: `MODEL=models/<name>/<file>.gguf bash scripts/start_llama.sh`, then the command the notebook prints: `python scripts/run_model_matrix.py --model LABEL=PATH --only LABEL`. Compare only against the baselines in entry 023 on identical code hashes (`--strict` refuses otherwise).
11. **Test split once**, for the chosen model only, at the end (`--include-test`).

## Where to run

- **Colab (T4, 16 GB)**: primary for the 4B. Free sessions disconnect. Drive backend (`ckpts/`) and optional HF repo.
- **Kaggle (GPU)**: when Colab quota is gone. Output in `/kaggle/working/ckpts`; durable only within the session unless downloaded.
- **Local 4 GB GPU**: smoke test of the 1.5B only.

## Checkpoints and resume (`training/storage.py`)

- A checkpoint is written locally every `SAVE_EVERY` steps (default 50), then copied to each backend via a temp name, checked, given a `COMPLETE` manifest last, and renamed.
- Only `COMPLETE` checkpoints are resumed; the newest one wins across backends. Retention: the last two per backend.
- A failing backend is printed and skipped. Tokens are read from the environment and never printed.
- Maximum loss on disconnect: `SAVE_EVERY` optimizer steps.

## Phrasing-memorisation check

Each eval logs `eval_val_loss` (on `val.jsonl`, the only number that picks the best adapter) and `eval_val_paraphrase_loss` (on `val_paraphrase.jsonl`, same answers, reworded questions). The notebook prints the gap (paraphrase minus val). A large positive gap means the model memorised wording. Read it with the dev score: a small gap with a low dev score means underfitting.

## Files

- `training/sweep.yaml`: model keys, shared hyperparameters (4-bit NF4, double quant, fp16 compute, 4096 tokens, cosine schedule), and the grid (lr 1e-4/2e-4, r 16/64, epochs 2/3). Only one point is run first.
- `training/qlora_colab.py`: the notebook as a `# %%` script. Environment settings: `MODEL`, `ARM`, `DATA_DIR`, `SMOKE`, `LR`, `R`, `EPOCHS`, `SAVE_EVERY`, `HF_TOKEN`, `HF_REPO`. `RUN_ID` is computed, not an env var.
- `training/masking.py`: loss only on the final assistant answer and its end marker. Over-long rows are dropped and counted, never truncated.
- `training/storage.py`: checkpoint backends (local, Drive, Kaggle, optional HF).
- `scripts/make_colab_bundle.py`: default bundle (`dist/colab_bundle.zip`) or per-arm (`--arm A1`), with `--strict`.

## Known risks (UNTESTED)

- **Library pins** are a best guess (PEFT 0.19.1 and Transformers 5.x checked by web search; bitsandbytes NOT verified). Check the installed versions before trusting a run.
- **T4 has no bfloat16**: fp16 is used. On A100 or L4, switch to bf16.
- **Colab disk**: the merged fp16 model is about 8 GB.
- **Memorisation**: train and eval share one schema. Read the paraphrase gap and the test split, not dev alone.
