# 26 - Row agreement on prompt v4 (dev n=136): 2 vs 3 samples

Status: measured 2026-12-01. Dev split only, test split not touched.
Raw: `eval/results/consistency_v4_rows.json` (+ `.partial.jsonl`), log `eval/results/_consistency_v4_rows_run.log`.
Runner: `scripts/run_consistency_eval.py --label v4_rows --refusal-contract --max-tokens 200 --greedy-from eval/results/rag_b1_hybrid_ex3_v4.json --cool-every 20 --cool-seconds 120`.
Analysis: `scripts/audit/eval_selective.py`, tests `tests/unit/test_eval_selective.py`.

## What changed
- Runner: `--refusal-contract` (prompt v4, REFUSAL_OUTPUT_SCHEMA, parse with allow_refusal). Each sample stores status, SQL, first 50 rows, row count, and `matches_greedy` (full-result match, computed in the run). Statuses: ok, guard, exec, timeout, no_json, truncated (finish_reason length), refused. Summary block `sample_stats`.
- Greedy answers are the v4 greedy run (`rag_b1_hybrid_ex3_v4.json`, temperature 0), not regenerated.
- Samples: temperature 0.7, 3 per question, same K=3 hybrid store (`examples_b1.jsonl`).

## Results
| Item | Value |
|---|---|
| Greedy correct (v4) | 110/136 = 80.9% (same as entry 036) |
| Samples | 408; ok 314, exec 8, truncated 83, refused 3 |
| Sample failure rate | 91/408 = **22.3%** (83 of them truncated at 200 tokens) |
| Items with any failed sample | 41 of 136 |
| Sampling latency per question (3 samples) | mean 12.75 s (about 4.3 s per sample) |
| Stored-match recheck | 93 items with complete rows, 4 mismatches (JSON/Decimal round-trip, not yet diagnosed) |

### AUROC (score predicting a correct greedy answer)
| Signal | AUROC |
|---|---|
| a3: 3-sample row agreement | 0.797 |
| a2: 2-sample row agreement | 0.696 |
| a3_tie: a3 + length tie-break | 0.817 |
| a2_tie | 0.792 |
| len_only | 0.745 |

Paired bootstrap, a3 - a2: **+0.101** (95% CI +0.030 to +0.176).

### Risk-coverage (confident-but-wrong at coverage >= 60%)
| Signal | Coverage | Selective acc | Wilson low | Conf-wrong |
|---|---|---|---|---|
| a3, threshold 1.0 | 65.4% | 93.3% | 86.1% | 4.4% |
| a3_tie, threshold 0.7582 | 68.4% | 93.5% | 86.6% | 4.4% |
| a2, any threshold | 75.7% (only level) | 88.3% | 80.7% | 8.8% (target not met) |
| a2_tie, threshold 0.6739 | 65.4% | 93.3% | 86.1% | 4.4% |

Thresholds were chosen on dev (n=136); treat the 4.4% as optimistic.

## Verdict: 2 vs 3 samples
**Not OK by the rule** (2-sample is OK only if AUROC is within 0.02 of 3-sample). Gap is +0.10, CI excludes 0.02. **Keep 3 samples.**

## Caveat that limits this verdict
- 20% of samples were cut off at `max_tokens 200`. That inflates the failure rate and drags the 2-sample score down, because the 2-sample signal depends on one sample. The 2-vs-3 gap is therefore partly a truncation artifact, not a clean measurement.
- A fair 2-vs-3 test needs `--max-tokens 512` (the greedy default). That is a re-run of about 40 min on the GPU; not done here.
- The 4 recheck mismatches are unexplained; they do not change the verdict on these numbers.

## Learned / next
- Row agreement with 3 samples still gives the useful confident-but-wrong result (4.4% at 65% coverage, dev-chosen).
- Next: re-run samples at max_tokens 512 for a valid 2-vs-3 call; diagnose the 4 recheck mismatches; confirm the threshold on the test split once, before any claim.
