# 039 - Agreement re-measured on prompt v4, with stored result rows

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** `eval/results/consistency_v4_rows.json`

## Hypothesis
Roadmap step 9 + "re-measure agreement after v4": with result rows stored per sample we can (a) check
whether 2 samples are as good as 3 (cheaper), (b) re-measure confident-but-wrong on the v4 prompt.

## Change
New runner `scripts/run_consistency_eval.py` (prompt v4 flag, stores rows of every sample);
`scripts/audit/eval_selective.py` extended. No production change.

## Setup
Dev n=136, Qwen3-4B Q4_K_M, prompt v4, K=3 hybrid examples, greedy from `rag_b1_hybrid_ex3_v4.json`
(110/136 correct), 3 samples at T=0.7, sample `max_tokens` 200. One run. Thresholds chosen on dev.

## Results
| Signal | AUROC |
|---|---|
| 3-sample row agreement (a3) | 0.797 |
| 2-sample row agreement (a2) | 0.696 (gap 0.101, bootstrap CI 0.030 to 0.176) |

| Rule (dev-chosen) | Coverage | Confident-but-wrong / all | Selective acc. | Wilson low |
|---|---|---|---|---|
| a3 = 1.0 (all agree) | 65.4% | **4.4%** | 93.3% | 86.1% |
| a3 + SQL-length tie-break | 68.4% | 4.4% | 93.5% | 86.6% |

Sampling cost: mean 12.75 s per question for 3 samples (sequential).

## What failed
83 of 408 samples (22.3%) were cut off at `max_tokens` 200; a cut-off sample counts as a disagreement,
which hurts a2 more than a3. So "2 samples is not enough" is likely but not clean. 4 of 93 stored-match
rechecks disagree with the original scoring (unexplained, small).

## Learned / next
On v4, plain "all three agree" already meets the pre-set dev target (<= 5% confident-but-wrong at
>= 60% coverage), so the tie-break is optional. Keep 3 samples. Before shipping the agreement check:
re-run with `max_tokens` 512 (fair 2-vs-3), and measure serving (roadmap step 10), because 12.75 s
extra per question is above the 20 s "until trust is done" budget only when added to the ~6 s answer
on slow questions; to be measured, not assumed. Dev-chosen thresholds are hypotheses until Phase 3.
