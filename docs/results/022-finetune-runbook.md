# 022 - Fine-tune runbook (end to end)

Status: **UNTESTED end to end.** Every step that touches a GPU, Colab, Kaggle, the GGUF converter or the
bundle is marked UNTESTED. Nothing here has been run as one sequence. Flags are copied from the files
named in each step; anything not in those files is called out as NOT IMPLEMENTED.

Sources read for this runbook: `training/qlora_colab.py`, `training/sweep.yaml`, `training/storage.py`,
`training/README.md`, `scripts/make_colab_bundle.py`, `scripts/run_model_matrix.py`, `training/data_gen/build_dataset.py`,
and entries 017, 018, 020.

## 0. Preconditions (all must hold before the first GPU minute)

- [ ] **Data is final.** `data/training/train.jsonl` is the assembled file, not the placeholder described in entry 020. Rebuild with `python -m training.data_gen.build_dataset --assemble --verbalized <kept file> --repair data/training/repair.jsonl` after the verbalizer run is complete (UNTESTED as a full run).
- [ ] **Audit passes.** `python -m training.data_gen.audit` exits 0 (UNTESTED on the final file).
- [ ] **Paraphrase hold-out exists.** `data/training/val_paraphrase.jsonl` is non-empty. As of entry 020 it is 0 bytes. Without it the phrasing-memorisation check in section 5 cannot run.
- [ ] **Eval is frozen with code hashes.** `python scripts/freeze_eval.py --check` prints OK. **Code hashes are NOT in the freeze yet** (planned `code_sha256`, not in `scripts/freeze_eval.py`). Until it is, record the git commit (`git rev-parse HEAD`) in every result entry.
- [ ] **Baselines for both models on the same commit.** `python scripts/run_model_matrix.py` (dev, two runs per model) for `qwen3-4b` and `qwen2.5-coder-1.5b`. Both must have been run from the same commit as the data bundle. Entry 020 says no full baseline has been run yet.
- [ ] **Bundle built.** `python scripts/make_colab_bundle.py --strict` succeeds. See section 1, because the bundle has a gap (below).
- [ ] **Clean tree.** `python -m pytest -q tests/unit/test_no_control_chars.py` passes.

**Known bundle gap (from the code):** `make_colab_bundle.py` packs only `train.jsonl`, `val.jsonl`, `train_25.jsonl`, `train_50.jsonl`. It does **not** pack `val_paraphrase.jsonl`, `repair.jsonl` or `abstain.jsonl`. The trainer reads only `train.jsonl` and `val.jsonl`. Each arm in section 3 therefore needs its own `train.jsonl` (and its own bundle), built with a separate `--out-dir`. Use `build_dataset --assemble --out-dir <dir>` for that; it is UNTESTED.

## 1. Where to run

| Option | Use it for | Durability (from `training/storage.py`, `qlora_colab.py` Cell 2c) |
|---|---|---|
| Colab (T4, 16 GB) | Primary. Clone or upload the repo, run `training/qlora_colab.py` cell by cell | Local `/content/out/...`, then Drive `/content/drive/MyDrive/sql_copilot/ckpts/<RUN_ID>` when Drive is mounted |
| Kaggle GPU | Second runtime for the same script | Local, then `/kaggle/working/ckpts/<RUN_ID>` (Kaggle output) |
| HF Hub private repo | Optional third copy of checkpoints, so a Colab loss does not lose the run | Only when `HF_TOKEN` is set; repo name from `HF_REPO` (default `your-user/sql-copilot-ckpts`) |

Settings to set before running (from the file, not from memory):

- **`MODEL`** (env): `qwen3-4b` (default) or `qwen2.5-coder-1.5b`. Keys in `training/sweep.yaml`.
- **`LR`, `R`, `EPOCHS`** (env): defaults `2e-4`, `16`, `2`. These match the single starting config in section 3.
- **`SAVE_EVERY`** (env): default `50` optimizer steps.
- **`SMOKE`** (env): `1` for the smoke run, default `0`.
- **`HF_TOKEN`** (env, optional): private HF write token. Read from the environment and never printed. Store it as a Colab secret or Kaggle secret, never in the notebook text.
- **`HF_REPO`** (env, optional): the private HF repo name.
- **`RUN_ID` is NOT an env var.** The script computes it as `<MODEL>_lr<LR>_r<R>_e<EPOCHS>` with `_smoke` appended in smoke mode. Read it from Cell 1's printout.
- **`REPO_URL`** in the file is a placeholder (`https://github.com/YOUR_USER/SQL_generator.git`). Edit it before Cell 2, or upload the repo folder to `/content/SQL_generator` yourself.
- **Data in the clone.** Cell 2 asserts that `data/training/train.jsonl` and `val.jsonl` exist in the cloned repo. `data/training/` is gitignored, so a plain `git clone` does **not** contain them. Upload the bundle contents (or the two files) into `/content/SQL_generator/data/training/` before Cell 2.

Colab notes, from the code: Cell 2b mounts Drive only on Colab. Cell 4 asserts a GPU is present (choose T4 or the Kaggle GPU). The file's fp16 setting is for T4. On an A100 or L4, the file comments say to change to bf16 (not done by the code; UNTESTED).

## 2. Smoke run first (UNTESTED)

Set `SMOKE=1`, `MODEL=qwen3-4b`, and run cells 1 to 8 (cell 9+ is shell commands, skip for smoke).

Expected (from `qlora_colab.py`):
- Cell 3 prints `kept N, dropped M over 4096 tokens` for train and val, and the longest tokenized example in smoke mode.
- Cell 3 prints `TRAINED TEXT ...`. It must show the assistant JSON ending with `<|im_end|>`. The script asserts this. Check it by eye.
- Cell 5 prints `trainable params`.
- Cell 6 trains 20 steps (`max_steps` 20 from `sweep.yaml` smoke block), with eval every 10 steps and a checkpoint every 10 steps.
- The last print is `SMOKE peak GPU memory (GB): ...`.

**Record:** peak GPU memory (GB), steps per second (from the Trainer log), the number of dropped rows per split, longest example in tokens, and whether `new best val loss` printed.

**Pass:** no OOM, loss went down, checkpoints appeared in the durable backends, the merge in Cell 8 completes (smoke also runs the merge). Cell 8 needs about 9 GB of system RAM for the 4B model.

**Failure patterns:**
- `no GPU` assert: the runtime is CPU. Change the runtime type.
- `missing ...train.jsonl`: section 1 data step was skipped.
- `chat template ... lacks <|im_start|>`: the tokenizer is not ChatML. Stop and check the base model name.
- `mask boundary wrong`: the trained text does not end at `<|im_end|>`. Do not train. Check `training/masking.py`.
- `every row is over the length limit`: the data is wrong. Check the row lengths.
- OOM on the 4B model: the file's batch is 1 with gradient checkpointing. Lower nothing else first; report the memory and stop.
- `publish` or `fetch_newest` errors: printed, not fatal. A failing backend is skipped. Check the backend list printed in Cell 2c.

## 3. Experiment arms, in order

Every arm trains the same model with the same single config first. Do not sweep until the first config is done and recorded.

**Starting config (the only one to run first):** `LR=2e-4`, `R=16`, `EPOCHS=2`, `MODEL=qwen3-4b`. Grid from `sweep.yaml` (`lr` 1e-4 and 2e-4, `r` 16 and 64, `epochs` 2 and 3) is for later and only if time allows.

| Arm | Data | Status | Decision use |
|---|---|---|---|
| **Arm 1 (main)** | template + paraphrase rows | **NOT IMPLEMENTED as a flag.** `build_dataset` composes schema-shuffle rows automatically (`TARGET_SHARES` schema_shuffle 0.15) whenever templates or paraphrases exist. There is no switch to leave them out. A build variant is needed first | Baseline for the fine-tune |
| **Arm 2** | Arm 1 + schema_shuffle | Built in, same as Arm 1; separating Arm 1 from Arm 2 needs the same build variant | Tests whether shuffling the schema helps |
| **Arm 3** | Arm 2 + repair rows | `build_dataset --assemble --repair data/training/repair.jsonl` (flag exists; repair share 0.10) | Tests the repair-pair idea |
| **Arm 4 (optional ablation)** | Arm 3 + abstain rows | **BLOCKED.** `--with-abstain` and `--abstain` exist, but the refusal prompt contract (entry 018) is not implemented, so the target rows have no agreed prompt. Do not run | Refusal behaviour |
| **Learning curve** | `train_25`, `train_50`, `train` of the same arm | Files produced by `build_dataset` (`make_colab_bundle.py` packs them). Run the same config on each | Is more data still helping? |

Models, in order: **Qwen3-4B first** (`MODEL=qwen3-4b`), then **Qwen2.5-Coder-1.5B** (`MODEL=qwen2.5-coder-1.5b`) on the same data bundle. Batch and accumulation for each are in `sweep.yaml`.

Rule for each arm: take the best adapter by val loss (the file keeps the best epoch, not the last step), merge, quantise, evaluate with section 4. Record every arm in a new numbered `docs/results/` entry, never by editing an old one.

## 4. After training (UNTESTED)

1. **Merge** (Cell 8) writes `/content/out/<RUN_ID>/merged-fp16`.
2. **GGUF** (Cell 9+, shell commands in the notebook): `convert_hf_to_gguf.py --outtype f16`, then `llama-quantize` to `Q8_0` and `Q4_K_M`. The converter is pinned to llama.cpp `b12175` (the same tag as `scripts/setup_llama.sh`). The optional imatrix step is not done by default.
3. **Download** the two GGUFs and `best_adapter` from Drive. Do not commit them. Place the GGUFs under `models/<name>/` (gitignored).
4. **Serve one GGUF at a time** on the PC: `MODEL=models/<name>/model-Q4_K_M.gguf bash scripts/start_llama.sh`, then evaluate.
5. **Evaluate with the matrix:**
   `python scripts/run_model_matrix.py --model "<LABEL>=models/<name>/model-Q4_K_M.gguf" --only "<LABEL>"`
   (flags from `run_model_matrix.py`: `--model LABEL=PATH` repeatable, `--only LABEL` repeatable, `--limit N` dry runs only, `--include-test`.)
6. **Test split: ONCE, at the very end, for the single chosen model only** (`--include-test`). Do not run it for each arm.

Also evaluate Q8_0 the same way, to measure quantisation drift between the two formats.

Cell 10 of the notebook prints these commands for you.

## 5. How to read results

Use the matrix summary (`eval/results/matrix_summary_<time>.md`) and the `compare_runs.py` verdicts. Thresholds, as estimates:

- **Noise.** One dev item = 0.74 points on n = 136. Discordant pairs decide significance (exact McNemar, two-sided, p < 0.05). Checked here: 6 disagreements all one way gives p = 0.031 (significant); 9 to 3 gives p = 0.146 (not). So "about 6 net items" is a rough noise estimate, not a rule. Use the compare_runs verdict.
- **Same-setting noise.** The matrix's two dev runs of the same model show the run-to-run noise. A gap smaller than that is no change.
- **Latency.** p95 under 10 s (CLAUDE.md success criterion).
- **Peak VRAM.** Must stay under 4 GB with headroom (entry 016: about 930 MiB headroom at CTX 4096). The matrix records it.
- **JSON-valid rate and invented-column rate.** Read them from the result JSON. **Field names not checked here**: open one `eval/results/*.json` after the first run and confirm the keys before using them in a decision.
- **val_paraphrase gap.** The gap between template-phrased val loss and paraphrase val loss (entry 005). `qlora_colab.py` does not read `val_paraphrase.jsonl`; this check is manual (UNTESTED).

## 6. Decision table (proposal, not agreed)

| Pattern | Suggests | Next |
|---|---|---|
| Dev up clearly (beyond noise), val_paraphrase up too | The fine-tune helps and the gain is not just wording | Check test once; ship candidate |
| Dev up, val_paraphrase flat | Phrasing memorised: the model learned template wording | More paraphrase variety, cap copies per SQL, retrain |
| Dev flat, val loss down | Training fits but does not transfer | Check the train/serve context shift (section 7); try schema_shuffle |
| Dev down vs baseline | Bad data or a bad mask | Audit again; check the masked text; do not ship |
| JSON-valid rate down | Output format drift | Check the prompt output contract (v2: `sql`, `assumptions`) and the training targets |
| Peak VRAM over the limit at CTX 4096 | Model too big for the card | Use Q4_K_M only, or a smaller model |
| Learning curve still rising at `train` | More data would help | Build a larger pool, same arm |
| Learning curve flat from 50% | Data is not the bottleneck | Change the arm or the model, not the size |

## 7. Things that go wrong (and the fix)

| Problem | Fix (from the code, UNTESTED) |
|---|---|
| Colab disconnects | Re-run Cell 6. It resumes from the newest COMPLETE checkpoint on any backend (`fetch_newest`). Partial copies with no COMPLETE marker are ignored |
| Drive mount fails | Cell 2b prints an error; local and Kaggle/HF backends still run. The checkpoint copy is logged and skipped |
| Over-long rows | Rows over 4096 tokens are dropped, never truncated (truncation removes the answer). Read the dropped count in Cell 3; a large number means the prompt context is too big |
| Wrong chat template | Cell 3 and Cell 6 assert the ChatML tags and the `<|im_end|>` ending. A failure stops the run |
| Mask wrong | Cell 3 `TRAINED TEXT` printout. Check by eye before the full run |
| Data missing in the clone | Section 1: upload the bundle into `data/training/` |
| Run ID collision | Checkpoints are per RUN_ID; a smoke run cannot resume a full run |
| Loss goes up | Lower the LR (the grid has 1e-4) before changing anything else |
| Q4_K_M or Q8_0 converter fails | Check the llama.cpp tag (b12175) and the converter requirements file. Record the fix in a new entry |
| Matrix refuses (exit 2) | `freeze_eval.py --check` failed: the eval changed. Re-freeze and re-run every baseline (section 0) |
| Matrix refuses (exit 3) | A server already listens on 8080. `taskkill //IM llama-server.exe //F` |
| Notebook edits lost | Keep the edited notebook in Drive or the repo; the file is untested as a notebook |

## Open items (not yet in the code)

- Build switch to leave out schema_shuffle or paraphrase rows (Arm 1 vs Arm 2).
- Per-arm bundle (the bundle packs only four fixed files).
- `code_sha256` in `freeze_eval.py`.
- Refusal prompt contract for Arm 4 (entry 018).
- Trainer reads only train and val; the paraphrase check is manual.
