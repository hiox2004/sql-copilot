# 033 - Test-spend ledger, re-freeze, dev failure breakdown, offline selective accuracy

**Date:** 2026-11-30  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none new (reads `eval/results/rag_b1_hybrid_ex3.json`, `consistency_s1.json`)

## Hypothesis
Bookkeeping plus two read-only analyses (roadmap Phase 0 steps 2, 4, 5 and Phase 2 step 9a).
Expected: a test-spend guard; per-item run fields that make retrieval signals measurable; a failure
breakdown that decides whether to build a fan-out lint; a first risk-coverage curve.

## Change
- `src/t2sql/core/test_ledger.py`: every test-split run appends to `eval/TEST_SPENDS.jsonl`; refused if
  `freeze_eval --check` fails or the same config hash was spent (`--force-respend` overrides, row marked
  forced). Wired into `run_baseline.py` (default split now `dev`), `run_model_matrix.py`, `run_rag_eval.py`.
  Config includes the served model file (`MODEL`) and `--limit`.
- `run_rag_eval.py` per item: `example_ids`, `example_scores`, `example_tables`, `retrieved_tables`,
  `result_rows` (first 50, JSON-safe), `gold_rows_n`. Scores are recomputed in the runner because
  `examples_v2` does not return them.
- **Re-freeze:** `eval/FROZEN.json` code hashes now also cover `scripts/run_rag_eval.py` and
  `src/t2sql/retrieval/examples_v2.py` (the best config runs through them). No golden file changed;
  dev 136 / test 78 unchanged.
- `src/t2sql/core/selective.py` (risk_coverage, auroc, best_threshold) + `scripts/audit/eval_selective.py`.

## Setup
Dev n=136, Qwen3-4B Q4_K_M, prompt v3, K=3 hybrid examples, no repair (the entry 028/029 runs). No model calls.

## Results
Failure breakdown (`docs/audit/15-dev-failure-breakdown.md`), 28 wrong, 11 of them with full agreement:

| Class | All wrong | Agreed-wrong |
|---|---|---|
| Shape / grain / calculation | 10 | 4 |
| Filter / time window | 9 | 5 |
| Schema linking (incl. wrong literal value) | 6 | 2 |
| Fan-out | 2 | 0 |
| Definition | 1 | 0 |

Selective accuracy (`docs/audit/16-selective-offline.md`):

| Signal | AUROC | At ~60% coverage: confident-but-wrong / all |
|---|---|---|
| 3-sample agreement (current trust rule) | 0.774 | 8.1% (11/136) at 80% coverage |
| agreement + SQL length tie-break | 0.821 | 4.4% (6/136) at 60.3%, selective acc. 92.7% |

## What failed
- Fan-out errors among agreed-wrong: 0, below the pre-set bar of 3. **Roadmap step 14 (fan-out lint) dropped.**
- 2 vs 3 samples could not be settled: saved samples have SQL text only, not rows.

## Learned / next
Agreement is a usable confidence signal, and a cheap tie-break (shorter SQL more trusted) appears to
reach the 5% target on dev. That threshold was chosen on dev with n=136, so it is a hypothesis until
the test split confirms it. Errors are mostly shape and filter mistakes, not definitions or fan-out,
so the next defences are value hints (wrong literals, existing flag, unmeasured) and a stored-rows
re-run to settle 2 vs 3 samples. Not shown: anything about real users or a second schema.
