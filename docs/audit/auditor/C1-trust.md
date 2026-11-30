# C1: trust layer (offline, dev split)

Date: 2026-11-23. Scope: pure logic, no model calls, no GPU, no DB access. New files only.

## What was built

| file | role |
|---|---|
| `src/t2sql/validation/units_check.py` | `check_units`: money_in_cents, single_revenue_source, mrr_active_only |
| `src/t2sql/retrieval/ambiguity.py` | `detect_ambiguity`: one clarifying question for undefined vague words |
| `src/t2sql/core/trust.py` | `decide_state` and `TrustVerdict`: confident / check / none |
| `scripts/audit/eval_trust_offline.py` | offline evaluation on dev (reads saved result files only) |
| `tests/unit/test_units_check.py`, `test_ambiguity.py`, `test_trust.py` | 73 tests across the three modules (plus the control-char guard), all passing; ruff clean |

Rule for the state (also in the `trust.py` docstring): `none` if not answered; `check` if agreement is
not measured; `confident` only if agreement == 1.0 and there are no flags at all; otherwise `check`.
Hard flags (money_in_cents, single_revenue_source, mrr_active_only, hit_row_cap) are listed first in the
reasons. Soft flags also give `check`, as agreed. The hard/soft split therefore changes only the wording
of the reasons, not the state. Flag in review if a different rule was intended.

## Results (dev, n=136, greedy answer, Wilson 95%)

Greedy accuracy 79.4% [71.9, 85.4] (108 correct, 28 wrong).

Variant A: agreement only.

| state | n | accuracy |
|---|---|---|
| confident | 109 | 89.9% [82.8, 94.3] (98/109) |
| check | 27 | 37.0% [21.5, 55.8] (10/27) |
| none | 0 | n/a |

Variant B: agreement plus units and definition flags (final rules).

| state | n | accuracy |
|---|---|---|
| confident | 108 | 89.8% [82.7, 94.2] (97/108) |
| check | 28 | 39.3% [23.6, 57.6] (11/28) |
| none | 0 | n/a |

First pass, before the three guards below (kept for honesty): B gave confident 106 at 89.6% [82.4, 94.1]
and check 30 at 43.3% [27.4, 60.8]. Raw output: `C:/Users/hiox2/AppData/Local/Temp/claude/73919ba86daafaa3/8e9a02a5-3202-4cbb-b152-0c795fa658d8/scratchpad/trust_v1.txt`
and `.../trust_v2.txt`.

## Findings

1. **Agreement does the work.** Confident answers are right 90% of the time; check answers 37%. The
   separation comes from the sampling agreement, not from the new flags.
2. **The units and definition flags catch none of the 28 wrong answers.** In variant B, the flags
   raised on dev are on 2 items, both correct (`revenue_not_dollars` on commerce_05, which is a
   percentage question and a false alarm from the existing definition checker; `mrr_status_incomplete`
   on subscriptions_17). The 11 confident-but-wrong answers are not caught by any flag.
3. **The first pass produced false alarms on correct answers.** Five flags fired, all on correct answers:
   - money_in_cents on cents ratios and percentages (3 items): fixed by skipping cents-over-cents
     divisions and percentage questions.
   - single_revenue_source on a CASE split (commerce_05): fixed by counting only WHERE and JOIN keys.
   - mrr_active_only on "per active subscription" (subscriptions_17): fixed by skipping questions
     that name the active population.
4. **Honest caveat on the fixes.** The three guards were written after looking at these dev items, so
   the dev flag numbers are optimistic. The test split is unspent and was not used. Re-check the flags
   on the test split once, when it is spent.
5. **Golden item conflict.** subscriptions_17's golden SQL uses `status = 'active'` only for MRR. CLAUDE.md
   defines MRR as active plus past_due. The golden answer matches the model, so the eval counts it as
   correct while the definition says otherwise. This needs a decision by the user (fix the golden item,
   or narrow the definition for "per active subscription" questions).
6. **Ambiguity check is silent everywhere.** It fires on 0 of 136 dev questions and 0 of 214 golden
   questions. That means no false clarifications on the eval set, but it also means the eval cannot
   measure its recall. The golden questions are written with the definitions in mind, so they are not
   representative of real user wording. Test it on real phrasing before relying on it.
7. **Row-based sanity checks are not measured.** The saved results have no result rows, so
   empty_result, hit_row_cap and the others were not evaluated offline. They need a run that keeps rows.

## Limits of the rules

- units_check reads only SQL text. Scaling is recognised only as a literal /100 or *0.01 in the same
  projection. Output names come from the top-level SELECT when only SQL is available.
- single_revenue_source is silent when the question names exactly one of orders or invoices, and silent
  when the SQL uses neither key as a filter or join.
- mrr_active_only overlaps definition_check's mrr_status_incomplete on purpose, so each can be measured alone.
- ambiguity covers only the words listed in the module (recent, recently, best, good, bad, popular,
  important, high value, bare top). Any number or defined measure in the question resolves it.

## Next steps (suggested, not done)

- Decide the subscriptions_17 golden conflict (finding 5).
- Run the eval with row capture so the sanity flags can be measured.
- Test the ambiguity wording on paraphrased or real user questions.
- Spend the test split once to confirm the flag rules (finding 4).

Reproduce: `.venv\Scripts\python.exe scripts\audit\eval_trust_offline.py`
