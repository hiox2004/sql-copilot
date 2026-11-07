# 017 - Baseline protocol: one harness for every model (2026-11-07)

Purpose: before fine-tuning, measure the base models and any tuned model the same way, on the same
frozen eval, so a before/after claim is provable. Status: harness built and unit tested; a dry run
(`--limit 3`, one model) worked. **Full baseline runs not done yet.** NOT VERIFIED: any accuracy here.

## Pieces
- `scripts/freeze_eval.py`: writes `eval/FROZEN.json` with SHA-256 of every `data/eval/golden/*.yaml`,
  `data/eval/unanswerable.yaml`, `src/t2sql/validation/splits.py`, the dictionary and profile, the
  prompt version, and dev/test item counts per golden domain. `--check` exits 1 on any difference.
- `scripts/run_model_matrix.py`: for each model, starts llama-server on 127.0.0.1:8080 (same flags as
  `scripts/start_llama.sh`, `CTX` default 4096), waits for `/health`, runs `run_baseline.py --mode
  retrieved` for each run (prompt v2, default temperature, no repair), samples peak VRAM with
  `nvidia-smi` every 0.5 s during each run, stops the server with `taskkill /IM llama-server.exe /F`.
  Then writes `eval/results/matrix_<model>_<run>.json` and `eval/results/matrix_summary_<time>.md`
  (table + `compare_runs.py` output for each model's two dev runs and for each model pair).
- `tests/unit/test_model_matrix.py`: fake hooks, no server. Covers the manifest diff, the refusals,
  start/stop ordering, teardown after a failed run, the summary table and the comparison plan.

## Commands
Run from the repo root in Git Bash, venv active, database up (`docker compose ... up -d --wait`).

```bash
python scripts/freeze_eval.py            # once, when the eval is final (overwrites eval/FROZEN.json)
python scripts/freeze_eval.py --check    # any time: must print OK
python -m pytest -q tests/unit/test_model_matrix.py

# Dry run (proves the pipeline; not a result):
python scripts/run_model_matrix.py --only qwen3-4b --limit 3

# Baseline, dev only (noise floor = the two dev runs):
python scripts/run_model_matrix.py

# Add a tuned model next to the defaults (label=path, repeatable):
python scripts/run_model_matrix.py --model qwen3-4b-tuned-v1=models/tuned/x-Q4_K_M.gguf

# Test split: spend ONCE per model set, only for final numbers:
python scripts/run_model_matrix.py --include-test
```

Refusals and exit codes: 2 = `freeze_eval --check` fails (eval or code changed since freezing);
3 = something already answers on 127.0.0.1:8080 (stop any old server first); 4 = `--strict` and the
compared runs used different code (the summary still gets written).

## What to record (per run, from the summary)
- accuracy %, executes %, JSON failure %, p50 / p95 latency, peak MiB, n, split.
- Noise delta: dev2 minus dev1 accuracy for the same model. Same settings, so any gap is noise.
  Treat differences smaller than the noise delta (and the compare_runs verdict "noise") as no change.
- The `matrix` block inside each JSON: model file, server CTX, frozen SHA-256, limit.

## How to read it
1. `freeze_eval --check` must be OK. If not, the runs are not comparable; re-baseline everything.
2. Compare models only with the `compare_runs.py` verdict printed in the summary (exact McNemar and
   paired bootstrap on the same items). Accuracy gaps alone are not evidence.
3. n=136 dev items (at the time of freezing): 1 item is about 0.7 points. Read per-domain counts too.
4. Peak MiB must stay under the 4 GB card limit with headroom (see entry 016: ~930 MiB at CTX 4096).

## Code hashes (added after review)
`eval/FROZEN.json` also hashes `code_sha256`: the files that shape a run (`CODE_FILES` in
`scripts/freeze_eval.py`: prompt, context, retrieval, bm25, result scoring, splits, `run_baseline.py`).
Any change to them fails `--check` until someone re-freezes on purpose.
Every matrix result JSON records, under `summary.matrix.code`: the git commit (`git rev-parse HEAD`),
the list of uncommitted edits to `CODE_FILES`, and the per-file hashes. The summary's header shows the
same. `compare_runs.py` and the matrix both print a loud `DIFFERENT CODE` warning when two compared runs
have different hashes, or when one has no provenance. Use `--strict` to make that a refusal (exit 4).

**Rule: base and tuned runs must come from identical code hashes.** Run them in the same
`run_model_matrix.py` invocation, with the same frozen eval, or check that `code_mismatch` is empty.
A pair with a `DIFFERENT CODE` warning is not a comparison; re-run both.

## Rule
**Tuned and base models are compared only via this script**, with the same frozen eval and the
same settings. Do not compare a number from one script or prompt version against another. Any golden
edit after freezing invalidates old baselines: re-freeze, then re-run the baseline.

## Learned / next
Dry run (one model, `--limit 3`, 2 dev runs, one server start): 47 s wall clock in total. Peak VRAM
3186 MiB at CTX 4096 (entry 016 measured 3165 MiB on its own run, so the peak varies by about 20 MiB).
p50 4.4-4.9 s per item. Three items say nothing about accuracy. Next: full dev baseline for both
models, then the test split once.
