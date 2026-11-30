# 08 - Training plan v2 (after the A1 regression), 2026-11-11

Goal: no regrets after the next fine-tune. Everything below is either MEASURED (with the file it came from)
or marked as a plan/hypothesis. Evidence files: `docs/audit/01..07`, results entries 026 and 027.

## 1. What went wrong with A1 (evidence)
| # | Finding | Source |
|---|---|---|
| 1 | A1 dev accuracy 51.5% vs base 67.6/69.1% (net -22/-24, p<0.004) | entry 026 |
| 2 | Train SQL has joins in 12% of rows, golden dev/test 33-35%; A1 loses most on joins (1 join 64%->33%, 2+ 50%->21%) | 01, entry 027 |
| 3 | A1 copied generator style: `AS n` 0%->41% (train 69%), DISTINCT 17%->8% | entry 027 |
| 4 | 21% of LLM-written paraphrase rows are not clean (42/200, two independent readers); template rows 0/200 | 02a-02d |
| 5 | 50 questions have SQL that contradicts our metric definitions, all produced by the paraphraser | 07 |
| 6 | 2-2.3 rows per distinct SQL in training vs 1.2 in golden (memorisation pressure) | 01 |
| 7 | val.jsonl is template-disjoint but comes from the SAME generator, so val loss (0.0049) said nothing about dev | 03, 06 |
| 8 | Not the cause: context shift (oracle 52.2% vs retrieved 51.5%) | entry 027 |
| 9 | Not yet tested: Q8_0 vs Q4_K_M, lower LR, epochs | open |

New bar: base + 3 retrieved examples reaches 76.5% on dev (net +12/+10 vs base; still +13/+11 with the 7 twin items removed).
A fine-tune must beat THAT, not 68%. Stop rule at the end of this document.

## 2. Data build (arm "B1"; plan, nothing built yet)
Rules, each with a numeric gate checked by a script before any Colab time:
1. Joins: 33-37% of rows have a join, 8-12% have 2+ joins; single-table no-join <= 55% (01-shape.md mix).
2. Duplication: <= 2 rows per distinct SQL (after schema-shuffle, count by normalised SQL); <= 25 rows per single-table template.
3. Definitions: `scripts/audit/definition_audit.py` reports 0 conflicts on the new arm (fix the paraphrase gate in verbalize.py, drop or fix rows).
4. Paraphrase noise: gates for value literals (must appear in the dictionary and the question), "last N" windows, negation NULL wording
   (rewrite or drop negation paraphrases), formal style down-weighted. Acceptance: two fresh independent 100-row readings, >= 95% ok.
5. Style: no alias or idiom (`AS n`, `ORDER BY n DESC`, `IS NOT NULL`) in more than 25% of SQL rows; vary aliases and output names.
6. Twins: drop train/val rows that are SQL twins (difflib > 0.9) of any golden item (13 items, about 54 rows); drop the 4 commerce_04 val twins.
7. Question style: compare golden vs training questions (length, imperative, "return one column named ...", rounding asks) and
   add the missing styles to the paraphrase prompt. (Audit first; not yet measured.)
8. Optional second arm "B2": add up to 25% execution-verified base-model answers (self-distillation) so the base's own SQL style stays.
   Cost: local GPU hours (about 2 h for 600 questions x 2 samples, estimate). Only if B1 still loses.
9. Golden defects (04-golden.md) are fixed AFTER this cycle in one re-freeze; do not edit golden now.

## 3. Signals during training (so we do not rely on a misleading val loss)
- Keep: val loss (generator-style) AND a new `val_devlike` loss = teacher-forced loss on the dev golden answers formatted like training rows
  (dev only, never in train; measures style fit to hand-written SQL). Log both every 25 steps.
- Keep ALL checkpoints (keep=0), at most 3 are exported to GGUF and scored on dev (about 1 h each on Colab + PC).
- Selection by dev execution accuracy of the exported checkpoints, not by val loss. Test split is spent once, at the very end.
- Fix resume hazards from 06: RUN_ID must include dropout, weight decay and data hash; best.json must record its metric.

## 4. Training runs (Colab free tier, about 4-5 h per full run, estimate from the smoke pace)
R1: B1, LR 1e-4, r=16, dropout 0.1, wd 0.01, 1 epoch first (then continue to 2 only if devlike loss still improves).
R2: B1, LR 5e-5 (only if R1 under-fits or still regresses).
R3: B2 or A-style variation, only after R1/R2 results. R4: repeat the best with another seed for noise.
Also evaluate Q8_0 of the best, to separate quantization from training. And evaluate tuned + 3 examples (the two may combine).

## 5. Scenario table
| Scenario | Prevention / detection |
|---|---|
| Distribution mismatch again (generator vs golden) | val_devlike loss, join/style gates, dev execution before any claim |
| Noisy or wrong labels | paraphrase gates, fresh two-reader audit >= 95% |
| Contradicts our definitions | definition audit = 0 as a hard gate |
| Style imprint | idiom cap 25%, alias variety |
| Memorisation | <=2 rows per SQL, per-template cap, 1 epoch, low LR |
| Quantization damage | evaluate Q8_0 too |
| Merge or GGUF bug | smoke prompts through the GGUF vs the base; compare to Q8_0 |
| Eval noise | two passes, paired McNemar and bootstrap; need net >= +6 with p<0.05 |
| Leakage to golden | leak audit clean (twins removed); few-shot store checked; test spent once |
| Colab disconnect / quota | all checkpoints on Drive, resume tested once for real (it worked at step 300) |
| Forgetting general SQL ability | dev score per checkpoint; adapter-scale test (0.5/0.7) as a cheap rescue |
| Wrong numbers in our own docs | every claim marked MEASURED or not, corrections appended (e.g. the val-template claim) |
| Heat / laptop load | at most one GPU job at a time, announced; agents are CPU-only and light |

## 6. Pre-flight checklist (all must be green before uploading a bundle)
join share 33-37%; <=2 rows/SQL; definition conflicts 0; paraphrase re-audit >= 95%; idiom cap met; golden twins 0;
`python -m training.data_gen.audit` exit 0; leak audit clean; manifest and bundle sha recorded; val_devlike present; tests and ruff pass.

## 7. Stop rule
Adopt a tuned model only if, on dev, it beats base + 3 examples by net >= +6 items with p < 0.05 AND the bootstrap interval excludes 0,
confirmed on a second pass. Otherwise stop fine-tuning and ship base + retrieved examples (+ repair if latency allows).
Then spend the test split once, for the chosen configuration.
