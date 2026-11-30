# 029 - Self-consistency as a "can I trust this answer" signal (dev)

**Date:** 2026-11-23  **Commit:** 59d7172 + uncommitted work  **Raw results:** `eval/results/consistency_s1.json` (+ `.partial.jsonl`), log `eval/results/_consistency_s1_run.log`

## Hypothesis
Cheap signals (entry W1 sanity checks, W2 definition checks, W3 retrieval signals; notes in `docs/audit/auditor/`) do not separate right from wrong answers, because most wrong answers are quiet semantic mistakes (audit 13). If the model gives several different answers to the same question, it is probably unsure. Agreement between samples should then predict correctness. Thresholds (agreement == 1.0, >= 0.67, >= 0.5) were written into the script before the run (W5 design note).

## Change
New, no frozen file touched: `scripts/run_consistency_eval.py`, `src/t2sql/core/consistency.py` (26 unit tests). Greedy answers come from the existing run `rag_b1_hybrid_ex3.json` (hybrid selector, K=3). For each dev item 3 extra samples at temperature 0.7 through the same prompt builder, store and selector, each run through guard_sql and run_guarded and compared with `results_match`. Samples that fail to run count as disagreeing.

## Setup
Qwen3-4B-Instruct-2507 Q4_K_M, prompt v3 with 3 examples, dev n=136, one pass (samples are not seeded, so not reproducible; the raw samples are kept). About 20 s per question for 3 samples, 2-minute cooling pause every 20 questions. GPU stopped afterwards.

## Results
| Metric | Value |
|---|---|
| Greedy accuracy (same as entry 028 hybrid) | 108/136 = 79.4% (CI 71.9 to 85.4) |
| AUC of agreement for predicting correct | 0.77 (CI 0.69 to 0.86) |
| All 4 answers agree: coverage, accuracy | 109/136 = 80.2% of questions, **89.9% correct** (CI 82.8 to 94.3) |
| Agreement >= 0.67 | 88.2% coverage, 87.5% correct (CI 80.4 to 92.3) |
| Agreement >= 0.5 | 92.6% coverage, 84.9% correct (CI 77.7 to 90.1) |
| Majority vote vs greedy | 110 vs 108 correct, +2 items, McNemar p = 0.5 (not significant) |

Derived (COMPUTED from the table): the 27 questions without full agreement are only about 37% correct (10 of 27), and 11 of the 109 unanimous answers are still wrong.

## What failed
- Wrong answers that all samples repeat (11 of 109 unanimous) are systematic misreadings. Agreement cannot catch them, so "confident" is still not "right".
- Agreement is better than the earlier cheap signals (best was AUC about 0.70, SQL length), but it is not strong.

## Learned / next
Flagging questions where the model disagrees with itself lifts accuracy from 79.4% to about 90% on the 80% of questions it keeps, and routes the other 20% (about 37% correct) to "check this". That is a real defensive gain, but it does not reach the 95% bar we wanted for "confident". Majority vote does not improve answers. NOT proven: dev only, one pass, n=136 (interval about 8 points wide); the cost is about 4 generations per question (about 20 s sequentially here, p95 target is 10 s); running the 3 samples in parallel on the server's 4 slots was not measured; the API path (with its own example selection) was not measured; the test split is unspent. Next: record example similarity and table overlap in run files (W3 gap), try 2 samples instead of 3, and measure parallel sampling latency.
