# 16 - Selective answering, offline check on the dev split

Status: offline analysis only (2026-11-30). No model was run, no database was used.
Input: `eval/results/consistency_s1.json` (dev, n=136, prompt with RAG examples, greedy plus 3 samples at T=0.7).
Code: `src/t2sql/core/selective.py`, `tests/unit/test_selective.py` (11 tests),
`scripts/audit/eval_selective.py`.

## Why

A selective system answers only when a confidence score is high, and says "not sure" otherwise.
The risk to control is the confident-but-wrong rate: wrong answers that the system presents as
sure, counted over ALL questions (not only the confident ones). Target to check: confident-but-wrong
<= 5% at coverage >= 60%.

## Summary in plain words

- Today's rule (3-sample row agreement = 1.0, i.e. all four answers return the same rows) answers
  80% of dev questions (109 of 136). Of those, 90% are right. Wrong-and-confident = 11 of 136 = 8.1%.
  That misses the 5% target.
- Adding a tiny SQL-length tie-break to the agreement score (shorter SQL = more confident) gives a
  threshold that meets the target on dev: 82 confident questions (60.3% coverage), 6 of them wrong
  (4.4% of all questions), selective accuracy 92.7%. This was picked on dev, so it is optimistic.
  Its sample is small (6 wrong answers). Confirm on the test split before trusting it.
- Using only 2 samples cannot be judged yet. The saved file has no sample rows, so the 2-sample
  score has to be estimated from SQL text. On that estimate the 2-sample signal ranks answers
  worse than the 3-sample one (AUROC 0.68 vs 0.74 on the same proxy). The proxy is a lower bound,
  so the real 2-sample number is probably higher, but the data does not settle it.

## AUROC (score predicting a correct greedy answer, dev n=136, greedy correct 108)

| Signal | AUROC | Notes |
|---|---|---|
| a3: 3-sample row agreement (stored) | 0.774 | the existing consistency signal |
| a3_text: 3-sample SQL-text agreement | 0.739 | proxy; loses 0.035 vs a3 |
| b2_text: 2-sample SQL-text agreement (sample 1 only) | 0.683 | proxy, lower bound on row agreement |
| c: a3 + length tie-break (weight 0.01, shorter = higher) | 0.821 | tie-break only orders items inside one agreement level |
| len_only: negative SQL length | 0.731 | on its own, shorter SQL is more often right |

Agreement can only take 5 values with 4 answers (0, 0.25, 0.5, 0.75, 1.0), so a3 has few cut points.
That is why the tables below show the same row for several coverage targets.

## Risk-coverage at target coverages

Each row is the smallest-coverage threshold that reaches the target. "actual" is the coverage
really reached. conf_wrong = confident-and-wrong / all 136 questions.

**a3 (row agreement, 3 samples)**

| target | actual | n_conf | sel_acc | Wilson low | conf_wrong |
|---|---|---|---|---|---|
| 50% | 80.1% | 109 | 89.9% | 82.8% | 8.1% |
| 60% | 80.1% | 109 | 89.9% | 82.8% | 8.1% |
| 70% | 80.1% | 109 | 89.9% | 82.8% | 8.1% |
| 80% | 80.1% | 109 | 89.9% | 82.8% | 8.1% |
| 100% | 100% | 136 | 79.4% | 71.9% | 20.6% |

Target check: no threshold meets conf_wrong <= 5% at coverage >= 60%.

**c (a3 + length tie-break)**

| target | actual | n_conf | sel_acc | Wilson low | conf_wrong |
|---|---|---|---|---|---|
| 50% | 50.0% | 68 | 94.1% | 85.8% | 2.9% |
| 60% | 60.3% | 82 | 92.7% | 84.9% | 4.4% |
| 70% | 70.6% | 96 | 89.6% | 81.9% | 7.4% |
| 80% | 80.1% | 109 | 89.9% | 82.8% | 8.1% |
| 100% | 100% | 136 | 79.4% | 71.9% | 20.6% |

Target check: threshold 1.0074 gives coverage 60.3%, conf_wrong 4.4%, sel_acc 92.7%. Met on dev only.

**a3_text (3-sample SQL-text proxy)**

| target | actual | n_conf | sel_acc | Wilson low | conf_wrong |
|---|---|---|---|---|---|
| 50% | 58.1% | 79 | 87.3% | 78.2% | 7.4% |
| 60% | 79.4% | 108 | 86.1% | 78.3% | 11.0% |
| 80% | 96.3% | 131 | 82.4% | 75.0% | 16.9% |

Target check: not met.

**b2_text (2-sample SQL-text proxy)**

| target | actual | n_conf | sel_acc | Wilson low | conf_wrong |
|---|---|---|---|---|---|
| 50% | 55.9% | 76 | 88.2% | 79.0% | 6.6% |
| 60% | 96.3% | 131 | 82.4% | 75.0% | 16.9% |
| 100% | 100% | 136 | 79.4% | 71.9% | 20.6% |

Target check: not met. Coverage jumps from 56% to 96% because the 2-sample score has only 2 levels
(1/3 and 2/3). No cut point between them is usable.

**len_only (negative SQL length, reference)**

| target | actual | n_conf | sel_acc | conf_wrong |
|---|---|---|---|---|
| 50% | 50.0% | 68 | 91.2% | 4.4% |
| 60% | 60.3% | 82 | 90.2% | 5.9% |
| 80% | 80.1% | 109 | 84.4% | 12.5% |

Target check: not met (5.9% at 60% coverage, just over the line).

## Is 2 samples close enough to 3?

Not shown. The question cannot be answered from the saved file:

- The runner (`scripts/run_consistency_eval.py`) keeps sample SQL text but not sample rows. A real
  row-based 2-sample agreement needs either a stored-rows re-run, or the rows of sample 1 kept per item.
- On the SQL-text proxy, dropping from 3 samples to 2 costs 0.056 AUROC (0.739 to 0.683). The
  row-vs-text gap for 3 samples is 0.035, so the true 2-sample loss is probably smaller. That is an
  estimate, not a measurement.
- Saving: sampling cost goes from 3 extra answers per question to 2, so 4 to 3 answers in total
  per question (25% less of the consistency cost). On the 4B model at about 5 s per answer, a
  dev run saves about 11 minutes. Latency at serving time depends on whether samples run in parallel.

Verdict: keep 3 samples. A 2-sample run is worth doing only if its row-based AUROC is within about
0.02 of the 3-sample value (0.774) on dev.

## Caveats

- Dev only. The c threshold (1.0074) was picked on dev with n=136. The 82 confident items include
  6 wrong answers. The Wilson interval on their 92.7% accuracy is 84.9% to about 97%. Confirm it on
  the test split once, and do not tune on test.
- The tie-break weight (0.01) and the "shorter is more confident" direction were chosen before the
  run. The length-only AUROC (0.73) supports the direction on this set, but it is one set of 136.
- Agreement is coarse (4 answers gives 5 levels), so any threshold moves coverage in large steps.
- The text proxy is a lower bound for row agreement, so the proxy rows understate the signal.

## Next steps

1. Change the consistency runner to store sample rows (or the hash of rows) per item. Then compute
   the real 2-sample agreement offline from that file. Re-running needs the model server.
2. Confirm c on the test split (one spend, decided by the user).
3. If c holds, wire the rule into the API as "answer / not sure" and log coverage and wrong-and-confident
   counts in the results log.

Reproduce: `python scripts/audit/eval_selective.py` (venv active). Unit tests:
`pytest tests/unit/test_selective.py -q`.
