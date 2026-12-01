# 051 - Phase 3 results: held-out sets spent once, trust rule R3 fails its pre-set target on every set

**Date:** 2026-12-02  **Commit:** 5ce283b + uncommitted (nothing committed)  **Raw results:** `eval/results/consistency_p3_test.json`, `eval/results/consistency_p3_hard.json`, `eval/results/consistency_p3_northwind.json`. Ledger: `eval/TEST_SPENDS.jsonl` (3 rows, one per set).

## Hypothesis
Pre-registered in entry 050 and frozen before any held-out run. Targets per set:
- Trust rule R3 (a3 = 1.0 and greedy SQL <= 257 characters, chosen on dev): **confident-but-wrong / all <= 5% at coverage >= 60%**.
- Greedy accuracy is reported with a Wilson 95% interval. No accuracy target was set (Step 4).
- Northwind (zero-shot, no example store) has no example store, so a miss there is expected. It is reported, not used to change anything.

The dev numbers that the rule was chosen on (entry 050): greedy 80.1% (109/136), R3 4.4% confident-but-wrong at 64.7% coverage.

## Setup
Entry 050 Step 2, unchanged: Qwen3-4B-Instruct-2507 Q4_K_M, prompt v4 with refusal contract and placeholder guard, K=3 hybrid examples from the production store (sha256 prefix `53fa5a7db16b`) for saas sets, greedy regenerated at temperature 0, 3 samples at T=0.7, `max_tokens` 512, sequential serving (`-np 1`, `CTX=4096`). Northwind: `--examples 0 --selector lexical`, database `northwind`, reference date 1998-05-07.

Each set was spent once, through one `run_consistency_eval.py` run. Scoring: `scripts/audit/eval_selective.py --run <file> --frozen-cut 257` (rerun on 2026-12-02, the numbers match the run summaries). The never-seen figures come from `scripts/audit/test_never_seen.py`, which filters the same test file to the 61 ids not in entry 032's file.

## Results

### Main table (frozen R3, cut 257 characters)
| Set | n | Greedy accuracy (Wilson 95%) | R3 coverage | R3 confident-but-wrong / all | R3 selective acc. (Wilson low) | Target | Result |
|---|---|---|---|---|---|---|---|
| Test, all | 78 | 78.2% (61/78), [67.8, 85.9] | 57.7% (45) | 5.1% (4) | 91.1% (79.3%) | conf-wrong <= 5% at cov >= 60% | **FAIL** |
| Test, never seen | 61 | 78.7% (48/61), [66.9, 87.1] | 55.7% (34) | 4.9% (3) | 91.2% (77.0%) | same | **FAIL** |
| Hard | 57 | 42.1% (24/57), [30.2, 55.0] | 21.1% (12) | 7.0% (4) | 66.7% (39.1%) | same | **FAIL** |
| Northwind, zero-shot | 50 | 72.0% (36/50), [58.3, 82.5] | 56.0% (28) | 10.0% (5) | 82.1% (64.4%) | none (informational) | **FAIL** |

### Status, refusals and timing
Greedy status counts are per item. Sample status counts are per sample (3 per item).

| Set | Greedy status | Greedy refused | Sample status | Sample refused | Sample failed | Items with any failed sample | Seconds per item p50 / p95 (greedy + 3 samples) |
|---|---|---|---|---|---|---|---|
| Test, all | ok 76, exec 1, guard 1 | 0 | ok 224, exec 7, guard 1, refused 2 (234) | 2 | 8 (3.4%) | 3 | 15.6 / 27.7 |
| Test, never seen | ok 59, exec 1, guard 1 | 0 | ok 175, exec 7, guard 1 (183) | 0 | 8 (4.4%) | not split | 15.5 / 27.7 |
| Hard | ok 49, exec 8 | 0 | ok 151, exec 20 (171) | 0 | 20 (11.7%) | 10 | 22.7 / 34.5 |
| Northwind | ok 46, exec 3, refused 1 | 1 | ok 135, exec 11, guard 1, refused 3 (150) | 3 | 12 (8.0%) | 6 | 14.3 / 21.6 |

Timing note: one test item (usage_25) recorded 12,370 s because the laptop slept during it. Its p50 and p95 are unaffected, so they are reported, but the mean is not (see Incidents).

### R1 comparison (NOT pre-registered; post hoc, information only)
R1 = a3 = 1.0 only, no length cut. It was dropped in entry 050 and was not a target. It is shown only to see what the length cut did on held-out data. Do not use it to pick a rule.

| Set | R1 coverage | R1 confident-but-wrong / all | R1 selective acc. |
|---|---|---|---|
| Test, all | 82.1% (64) | 7.7% (6) | 90.6% |
| Hard | 63.2% (36) | 28.1% (16) | 55.6% |
| Northwind | 84.0% (42) | 18.0% (9) | 78.6% |

On the test split, the length cut removed 19 agreed answers: 2 of them were wrong and 17 were right. On hard and Northwind, R1 is far worse than R3; the cut does not rescue them.

### Confident-but-wrong breakdown (R3, ids and status only)
Every confident-wrong answer on these three sets has status `ok`: the three samples returned the same full result, and that result is wrong. Templates are one per item in the hard and Northwind sets (`hard_a_t02` style, `nw_tNN`), so no template-level grouping is possible; the breakdown is by difficulty.

| Set | Difficulty (items, greedy correct, R3 coverage, R3 conf-wrong) | Confident-wrong ids (status) |
|---|---|---|
| Hard | hard (42, 14, 3, 1); medium (15, 10, 9, 3) | hard_a_02 (ok), hard_a_09 (ok), hard_a_10 (ok), hard_b_12 (ok) |
| Northwind | easy (12, 11, 11, 0); medium (25, 17, 14, 5); hard (13, 8, 3, 0) | nw_13, nw_19, nw_20, nw_23, nw_47 (all ok, all medium) |

Test split confident-wrong ids (R3, for completeness): xp2_support_csat_by_category_b (ok), xp2_sub_month_plan_changes_b (ok), sales_hr_01 (ok), sales_hr_21 (ok).

Hard set, R1 confident-wrong: 16 answers (hard difficulty 12, medium difficulty 4). R3 keeps 4 of them and removes 12. The 16 are the failure that the agreement signal does not catch.

## PASS / FAIL
- **Test, all (78): FAIL.** Confident-but-wrong 5.1% is above 5% by one answer (4 of 78), and coverage 57.7% is below 60%. The bar missed on both counts, narrowly.
- **Test, never seen (61): FAIL.** 4.9% passes the 5% bar, but coverage 55.7% is below 60%.
- **Hard (57): FAIL.** Coverage 21.1% and confident-but-wrong 7.0%, both bars missed.
- **Northwind (50): FAIL.** Coverage 56.0%, confident-but-wrong 10.0%. No target was set for this set, so it is a miss against the same bar, reported as such.

Each miss is written up as a miss. No threshold was moved after the result. The test split is spent (entry 050 Step 5 and the ledger): every future claim about it needs new held-out data.

## What it means
1. **Accuracy on the same schema generalises.** Dev greedy accuracy was 80.1%. On the test split it is 78.2% (Wilson 67.8 to 85.9), and 78.7% on the 61 never-seen items. The dev number was not a lucky tune.
2. **The agreement signal holds on the normal test split but collapses on hard questions.** On test, R3 is 91% selective at 58% coverage. On hard questions, R1 is 28% confident-but-wrong: the three samples agree on the same wrong answer. Agreement measures stability, not correctness; a model that is consistently wrong is not caught.
3. **Northwind zero-shot accuracy, 72%, is surprisingly close to the schema we tuned on, but confident-but-wrong doubles.** Compared with the test split (5.1%) it is about double, and against dev (4.4%) more than double. The 257-character cut and the agreement rule do not transfer to a new schema. The accuracy transfer is not the trust transfer.
4. **Dev-chosen thresholds were optimistic, as predicted in entry 050 Step 1.** The dev R3 point (4.4% at 64.7%) became 5.1% at 57.7% on test, and 7.0% at 21.1% on hard. The 257 cut was fitted on the same dev data that reported it, and the held-out sets did not share that fit.

## What this suggests next (hypotheses only)
No tuning on these sets. They are spent (see the last line of this section).
- **Hard-question failure classes** (for example, the shape and filter classes from entry 033) are the place to look. The work is to study them on NEW data, drawn after this entry and not from the hard set.
- **A Northwind example store.** Zero-shot is 72% with no examples; the dev store helped saas by about 16 points (entry 028). A store built from Northwind training data, not from `data/eval/northwind`, is the cheapest test of whether the gap is examples or schema.
- **A trust signal that is not just agreement.** Agreement fails when the model is consistently wrong. Candidates to measure on new data: a row-based sanity check (`check_result`), a second-model or verifier check, or an independent schema check of the answer. These are untested; none is a claim.

**Test sets are now spent.** The 78-item test split, the 57-item hard set and the 50-item Northwind set were each run once. Any future claim on them is invalid. Any future claim needs new held-out data, frozen before it is run, recorded in the ledger.

## Incidents
1. **First test attempt stopped by an agent.** The attempt was stopped by an agent that read sqlglot warnings as errors, before any item finished. No item was scored from it. The run was then resumed under the same ledger row with the same config hash (`ed78e993b407e5be`), so the ledger shows one spend.
2. **Laptop sleep.** The laptop slept from about 16:30 to 21:00 local time during the test run. The run continued afterwards. Item usage_25 recorded 12,370 s across the sleep. The p50 and p95 are unaffected; the mean is not reported.
3. **Cooling flags differ from the frozen command.** The brief for this entry reports cooling of 15 s per item and a 180 s pause every 5 items. Entry 050 Step 2 froze `--cool-every 20 --cool-seconds 120`. The run files do not record the cooling flags, and cooling is not part of the ledger config hash, so this cannot be checked from the files. Cooling affects timing, not the model outputs, and it does not change the frozen config. It is a deviation from the written command and is reported as one.
4. **GPU temperature.** Maximum GPU temperature about 66 C. Below the 80 C pause and 85 C stop limits of entry 041. No stop was needed.

## Honest notes
- n is small: 57 to 78 items per set. A Wilson interval for hard (30.2 to 55.0) and for test (67.8 to 85.9) is wide.
- The confident-wrong counts are 4, 3, 4 and 5 items. One item moves a rate by 1.3 to 2 points.
- Northwind is zero-shot and has a different reference date and profile. It is not a like-for-like comparison with saas.
- The hard and Northwind sets were drafted by models and reviewed by a model (entry 035), not by people. A gold error is possible; one was found and fixed before the freeze.
- Sample failures on hard (11.7%) are high. A failed sample counts as disagreement, so failures make a3 = 1.0 harder to reach. Part of the coverage gap on hard is failures, not only disagreement. Not separated here.
- No threshold, prompt, example or code was changed for any spend. Dev runs were not repeated for this entry.
