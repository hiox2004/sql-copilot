# 022 - Fine-tune runbook (end to end)

Status: **UNTESTED on GPU.** Every Colab, Kaggle, GGUF-converter and training step is UNTESTED. The PC steps (data, freeze, bundle, matrix) are MEASURED where entries 020 and 023 say so. Flags below come from the files named; nothing is invented.

Baselines are already taken (entry 023, commit bf4faca). Do not rerun them unless the code hashes change.

## 0. Preconditions

- [x] Baselines for both models on the frozen eval: `eval/results/matrix_summary_20261107-100900.md`, entry 023 (MEASURED).
- [x] Arms A1, A2, A3 exist under `data/training/arms/<ARM>/` with `manifest.json` and pass the audit (per entry 020 and the manifests; re-run the audit before a run).
- [ ] A4 (abstention) is **BLOCKED**: the refusal prompt contract in entry 018 is not implemented. Do not run it.
- [x] Per-arm bundles: `python scripts/make_colab_bundle.py --arm A1` (and A2, A3) writes `dist/colab_bundle_<ARM>.zip` and a `.sha256` file.
- [ ] Before each run: `python scripts/freeze_eval.py --check` prints OK. The freeze now hashes the code that shapes a run (`code_sha256`).
- [ ] Before comparing a run: `python scripts/run_model_matrix.py` records provenance (git commit, dirty files, code hashes). Use `--strict` to refuse a comparison when the code differs.

## 1. Where to run

| Option | Use | Durability |
|---|---|---|
| Colab, T4 16 GB | Primary for Qwen3-4B | Local `/content/out/...`; Drive `ckpts/<RUN_ID>` when Drive is mounted |
| Kaggle GPU | When Colab quota is gone | Local; `/kaggle/working/ckpts/<RUN_ID>`, durable only within the session unless downloaded |
| HF Hub private repo | Optional extra copy | Only with `HF_TOKEN` set; repo from `HF_REPO` |

Settings, read from the environment in `training/qlora_colab.py`:

- `MODEL`: `qwen3-4b` (default) or `qwen2.5-coder-1.5b`.
- `ARM`: `A1`, `A2`, `A3` (the run ID starts with it). Default `adhoc`.
- `DATA_DIR`: the unzipped bundle folder. Default is the repo's `data/training`, which is gitignored and absent from a fresh clone, so set it on Colab.
- `LR` (default `2e-4`), `R` (`16`), `EPOCHS` (`2`), `SAVE_EVERY` (`50`), `SMOKE` (`0`).
- `HF_TOKEN` (optional, secret, never printed) and `HF_REPO`.
- `RUN_ID` is computed as `<ARM>_<MODEL>_lr<LR>_r<R>_e<EPOCHS>`, with `_smoke` appended in smoke mode. It is not an env var.
- `REPO_URL` in the file is a placeholder: edit it, or upload the repo folder to `/content/SQL_generator`.

Upload the arm's zip to Drive, unzip it, and point `DATA_DIR` at it.

## 2. Smoke run first (UNTESTED)

`SMOKE=1`, `MODEL=qwen3-4b`, `ARM=A1`. Run the training cells. Smoke uses 50 train rows, 20 steps, and evals every 10 steps.

Expected:
- Dropped-row counts per split (over-long rows are dropped, never truncated). Record them.
- The `TRAINED TEXT` printout ends with the end-of-turn marker. The script asserts this.
- An eval line with `eval_val` and `eval_val_paraphrase` losses (the smoke run requires the paraphrase file).
- `SMOKE peak GPU memory (GB)` at the end. Record it.

Pass: no OOM, loss decreased, checkpoints published to the backends. Smoke also runs the merge, so it checks disk and RAM (about 9 GB system RAM for the 4B).

Failure patterns:
- `no GPU` assert: runtime is CPU.
- `missing ... train.jsonl` or `val.jsonl`: `DATA_DIR` is wrong.
- `chat template ... lacks <|im_start|>`: wrong base model name.
- `mask boundary wrong`: stop; check `training/masking.py`.
- `every row is over the length limit`: data problem.
- OOM: report the memory numbers and stop. Do not change settings silently.

## 3. Experiment arms

Same single config for every arm first: `LR=2e-4`, `R=16`, `EPOCHS=2`. The `sweep.yaml` grid (lr 1e-4, r 64, epochs 3) is for later and only if time allows.

| Arm | Data | Status |
|---|---|---|
| A1 | template + paraphrase rows | Built (`data/training/arms/A1`, 3066 train rows) |
| A2 | A1 + schema_shuffle | Built (3739 train rows) |
| A3 | A2 + repair rows | Built (4241 train rows) |
| A4 | A3 + abstain rows | **BLOCKED** (refusal contract, entry 018, not implemented) |

Learning curve: the same arm's `train_25.jsonl` and `train_50.jsonl` against the full `train.jsonl`. The bundle contains all three.

All arms share the same `val.jsonl` and `val_paraphrase.jsonl` (built from the same held-out templates), so val losses are comparable across arms. The best adapter per run is chosen by `eval_val_loss` only.

Models: Qwen3-4B first, then Qwen2.5-Coder-1.5B on the same arm.

Decision after each run: evaluate the served GGUF (section 4) and compare with the matching base in entry 023 using the thresholds in section 5.

## 4. After training (UNTESTED)

1. The notebook's merge cell writes the merged fp16 model (CPU, about 9 GB RAM).
2. GGUF export (shell cells in the notebook): `convert_hf_to_gguf.py --outtype f16`, then `llama-quantize` to `Q8_0` and `Q4_K_M`. The converter is llama.cpp tag `b12175`, the same engine the laptop serves.
3. Download the two GGUFs and `best_adapter` from Drive. Put the GGUFs under `models/<name>/` (gitignored). Do not commit them.
4. Serve one GGUF at a time: `MODEL=models/<name>/<file>.gguf bash scripts/start_llama.sh`.
5. Evaluate: the notebook's last cell prints the command, which is `python scripts/run_model_matrix.py --model LABEL=PATH --only LABEL`. Run it for Q4_K_M (the served format) and Q8_0 to measure quantisation drift.
6. The test split is spent **once**, at the end, for the single chosen model, with `--include-test`.

## 5. Reading results

Use the matrix summary and its `compare_runs.py` verdicts. All numbers are estimates until a run is done.

- **Noise floor**: the two dev runs of the same model (entry 023): 4B +1.5 points (2 items, McNemar p = 0.5), 1.5B identical.
- **Significance**: a net gap of about 6 items on dev n = 136 is the first p < 0.05 result when the disagreements are one-sided (6 to 0 gives p = 0.031). With disagreements split (9 to 3, p = 0.146) the same gap is noise. Use the compare_runs verdict, not a percentage.
- **Latency**: p95 under 10 s (CLAUDE.md success criterion). Entry 023 shows a p95 spread of 14.1 s and 8.2 s between two identical 4B runs, so judge on repeated runs.
- **Peak VRAM**: must stay under 4 GB with headroom (entry 016: about 930 MiB headroom at CTX 4096).
- **JSON failure rate** and **invented-column rate**: reported in the matrix and entry 023 failure classes (4B: 0 JSON failures, 8 invented columns; 1.5B: 1 and 36).
- **Paraphrase gap**: `eval_val_paraphrase_loss` minus `eval_val_loss`, printed per epoch. A large positive gap means memorised wording.

## 6. Decision table (proposal, not agreed)

| Pattern | Suggests | Next |
|---|---|---|
| Dev up beyond noise, paraphrase gap small | Real gain | Test split once; ship candidate |
| Dev up, paraphrase gap large | Wording memorised | More paraphrase variety, fewer copies per SQL, retrain |
| Dev flat, val loss down | Fit without transfer | Check the train/serve context shift (training shows gold tables plus distractors; serving uses retrieval) |
| Dev down vs baseline | Bad data or mask | Re-audit; check the trained text; do not ship |
| Invented columns down, wrong_rows flat | Schema grounding fixed, SQL logic not | Work on the logic data, not the size |
| Peak VRAM over the limit | Model too big | Q4_K_M only, or the 1.5B |
| Learning curve still rising at `train` | More data would help | Bigger pool, same arm |
| Learning curve flat from 50% | Data is not the bottleneck | Change arm or model |

## 7. Things that go wrong

| Problem | Fix |
|---|---|
| Colab disconnects | Re-run the training cell. It resumes from the newest COMPLETE checkpoint on any backend |
| Drive mount fails | Printed and skipped; local and other backends continue |
| Over-long rows | Dropped and counted, never truncated. A large count means the context is too big for 4096 |
| Wrong chat template | Asserted at the start; the run stops |
| Trained text wrong | Check the printout by eye before the full run |
| Data missing in a fresh clone | Set `DATA_DIR` to the unzipped arm bundle |
| Smoke checkpoint resumed by a full run | Cannot happen: checkpoints are per `RUN_ID`, which includes `_smoke` |
| Loss goes up | Lower the LR (1e-4) before changing anything else |
| Converter or quantise fails | Check tag `b12175` and the converter requirements; record the fix |
| Matrix refuses on freeze | `freeze_eval.py --check` failed: re-freeze and re-run baselines (deliberate step) |
| Matrix refuses with `--strict` | Code differs between compared runs: re-run on one commit |
| Server port busy | `taskkill //IM llama-server.exe //F` |
