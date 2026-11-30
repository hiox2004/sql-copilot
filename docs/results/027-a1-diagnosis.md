# 027 - Why A1 is worse than the base: first diagnosis (2026-11-11)

Follow-up to entry 026 (A1 51.5% vs base 67.6/69.1% on dev n=136). All numbers MEASURED on files we already had,
plus one new model run. No training was done. Test split untouched.

## 1. Retrieval / context shift is NOT the cause
A1 Q4_K_M, dev, oracle tables (only the gold tables in the context) vs retrieved tables: 52.2% vs 51.5%
(5 items lost, 6 gained, net +1, McNemar p=1.0). Prompt size 1,058 vs 1,367 tokens. So giving the tuned model perfect
tables does not help it; the train/serve context difference is not what hurts.
Bookkeeping: the oracle file came from run_baseline.py directly, without the matrix's provenance annotation, so
compare_runs prints a "different code" warning. `freeze_eval.py --check` printed OK before and after, and no code changed.

## 2. The tuned model copied the generator's style (A1 dev outputs vs base vs training SQL)
| pattern | base | A1 | training SQL |
|---|---|---|---|
| alias "AS n" | 0% | 41% | 69% |
| ORDER BY n | 0% | 24% | 17% |
| IS NOT NULL | 10% | 30% | 28% |
| DISTINCT | 17% | 8% | 12% |

## 3. The training data is mostly single-table, dev is not
Training SQL (A1 train.jsonl, 3,066 rows, 1,599 distinct SQL, 571 templates): any JOIN 13%, 2+ JOINs 6%.
Dev golden SQL: any JOIN 35%, 2+ JOINs 10%.
A1 vs base by joins in the golden SQL (dev pass 1):
| golden SQL | n | base | A1 |
|---|---|---|---|
| no join | 89 | 72% | 63% |
| 1 join | 33 | 64% | 33% |
| 2+ joins | 14 | 50% | 21% |
Most of the loss is on joins (but there are losses without joins too: -9 points).

## 4. Similarity to training does not explain it cleanly
Word-overlap Jaccard of each dev question with its nearest training question: A1 is below base in every bucket
(sim <0.3: 40% vs 56%; 0.3-0.4: 48% vs 69%; 0.4-0.5: 77% vs 82%; >=0.5: 73% vs 91%, n=11). Crude measure.

## Conclusions and what is still open
- Supported: the fine-tune narrowed the model toward simple single-table queries in the generator's style and hurt
  joins most. A data fix is plausible: more join and multi-table training SQL, fewer easy single-table rows.
- Ruled out as a main cause: retrieval/context shift (section 1).
- NOT yet tested: quantization (Q8_0), learning rate and epochs, and label noise (one sampled row asks about
  "chargebacks" but uses the refunds table; earlier round-trip check found about 12% drift suspects, n=40).
- Next candidates: A2/A3 (check their join share first), a join-heavy data rebuild, lower LR / fewer epochs with
  retention changed to keep all checkpoints, Q8_0 on dev.

## Correction (2026-11-11; MEASURED)
Section "Conclusions": the hypothesis "val loss rows share templates with training" is wrong; val.jsonl is template-
and SQL-disjoint from train (0/71, 0/357). Train and val both come from the same generator, golden dev does not, so
validation loss cannot predict dev accuracy. Checkpoint selection must use a dev-like execution metric.
