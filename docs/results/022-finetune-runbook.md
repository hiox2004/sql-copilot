# 022 - Fine-tune runbook (end to end)

Status: the Colab mechanics were run once end to end in **smoke mode** (entry 025, MEASURED on a free T4). Full-length runs, the served GGUF and quality numbers are **UNTESTED**. Anything not in entry 025 is marked UNTESTED.

Baselines are already taken (entry 023, commit bf4faca). Do not rerun them unless the code hashes change.

## 0. Preconditions (PC side)

- [x] Baselines for both models on the frozen eval: entry 023 (MEASURED).
- [x] Arms A1, A2, A3 in `data/training/arms/<ARM>/`, with manifests. Re-run `python -m training.data_gen.audit` before a run.
- [ ] A4 (abstention) is **BLOCKED**: the refusal contract in entry 018 is not implemented. Do not run it.
- [x] Per-arm bundles: `python scripts/make_colab_bundle.py --arm A1` writes `dist/colab_bundle_A1.zip` and `dist/colab_bundle_A1.zip.sha256` (A2 and A3 the same way).
- [ ] Before a run: `python scripts/freeze_eval.py --check` prints OK (the freeze hashes the code too, `code_sha256`).
- [ ] Before comparing a run: `scripts/run_model_matrix.py` records provenance. Use `--strict` to refuse a comparison when the code differs.

## 1. Where to run

| Option | Use | Notes |
|---|---|---|
| Colab, free T4 (15.36 GB) | Primary for Qwen3-4B | Smoke run MEASURED (entry 025). Session limits for multi-hour runs UNTESTED |
| Kaggle GPU | When Colab is out of quota | UNTESTED |
| HF Hub private repo | Optional extra checkpoint copy | Only with `HF_TOKEN` (and `HF_REPO`) set. Token is never printed |

## 2. Colab sequence (what actually worked in entry 025, in this order)

**Step 1, upload and unzip the bundle.** Upload `colab_bundle_A1.zip` and its `.sha256` to Drive or the session. Check the hash (`sha256sum` must match the `.sha256` file), then unzip into the repo folder:

```
!sha256sum -c colab_bundle_A1.zip.sha256
!unzip -o colab_bundle_A1.zip -d /content/SQL_generator
```

**Step 2, install the pinned libraries** (one cell, once per runtime; UNTESTED as a single line, the pieces were installed in entry 025):

```
!pip -q install "transformers>=5.0" "peft>=0.19.1" "accelerate>=1.4.0" "bitsandbytes>=0.45" datasets pyyaml
```

Entry 025 found that Colab's old `torchao` makes PEFT raise an ImportError when loading an adapter. If you see that error, uninstall `torchao`.

**Step 3, mount Drive in its own cell first.** The training file expects `/content/drive/MyDrive` (checkpoints and the best adapter go there).

```
from google.colab import drive
drive.mount("/content/drive")
```

**Step 4, smoke run.** Set the settings in the environment, then run the training file:

```
import os
os.environ.update(MODEL="qwen3-4b", ARM="A1", SMOKE="1")
%run /content/SQL_generator/training/qlora_colab.py
```

`DATA_DIR` is NOT needed with the bundle: the zip stores the arm's files directly under `data/training/` (MEASURED: the smoke run in entry 025 worked without it). Set it only if you keep the data somewhere else.

**Step 5, full run.** Same cell with `SMOKE="0"`. Resume after a disconnect is done by redoing steps 1 to 3 and then running the same cell again. The run resumes from the newest complete checkpoint (UNTESTED under a real disconnect; entry 025 tested a re-run resuming from a checkpoint).

**Step 6, merge in a separate process.** The merge crashed free Colab for RAM in the first attempt (entry 025, bug 3), so it is now its own script:

1. **Runtime > Restart session.** This frees the training process's memory.
2. Redo steps 1 to 3 (the files are gone after a restart unless they are on Drive).
3. Set the run ID from step 4 and run the merge file:

```
import os
os.environ.update(RUN_ID="A1_qwen3-4b_lr0.0002_r16_e2", MODEL="qwen3-4b")
%run /content/SQL_generator/training/merge_adapter.py
```

**Step 7, GGUF export.** Shell cells, after the merge:

```
!git clone --branch b12175 --depth 1 https://github.com/ggml-org/llama.cpp /content/llama.cpp
!pip -q install /content/llama.cpp/gguf-py sentencepiece protobuf
!python /content/llama.cpp/convert_hf_to_gguf.py /content/out/<RUN_ID>/merged-fp16 --outtype f16 --outfile /content/out/<RUN_ID>/model-f16.gguf
!cmake -S /content/llama.cpp -B /content/llama.cpp/build -DGGML_CUDA=OFF -DLLAMA_CURL=OFF
!cmake --build /content/llama.cpp/build --config Release --target llama-quantize -j 4
!/content/llama.cpp/build/bin/llama-quantize /content/out/<RUN_ID>/model-f16.gguf /content/out/<RUN_ID>/model-Q4_K_M.gguf Q4_K_M
!/content/llama.cpp/build/bin/llama-quantize /content/out/<RUN_ID>/model-f16.gguf /content/out/<RUN_ID>/model-Q8_0.gguf Q8_0
```

Do **not** install `llama.cpp/requirements/...`: entry 025 found it can downgrade transformers. Use the `gguf-py` line above.

**Step 8, copy and download.** Copy the two GGUFs and the best adapter to Drive, then download them to the PC. Do not commit them. Put the GGUFs under `models/<name>/` (gitignored).

## 3. Measured expectations (entry 025, smoke run, A1)

| Item | Measured |
|---|---|
| Peak GPU memory, training (torch max allocated) | 12.27 GB on the 15.36 GB T4 (one allocator warning, recovered) |
| Merge, GPU peak | 8.39 GB |
| Merge, write of the 8 GB model shard | 11 min 8 s (slow Colab disk) |
| GGUF f16 | 7.5 GiB, converted in about 90 s |
| Q4_K_M | 2.4 GB |
| Q8_0 | 4.0 GB, quantised in 82.7 s |
| 20 smoke steps, with 2 evals and 2 checkpoints | 15 min 17 s |

Expect about 13 GB peak on the real longest rows (estimate from chars / 4.09; UNTESTED on full data).

## 4. Serve and evaluate on the PC

The notebook's last cell prints "serve first" and a command. **That text is stale.** `scripts/run_model_matrix.py` starts its own `llama-server` on 127.0.0.1:8080 for each model. It **refuses (exit 3) if something already answers on port 8080**. So do not start `start_llama.sh` first; stop any running server, then run:

`python scripts/run_model_matrix.py --model "<LABEL>=models/<name>/model-Q4_K_M.gguf" --only "<LABEL>"`

Run Q8_0 the same way to measure quantisation drift. The served Q4_K_M file is the one that counts. Compare only against entry 023 on identical code hashes (`--strict`).

The test split is spent **once**, at the end, for the chosen model only (`--include-test`). UNTESTED.

## 5. Arms and the decision rule

| Arm | Data | Status |
|---|---|---|
| A1 | template + paraphrase | Built (3066 train rows) |
| A2 | A1 + schema_shuffle | Built (3739) |
| A3 | A2 + repair | Built (4241) |
| A4 | A3 + abstain | **BLOCKED** (entry 018) |

Learning curve: the same arm's `train_25.jsonl` and `train_50.jsonl`, against `train.jsonl`. All arms share one `val.jsonl` and `val_paraphrase.jsonl`, so val losses compare across arms. The best adapter is chosen by `eval_val_loss` only.

Config for the first run: `LR=2e-4`, `R=16`, `EPOCHS=2`. Models: Qwen3-4B first, then Qwen2.5-Coder-1.5B on the same arm.

Thresholds (from entry 023 and the binomial rule, COMPUTED): the 4B noise is +1.5 points (2 disagreeing items). A win of 6 items with no losses is the first p < 0.05 (2 x (1/2)^6 = 0.031). Nine wins against three losses is noise (p = 0.146). Use the compare_runs verdict.

Also check: p95 under 10 s; peak VRAM with headroom under 4 GB on the PC; JSON failure and invented-column counts; the paraphrase gap (`eval_val_paraphrase_loss` minus `eval_val_loss`, printed per epoch).

## 6. Decision table (proposal, not agreed)

| Pattern | Suggests | Next |
|---|---|---|
| Dev up beyond noise, paraphrase gap small | Real gain | Test split once; ship candidate |
| Dev up, paraphrase gap large | Wording memorised | More paraphrase variety, retrain |
| Dev flat, val loss down | Fit without transfer | Check the train/serve context shift |
| Dev down vs baseline | Bad data or mask | Re-audit; check the trained text |
| Invented columns down, wrong rows flat | Grounding fixed, logic not | Work on logic data |
| Peak VRAM over the limit | Model too big | Q4_K_M only, or the 1.5B |

## 7. Tips for a free Colab session (from entry 025 and the code; session limits UNTESTED)

- Keep the Colab tab open and the session active. Free sessions disconnect when idle or when the limit is reached.
- Keep the PC awake and plugged in if you serve or evaluate locally in the same hour.
- After a disconnect: redo steps 1 to 3, then run the same training cell. It resumes from the newest complete checkpoint.
- The merge is slow (about 11 minutes for the shard). Budget for it.

## 8. Things that go wrong

| Problem | Fix |
|---|---|
| OOM at training | Report the peak and stop; do not change settings silently. The T4 runs near full (entry 025) |
| Merge crashes the runtime | Use the separate merge process (step 6) |
| `TrainingArguments` warmup error | transformers 5.x: `warmup_steps`, not `warmup_ratio`. Fixed in the file (entry 025) |
| PEFT ImportError on load | Uninstall the old `torchao` |
| GGUF conversion breaks transformers | Do not use the llama.cpp requirements file; use `gguf-py` |
| Matrix refuses (exit 3) | A server already answers on 8080; stop it (`taskkill //IM llama-server.exe //F`) |
| Matrix refuses (exit 2) | The frozen eval changed: re-freeze and re-run baselines |
| Matrix refuses with `--strict` | Code differs between compared runs: re-run on one commit |
