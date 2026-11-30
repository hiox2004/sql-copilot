# 031 - Hand-written verified examples added to the example store (dev and probes)

**Date:** 2026-11-24  **Commit:** 59d7172 + uncommitted work  **Raw results:** `eval/results/hand_hybrid_ex3_retrieved.json`; probes: `docs/audit/manual/api_answers_2026-11-24_hand_store.json`. Invalid first attempt kept for the record: `eval/results/INVALID_hand_hybrid_ex3_mode_all.json`.

## Hypothesis
98 hand-written, execution-verified examples aimed at the failures we saw (definitions, windows, negation, time and ties) should help questions of those types, and should not hurt dev.

## Change
Store = `examples_b1.jsonl` (2,398 rows) plus `examples_hand.jsonl` (98 rows; 2 of 100 drafts dropped as weak, filtered against the 11 manual probes). Same selector (hybrid), K=3, same model and prompt v3.

## Setup
`python scripts/run_rag_eval.py --mode retrieved --store data/training/examples_b1_hand.jsonl --selector hybrid --examples 3 --split dev`. Baseline for comparison: entry 028 hybrid run (79.4%).

## Results
| Metric | Before (028) | After |
|---|---|---|
| Dev execution accuracy | 79.4% (108/136) | 78.7% (107/136) |
| Net items / bootstrap 95% CI of the difference | | -1 item; [-5.1, +3.7] points; verdict noise |
| JSON valid | 100% | 100% |
| p50 / p95 latency | 5.2 s / 7.9 s | 5.6 s / 8.5 s |
| Manual probes (11 hard, live API, one run) | 1 pass, 2 partial, 8 fail | 3 pass, 2 partial, 6 fail (see 001-manual-cases.md) |

## What failed
- **A mistake of mine, invalidated:** the first run omitted `--mode retrieved`, and `run_rag_eval.py` defaults to `all`, which put all 36 tables in the prompt (average 3,735 tokens against 1,603), so 9 replies were cut off (JSON failures) and accuracy read 67.6%. That run is marked INVALID and says nothing about the examples.
- Probes still failing: C1 (SQL error), C2 (literal backslash-n in the SQL), C4 (invented status value), C7 (invoices only, cents in the change column), C9 (active-only MRR), C11 (ignored the enterprise definition).

## Learned / next
The hand examples do not change the dev score (-1 item, noise), which is plausible because dev has few of the targeted failure types. On the probes, which were built around those types, 3 of 11 pass against 1 of 11, but that is one run on 11 questions and the pipeline code also changed, so it is a signal, not a result. Not shown: that the gain is real, or how much of it comes from the examples. Next: fix the literal backslash-n parse failure (C2), measure probes with more samples, and test the semantic-views profile.
