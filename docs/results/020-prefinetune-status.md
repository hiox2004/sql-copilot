# 020 - Pre-fine-tune status (2026-11-07)

Purpose: one page that says what exists before the first QLoRA run, what has been measured, what has
not, and the order to run things in. No new accuracy numbers are in this entry. Labels: MEASURED (run
today or recorded in an earlier entry), COMPUTED (arithmetic on recorded numbers), NOT VERIFIED.

## What exists
| Piece | State |
|---|---|
| Golden set: 214 items, split by template, dev 136 / test 78 | MEASURED: `eval/FROZEN.json` totals are dev 136, test 78 |
| Frozen eval (`scripts/freeze_eval.py`) | MEASURED: `python scripts/freeze_eval.py --check` prints OK today (exit 0). Prompt version v2, frozen_at 2026-11-06 22:42 UTC |
| Model matrix harness (`scripts/run_model_matrix.py`) | MEASURED: dry run only (`--limit 3`, entry 017). Full baseline NOT RUN |
| Training rows: `data/training/train.jsonl` | Exists (13.2 MB, built 04:55) but is a **PLACEHOLDER** (templates and schema shuffle only) until the verbalizer run finishes, per the coordinator. The old 1205-row count (entry 015) is for the earlier build, not this file |
| Abstention ablation rows: `data/training/abstain.jsonl` | MEASURED: 148 lines (entry 018). Not merged into train |
| Repair rows, verbalized and qfilter outputs | Files exist: `repair.jsonl` (3.0 MB), `verbalized.jsonl` (partial, still growing), `verbalized.failed.jsonl`; qfilter kept file present as a sample only. Counts NOT VERIFIED here |
| Validation files | `val.jsonl` exists (1.06 MB). `val_paraphrase.jsonl` exists but is **empty (0 bytes)**. Learning-curve subsets `train_25.jsonl` and `train_50.jsonl` exist |
| Colab bundle (`scripts/make_colab_bundle.py`) | NOT VERIFIED: never run to completion here |
| Trainer (`training/qlora_colab.py`) and checkpoint storage (`training/storage.py`) | NOT VERIFIED on a GPU. Storage has unit tests with temp dirs |
| Serving (`scripts/start_llama.sh`, default `CTX` 4096) | MEASURED earlier: peak 3165 MiB at 4096 (entry 016) |

## What is measured and what is not
- MEASURED, current best model: Qwen3-4B-Instruct-2507 Q4_K_M, prompt v2, dev n=96 on the older subset: 63.5% without repair, 67.7% with one repair retry (entry 004). Those numbers were on the older dev subset and are not comparable with dev n=136.
- NOT MEASURED on the 214-item set: any dev or test accuracy with the frozen eval. The test split (78 items) has never been spent on this set.
- NOT MEASURED: any fine-tuned model. No adapter has been trained.
- COMPUTED: one dev item is about 0.74 points on n=136. A net gap of 6 discordant pairs is significant only when the discordant count is about 6 or fewer (exact McNemar, two-sided, p < 0.05): 6 to 0 gives p = 0.031, 9 to 3 gives p = 0.146. See the study guide section on paired statistics.
- MEASURED (entry 016): peak 3165 MiB on the 4 GB card at CTX 4096, about 930 MiB headroom. The Q4_K_M file is 2.38 GiB on disk.

## Open risks
1. **Control-character guard:** `tests/unit/test_no_control_chars.py` failed earlier today on `tests/unit/test_data_gen_templates.py` (a stray 0x08 byte). It passes at the time of this review (re-checked), so the earlier failure is resolved in the working tree. Re-run before each commit.
2. **Training file is a placeholder.** `train.jsonl` must be rebuilt with `build_dataset --assemble` after the verbalizer run completes. `val_paraphrase.jsonl` is empty, so the paraphrase-held-out check (entry 005) cannot run yet.
3. **Dev baseline not run** on the 214-item set. Until it is, there is no reference number for the fine-tuned model to beat.
4. **Trainer and Colab steps untested.** Expect library-version and dtype fixes on the first GPU run (see `docs/setup.md`, Training data and QLoRA).
5. **Repair and verbalized data not generated.** Verbalize calls the local model and is slow (about 3-5 s per call, entry 005).
6. **Memorisation.** Training questions share template wording. Split by template is in place, but paraphrase-held-out validation (entry 005) is not built.
7. **Test split spent once only.** Use `--include-test` once per model set, for final numbers.

## Run order (from entry 017, with the data steps added)
Run from the repo root in Git Bash, venv active, database up.

1. `python scripts/freeze_eval.py --check` must print OK. If it fails, the eval changed: re-baseline everything.
2. `python -m pytest -q tests/unit/test_no_control_chars.py` must pass.
3. Start the model server only through the matrix: `python scripts/run_model_matrix.py --only qwen3-4b --limit 3` (dry run), then the full dev run `python scripts/run_model_matrix.py`. Stop stray servers with `taskkill //IM llama-server.exe //F`.
4. Data: `build_dataset --export-pool` -> `verbalize` -> `qfilter` -> `repair_pairs` and `abstain_rows` -> `build_dataset --assemble --verbalized ... --repair ...` -> `assumptions` (read only) -> `audit` (must exit 0) -> `coverage` (pass `--out` to a scratch path). Details and flags: `docs/setup.md`, "Training data pipeline".
5. `python scripts/make_colab_bundle.py --strict` once all four training files exist.
6. Train on Colab with `MODEL`, `SMOKE=1` first, then the full run. Checkpoint every `SAVE_EVERY` steps.
7. Export the GGUF, place it under `models/`, and run the matrix with `--model label=path` for dev. Compare only with `compare_runs.py` verdicts.
8. Test split once, last.

## Next
Steps 1 and 2 both pass at the time of this review. The assembly order is now set by the code (`--export-pool`, then `--assemble`); record the first full run in a new entry.

## Lessons from review (2026-11-07)
- **Comparable runs need matching code, not just matching eval.** `eval/FROZEN.json` records file hashes for eval, dictionary, profile and prompt version. It does not yet record a code hash. A `code_sha256` field is planned (NOT in `scripts/freeze_eval.py` yet). Until it exists, a base-vs-tuned comparison is comparable only if the code is known to be identical, and the claim must say so.
- **Train/serve context shift.** Training rows show the gold tables plus 1-3 BM25 distractors, with a share of all-table rows (`FALLBACK_SHARE` in `build_dataset.py`). Serving uses retrieval and a fallback. The shift is known from the code and is NOT MEASURED.
- **Prompt output contract.** Prompt v2 `OUTPUT_SCHEMA` requires `sql` and `assumptions` only (`tables_used` was dropped). Older notes that mention `tables_used` are out of date.

## Correction: failure classes (2026-11-07, MEASURED on saved v2 dev runs, n=96)
`run_baseline.py` left the stage at `json` when the model returned valid JSON but the Guard or plain
EXPLAIN rejected the SQL, so invented columns were hidden inside "json_failure". Fixed: new results use
stage `verify`; `paired_stats.failure_class` classifies old files by error text. Corrected table
(no repair -> one retry): correct 61 -> 65, wrong_rows 21 -> 26, invented_column 8 -> 1,
guard/EXPLAIN reject 6 -> 4, JSON failure 0 -> 0 (JSON validity 100%).
Reading: wrong rows are the largest failure class and repair converts errors into wrong answers
(+5). The fine-tune should be judged mainly on wrong_rows, then invented_column. Constrained JSON is
not a priority (JSON validity is already 100%).

## Update (2026-11-07, later)
- **Baselines taken (MEASURED):** both models, dev runs, commit bf4faca. See entry 023. 4B dev 67.6 and 69.1 percent; 1.5B 36.8 and 36.8 percent. Test split not spent.
- **Arms built (MEASURED from manifests):** A1 (3066 train rows), A2 (3739), A3 (4241). Each arm has `train`, `val`, `val_paraphrase`, `train_25`, `train_50` and a manifest under `data/training/arms/<ARM>/`. Per-arm bundles: `dist/colab_bundle_<ARM>.zip`. A4 is BLOCKED (refusal contract, entry 018).
- **Audit:** the arms pass the audit (per the coordinator; re-run before any run).
- **Remaining:** the Colab run (UNTESTED on GPU, follow entry 022); the abstention contract (blocked); the test split (once, at the end).
- **Verbalization quality (entry 021):** manual estimate, 30 percent drift or wrong on a 60-row sample (one reviewer; rough).
