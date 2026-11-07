> Full runbook with the Colab sequence that worked in smoke mode (entry 025), the arms and the decision rules: [docs/results/022-finetune-runbook.md](../docs/results/022-finetune-runbook.md). Status of every piece: `docs/results/020-prefinetune-status.md`.

# QLoRA fine-tune on Colab

**Status:** the smoke run worked end to end on a free T4 (entry 025, MEASURED). Full-length runs, the served GGUF and quality numbers are UNTESTED.

## Steps (short form; details and expectations in the runbook)

1. **Build the arm on the PC** (`data/training/arms/<ARM>/`, see `docs/setup.md`). Run `python -m training.data_gen.audit` and expect exit 0.
2. **Bundle the arm:** `python scripts/make_colab_bundle.py --arm A1` writes `dist/colab_bundle_A1.zip` and a `.sha256` file.
3. **Colab, step 1:** upload the zip. Check its hash, unzip into `/content/SQL_generator`.
4. **Colab, step 2:** install `transformers>=5.0`, `peft>=0.19.1`, `accelerate>=1.4.0`, `bitsandbytes>=0.45`, `datasets`, `pyyaml`. Uninstall an old `torchao` if PEFT raises an ImportError.
5. **Colab, step 3:** mount Drive in its own cell.
6. **Colab, step 4 (smoke):** `os.environ.update(MODEL="qwen3-4b", ARM="A1", SMOKE="1")`, then `%run /content/SQL_generator/training/qlora_colab.py`. Set `DATA_DIR` to the arm folder inside the unzipped bundle. Note the `run: <RUN_ID>` line.
7. **Colab, step 5 (full):** same, with `SMOKE="0"`. To resume after a disconnect, redo steps 3 to 5 and run the same cell.
8. **Colab, step 6 (merge):** Runtime > Restart session, redo step 3, then `os.environ.update(RUN_ID=..., MODEL=...)` and `%run /content/SQL_generator/training/merge_adapter.py`. The merge runs in its own process because the in-process merge crashed free Colab for RAM (entry 025).
9. **Colab, step 7 (GGUF):** clone llama.cpp at tag `b12175`, install `gguf-py sentencepiece protobuf` (not the requirements file), convert to f16, build `llama-quantize` (CUDA off), then quantise to Q4_K_M and Q8_0. Exact commands: runbook section 2.
10. **Copy the GGUFs and the adapter to Drive, then download** to the PC. Put them under `models/<name>/` (gitignored).
11. **Evaluate on the PC:** do not start the server by hand. `python scripts/run_model_matrix.py --model "LABEL=PATH" --only "LABEL"` starts its own server on 127.0.0.1:8080 and refuses (exit 3) if one already answers there. The notebook's last cell still says "serve first": that text is stale.

## Files

- `training/sweep.yaml`: model keys, shared hyperparameters (4-bit NF4, fp16 compute on the T4, 4096 tokens, LoRA r and alpha, cosine schedule), grid for later.
- `training/qlora_colab.py`: the training file, a `# %%` script run with `%run`. Settings come from the environment: `MODEL`, `ARM`, `DATA_DIR`, `SMOKE`, `LR`, `R`, `EPOCHS`, `SAVE_EVERY`, `HF_TOKEN`, `HF_REPO`. `RUN_ID` is computed (`<ARM>_<MODEL>_lr..._r..._e...`).
- `training/merge_adapter.py`: separate merge process. Needs `RUN_ID` and `MODEL`.
- `training/masking.py`: loss only on the final assistant answer and its end marker. Over-long rows are dropped and counted, never truncated.
- `training/storage.py`: checkpoint backends (local, Drive, optional HF). A checkpoint is resumed only when it is complete.
- `scripts/make_colab_bundle.py`: default bundle or per-arm (`--arm`), with `--strict`.

## Known risks

- Library pins are checked for the smoke run only (entry 025: transformers 5.22.1, peft 0.21.2, bitsandbytes 0.50.2). Re-check the installed versions before a long run.
- T4 has no bfloat16: fp16 is used.
- Memory: about 12.3 GB peak training and 8.4 GB for the merge on the T4 (entry 025). The real longest rows may need about 13 GB (estimate, UNTESTED).
- Memorisation: train and eval share one schema. Read the paraphrase gap and the test split, not dev alone.
