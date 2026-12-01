# 15. Dev failure breakdown (rag_b1_hybrid_ex3)

Scope: the 28 wrong answers out of 136 dev items in `eval/results/rag_b1_hybrid_ex3.json` (79.4% execution accuracy). Each wrong answer is joined with `eval/results/consistency_s1.json` (3 sampled answers at temperature 0.7). "Agreed" = `agreement == 1.0` in that file, which gives 11 items, as expected. Taxonomy: `docs/audit/auditor/R-C-failure-taxonomy-and-defences.md`. Gold SQL: `data/eval/golden/*.yaml`. Helper: `scripts/audit/failure_breakdown.py` (dumps the wrong items as JSON; the classification below is manual).

Method: read question, gold SQL and predicted SQL for each item. Spot-checked the result rows of 7 items with `scripts/run_sql.py` (sales_hr_02, sales_hr_18, subscriptions_19, usage_02, usage_10, usage_17, plus the RAG output). Other categories are from reading the SQL and are not row-verified.

## Table of all 28 wrong items

Category is the primary cause. "Flags" lists secondary issues. Y/N = agreed.

| id | agreed | category | one-line cause | flags |
|---|---|---|---|---|
| commerce_25 | N | shape | Returns every recent order, not the largest order per customer (no `ROW_NUMBER` / rank-1 step) | filter-window `>=` vs `>` (minor) |
| commerce_26 | N | schema-linking | Uses `o.company_name` (missing column) and joins `invoices.subscription_id` to `organizations.id` | verify error |
| commerce_27 | Y | filter | Checks failed/succeeded payments per order, not per customer (gold: customer has a failed payment and no succeeded payment on any order) | UNSURE whether the question wording ("customers ... no successful payment on any of their orders") or the gold is the intended reading |
| xp_case_ticket_resolved_pct_b | N | shape | `COUNT(*) OVER ()` after GROUP BY gives share of all tickets, not per category | |
| xp_window_running_revenue_a | N | filter (time window) | Running total restricted to the current month only (lower bound = start of this month) | shape |
| xp_window_running_revenue_b | N | shape | Window `SUM OVER (ORDER BY month)` runs over raw payment rows, not monthly totals | no upper bound on `paid_at` (minor) |
| xp_window_orders_mom_lag_a | N | shape | `change_vs_prev_month` returns the previous month's count (LAG of count), not the difference | no UTC month |
| xp_window_orders_mom_lag_b | Y | shape | Same as above: LAG of count instead of `orders - LAG(orders)` | |
| sales_hr_02 | Y | filter (time window) | Win rate: upper bound `closed_at < ref` drops future-dated closes that gold keeps; result 23.88 vs gold 22.2 (run-checked) | precision 2 dp vs gold 1 dp; UNSURE which of the two causes the gap |
| sales_hr_05 | N | schema-linking | `l.lead_id` does not exist; uses `converted_org_id` and a LEFT JOIN from campaigns, not gold's status = converted | verify error |
| sales_hr_18 | Y | filter | `HAVING COUNT(*) >= 3` missing: reps with 1 and 2 wins returned (run-checked: rep 4 and rep 7 extra) | |
| sales_hr_19 | Y | shape | Month text built as `EXTRACT(MONTH) \|\| '-' \|\| '2026'`, giving `3-2026`, not `2026-03` | output format |
| sales_hr_24 | N | filter (time window) | `'2026-11-05 12:00:00+00' - INTERVAL` with the literal not cast to timestamptz: interval parse error | verify error; UNSURE category (a typing error that sits in the date window) |
| subscriptions_14 | Y | shape | Returns `tier` where gold returns `name` | UNSURE: possible golden-label dispute (both columns answer "which plans") |
| subscriptions_19 | Y | shape | Same rows as gold, but ties ordered differently (`ORDER BY count` only; gold adds `code`) | UNSURE: tie-break; scoring treats order as meaningful for "most first" items |
| subscriptions_22 | N | schema-linking | Drops the join to `subscriptions`, so it cannot group by plan tier; groups by `event_type` | |
| subscriptions_27 | N | shape | "Latest event" computed as `MAX(event_type)` (text order) with `MAX(occurred_at)` separately, not the row at the latest time | UNSURE: logic error, could be read as definition |
| subscriptions_28 | N | schema-linking | Joins `plans.id = subscriptions.plan_tier` (integer vs text): operator error | verify error |
| support_19 | N | shape | Output has no `category` column (AVG and rounding not shaped per category row as asked) | |
| support_24 | Y | filter (time window) | Uses `status = 'resolved'` and `created_at` in October; gold uses `resolved_at` in October | definition of "resolved" |
| support_26 | N | definition | "First agent reply" not computed (no MIN over agent comments); end time capped at resolved_at / 1 day | fan-out weighting: LEFT JOIN to comments makes AVG weight tickets by comment count (UNSURE as fan-out) |
| usage_02 | Y | schema-linking | Filter value `'United States'`; stored code is `'US'` (run-checked: 0 vs 23 rows) | value-level, not column-level |
| usage_08 | N | filter | No `event_count > 0` predicate, and INNER JOIN to features drops features with zero usage that gold keeps (CROSS JOIN) | |
| usage_10 | Y | schema-linking | Counts distinct orgs from `support_tickets` instead of `organizations` (wrong table) | |
| usage_17 | Y | filter (time window) | 8 days returned (Oct 29 to Nov 5), gold 7 days (Oct 30 to Nov 5) (run-checked) | |
| usage_27 | N | fan-out (UNSURE) | Anti-join done as `LEFT JOIN users (admin) LEFT JOIN login_events ... WHERE le.user_id IS NULL`: an org with two admins, one of whom logged in, still passes via the other admin's row | UNSURE: row-multiplication via a one-to-many join; not an inflated sum |
| usage_29 | N | filter (time window) | No lookback day, so the first day has no LAG value; end bound `'2026-11-04'` cuts the day | UTC vs `::date` |
| usage_30 | N | fan-out | `COUNT(fu.feature_id)` counts daily feature rows, not distinct features; join to subscriptions multiplies rows; no `event_count > 0` | |

## Counts

Category counts (primary cause). Total must be 28.

| category | all wrong | agreed-wrong (Y) |
|---|---|---|
| shape (grain, calc, format, columns, ordering) | 10 | 4 |
| filter / time window | 9 (6 time window, 3 other filter) | 5 (3 time window, 2 other filter) |
| schema-linking | 6 | 2 |
| definition | 1 | 0 |
| fan-out (inflated aggregate or row multiplication by a one-to-many join) | 2 (usage_30, usage_27 UNSURE) | 0 |
| units (cents vs dollars) | 0 | 0 |
| golden-label dispute | 0 primary (subscriptions_14 UNSURE secondary) | 0 |

Sum check: all wrong 10+9+6+1+2 = 28; agreed-wrong 4+5+2+0+0 = 11.

Items with a secondary "UNSURE" note: sales_hr_02, subscriptions_14, subscriptions_19, subscriptions_27, sales_hr_24, usage_27, support_26.

## Fan-out decision rule

Fan-out among agreed-wrong items: **0** (usage_27 is UNSURE and is not agreed; usage_30 is not agreed). Rule: build the fan-out lint only if >= 3. **Not met. Do not build the fan-out lint.** Even counting every UNSURE fan-out candidate across all wrong answers, there are only 2 to 3 items.

## Top 3 failure classes and suggested defences

1. **Shape / grain / calculation (10 wrong, 4 agreed).** Mostly window functions and ranking misused: no per-group rank step, a window over raw rows instead of monthly totals, LAG of a count used as a difference, `COUNT(*) OVER ()` after GROUP BY, output columns missing. Defence: a shape check in verify that compares output column names with the nouns in the question, and a lint that flags window functions whose input is not grouped (or LAG without a subtraction). Add few-shot examples for per-group top-1 and month-over-month, using the dictionary's metric SQL where one exists.

2. **Filter and time window (9 wrong, 5 agreed).** Missing predicates (`HAVING` threshold, `event_count > 0`, the lookback day), wrong time column (`created_at` vs `resolved_at`), off-by-one windows (7 vs 8 days), and a missing upper bound. Defence: window templates from the dictionary (one shared `{today}` window form, not free-form date arithmetic), a time-literal check (all literals cast to timestamptz, row count reported in `assumptions`), and echo the resolved window back in `assumptions` so the user can see it.

3. **Schema-linking (6 wrong, 2 agreed).** Non-existent columns, wrong table for a count, a missing join to the dimension that carries the group key, an integer-vs-text join, and a wrong categorical value ('United States' vs 'US'). Defence: verify step checks each categorical literal against the sampled distinct values in the dictionary, and a join-type check against the FK graph (reject joins between columns of different types). The `usage_02` case is the cheapest to fix: a value list for `organizations.country` in the dictionary.

## Golden-label notes

- Only 1 dispute is plausible (subscriptions_14: "which plans" with `name` or `tier`). Marked UNSURE, not counted as a primary category.
- sales_hr_02 precision (1 dp in gold, 2 dp in prediction) makes the value differ, but the 22.2 vs 23.88 gap is larger than rounding, so the cause is the filter. UNSURE.
