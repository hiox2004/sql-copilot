# QLoRA fine-tune on Colab / Kaggle

**Status: UNTESTED.** `training/qlora_colab.py` was written on a machine with no GPU. Nothing in it has
been run. Expect at least one fix (library versions, GPU dtype, Colab paths). Record what you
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
