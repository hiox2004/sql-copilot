# Audit 13: failures of the retrieved-examples run (R3, read-only)

Scope: the 32 failing items of `eval/results/base_ex3_dev.json` (base Qwen3-4B, prompt v3, 3 retrieved
examples, dev n=136, 76.5% = 104/136). No model server, no GPU, no edits to `eval/results/`.
Tool: `scripts/audit/rag_failure_analysis.py` (`--evidence`, `--stats`, `--broke-examples`). It re-runs
each golden SQL and each failing model SQL through `guard_sql` then `run_guarded` and compares rows with
`results_match`. Its recomputed pass/fail agrees with the recorded stage on every item.

Labels: **MEASURED** = executed or counted; **READING** = the root cause I read off the golden and model
SQL and the row difference (one judgement per item, all in `LABELS` in the script); **GUESS** = estimate.

## 1. Failure classes (READING, 32 items)

| Class | n | Share | Items |
|---|---|---|---|
| wrong_aggregate | 7 | 22% | subscriptions_27, support_08, support_26, xp2_sub_net_mrr_change_events_a, xp_case_enterprise_mrr_pct_b, xp_window_orders_mom_lag_a/_b |
| output_shape | 5 | 16% | commerce_25, sales_hr_19, subscriptions_14, xp_window_running_revenue_a/_b |
| wrong_time_window | 4 | 12% | subscriptions_30, support_13, usage_29, xp2_sub_revenue_this_month_a |
| wrong_filter_value | 4 | 12% | sales_hr_18, support_24, usage_02, usage_06 |
| invented_column | 4 | 12% | commerce_17, commerce_27, support_21, usage_08 |
| wrong_join | 3 | 9% | subscriptions_28, support_14, usage_10 |
| definition_missed | 2 | 6% | subscriptions_03 (MRR), usage_11 (not revoked) |
| golden_defect | 2 | 6% | commerce_26, subscriptions_19 (tie order, see 3) |
| tie_order_limit | 1 | 3% | xp2_support_team_agent_reply_tickets_b (ORDER BY missing) |
| other | 0 | 0% | |

Breakdown by cheapest fix (COMPUTED from the labels): prompt wording 15, dictionary/metric hint 5,
repair loop 5, example selection 4, value hint 1, not fixable (golden) 2.

Stage split of the 32: 27 wrong rows, 4 verify (SQL error), 1 guard (usage_08; the recorded stage is guard,
but the re-run passes the guard and fails in the database with a correlated-subquery error).

## 2. Comparison with runs without examples (MEASURED)

| Run | Correct | Notes |
|---|---|---|
| base, no examples, dev1 | 92/136 (67.6%) | matrix_qwen3-4b_dev1 |
| base, no examples, dev2 | 94/136 (69.1%) | matrix_qwen3-4b_dev2 |
| base + 3 examples | 104/136 (76.5%) | base_ex3_dev |

- Examples fixed 19 and broke 7 against dev1 (net +12, matches 92 to 104). Against dev2: fixed 17, broke 7 (net +10).
- 25 of the 32 current failures also fail without examples (dev1). They are the shared hard core, and
  examples did not touch them.
- The 7 broken items are: subscriptions_03, subscriptions_30, support_14, usage_06, usage_11,
  xp2_sub_revenue_this_month_a, xp_case_enterprise_mrr_pct_b.
- Fine-tuned A1 (matrix_A1-q4km_dev1) passes 13 of the 32 current failures (MEASURED, one run, not compared at n=136 level).

### Were the examples misleading? (MEASURED shown examples rebuilt with `examples_for_eval` + `top_examples`, k=3)

| Broken item | Shown examples | Verdict |
|---|---|---|
| subscriptions_03 | "Total MRR per plan tier": `SUM(mrr_cents/100) ... WHERE plan_tier IS NOT NULL`, no status filter | **Misleading**: teaches the exact definition violation the model made |
| subscriptions_30 | "Churned per tier": `WHERE status='canceled' AND canceled_at in window` | **Misleading**: teaches the window in WHERE; the model did the same and got 100% |
| support_14 | three examples all join tickets to agents | **Misleading**: the model copied an unneeded agent join that drops unassigned tickets |
| xp_case_enterprise_mrr_pct_b | "share per tier": `SUM(COUNT(*)) OVER ()` | **Misleading**: mixed window over aggregate with plain SUM; SQL error |
| usage_06 | "read date in last 30 days" filters; FILTER percentages | Partly misleading: a filter on the measure column |
| usage_11 | "status <> 'active'", "is_active = FALSE" | Weakly misleading: teaches a flag, not `revoked_at` |
| xp2_sub_revenue_this_month_a | three unrelated share queries | Not misleading, just noise. The `<` at the pinned instant is the model's own choice |

So 4 of 7 breaks are examples that carry the mistake, and 3 are noise or a weak pattern.

**Root cause in the store (MEASURED):** the training file has 47 queries over `subscriptions` with `mrr_cents`.
31 of them have no status predicate, so they encode the MRR definition the business rules forbid
(`data/training/train.jsonl`). READING: the example retriever ranks by question words, so "monthly recurring revenue" pulls
these rows in. This also feeds the A1 fine-tune (same rows).

## 3. Golden defects (READING, cap on the score)

- **commerce_26**: tie at 149 on overdue total; golden breaks ties by name (`ORDER BY overdue DESC, org.name`),
  question says nothing about ties, `order_matters: true`. Model order is equally valid.
- **subscriptions_19**: tie at 2 redemptions; golden breaks by code (`ORDER BY redemptions DESC, c.code`), question silent.
- Ceiling from these two: (104 + 2) / 136 = **77.9%** if they are scored as intended (MEASURED count, COMPUTED share).
- Boundary sensitivity (not counted as defects): 17 csat surveys and 9 succeeded payments sit exactly at the pinned
  instant (MEASURED). support_13 ("since Oct 1", golden `<=` pinned) and xp2_sub_revenue ("through the pinned time",
  golden `<=`) depend on that boundary. If the team rules the seed's rows at REF_NOW out of scope, the ceiling
  moves to about 79.4% (GUESS on the rule, MEASURED on the counts).
- Audit 04 flags are present in this set but do not explain the misses: support_26's window has no effect, so the
  error is the wrong definition (average over all agent comments, not the first reply). xp_window_orders_mom_lag_a/_b
  name the method ("LAG") in the question, so they test instruction-following more than reasoning.

## 4. Per-item evidence (short)

Full text: `python scripts/audit/rag_failure_analysis.py --evidence`. Key row differences:

- Value scale: xp_window_running_revenue_a/_b return 325300.00 where golden gives 3253.00 (cents, no /100).
- Extra columns: commerce_25 (4 cols), subscriptions_14 (3 cols), golden has 3 and 2.
- Formats: sales_hr_19 "1-2026" vs "2026-01".
- Wrong join path: subscriptions_28 joins invoices.subscription_id to plans.id.
- Spurious filter: usage_06 `WHERE read_at IS NOT NULL OR read_at <= now` made every read percent 100.
- Count off by join: support_14 890 vs 900, usage_10 22 vs 23.
- Window misuse: xp_window_orders_mom_lag_a/_b return the previous month's count instead of the difference, and
  the `_b` item drops the stated default 0 for the first month.

## 5. Five highest-value fixes (ordered)

1. **Clean the example store and the training rows** (MEASURED: 7 breaks, 4 with misleading examples; 31/47
   subscription-MRR rows lack a status predicate). Rewrite or drop rows that break a business definition or teach
   the window-in-WHERE and agent-join patterns. Expected: most of the 7 breaks recover, so the net gain grows
   from +12 toward about +19 (GUESS, to be measured). Cheapest class: example selection plus data.
2. **Output contract in the prompt** (7 items: output_shape 5, extra column and missing ORDER BY). Rules: money in
   dollars (divide cents by 100), return only the requested columns with the requested names and formats, add
   ORDER BY whenever the question says "ordered/sorted/most first". Prompt wording only, cheap to test.
3. **Dictionary and value hints for definitions** (6 items: subscriptions_03 MRR statuses, usage_11 "not revoked",
   subscriptions_28 FK path, usage_02 'US' vs 'United States', xp_window_running_revenue_a/_b dollars). These are
   not verified whether the dictionary already states these rules and whether `render_context` shows them for
   these questions (NOT VERIFIED; check before writing the hint).
4. **Aggregate and window patterns** (11 items: wrong_aggregate 7, wrong_time_window 4): one-latest-per-group with
   ROW_NUMBER, LAG difference with default 0, percent computed once, window bounds applied to the population not the
   numerator. Add one or two verified examples per pattern (from the golden template split only if they are train
   templates), and a prompt line on "window filters the population, not the ratio".
5. **Repair loop for SQL errors only** (5 items: invented_column 4, the xp_case SQL error). Measured: 1 retry gave
   +4.2 points at n=96 (CLAUDE.md), but costs about 7 s per retry, so run it only when verify fails, never on
   wrong rows. Golden fix for the 2 tie items (add a tie rule to the question or drop `order_matters`) should go
   first as a free correction to the measurement; it is not a model fix.

## 6. Not verified / limits

- Classification is one reader's judgement per item (READING). Mixed items (e.g. commerce_27, support_24) have two
  causes; the table lists the primary one.
- support_24 (status filter vs resolved_at) is arguable; I did not mark it as a golden defect.
- Runs are single-seed; the 19/7 example effect is measured on this one run with the 136-item dev set.
- No test-split numbers were used or touched.
