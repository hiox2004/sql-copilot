# Audit 01: SQL shape, training arms vs golden dev/test

Question: how does the SHAPE of our training SQL differ from the golden SQL it is meant to prepare the model for?
Scope: read-only. No model server, no DB writes. Script: `scripts/audit/shape_audit.py` (sqlglot 30.29.0, dialect `postgres`).

Labels: **MEASURED** = counted by the script from the files. **COMPUTED** = arithmetic on MEASURED numbers, with the rule stated.

Data: `data/training/arms/{A1,A2,A3}/train.jsonl` (assistant JSON `sql`, `meta`), golden from `load_all_golden` split with `split_of(template)` (dev 136 items, test 78 items). All 3 arms and all golden SQL parsed with 0 failures.

Important caveats:
- Golden n is small (136 / 78). One item = 0.7 points (dev) or 1.3 points (test). Treat golden percentages as +/- 4 points.
- Golden items have no `pattern` field, so the pattern table cannot be compared directly.
- A3 contains 451 `repair` rows (10.6%, MEASURED). A1 and A2 have none. Their SQL is counted like any other row.
- "Joins" = sqlglot `Join` nodes (includes comma joins). "Tables" = distinct real table names, CTE names excluded.

## 1. Sizes and duplication (MEASURED)

| set | rows | distinct canonical SQL | rows per distinct SQL | templates |
|---|---|---|---|---|
| A1 | 3066 | 1599 | 1.92 | 571 |
| A2 | 3739 | 1599 | 2.34 | 571 |
| A3 | 4241 | 2043 | 2.08 | 1022 |
| golden dev | 136 | 109 | 1.25 | 109 |
| golden test | 78 | 63 | 1.24 | 63 |

Training repeats each SQL about twice; golden is almost one SQL per item. Paraphrase rows inflate the row count without adding shape.

## 2. Feature share, % of rows (MEASURED)

| feature | A1 | A2 | A3 | golden dev | golden test |
|---|---|---|---|---|---|
| any JOIN | 12.6 | 12.6 | 12.1 | **34.6** | **33.3** |
| exactly 1 JOIN | 6.1 | 6.2 | 6.0 | 24.3 | 25.6 |
| 2+ JOINs | 6.5 | 6.4 | 6.1 | 10.3 | 7.7 |
| multi-table (2+ tables) | 19.5 | 19.6 | 19.4 | 36.0 | 38.5 |
| GROUP BY | 32.9 | 33.5 | 33.0 | 58.8 | 66.7 |
| HAVING | 2.2 | 2.1 | 2.2 | 2.2 | 11.5 |
| subquery (non-CTE nested SELECT) | 15.7 | 15.9 | 16.4 | 11.0 | 15.4 |
| EXISTS | 6.9 | 7.0 | 7.3 | 6.6 | 5.1 |
| CTE (WITH) | 0.0 | 0.0 | 0.0 | 3.7 | 1.3 |
| window function | 4.7 | 4.7 | 4.9 | 5.1 | 3.8 |
| set operation | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| DISTINCT | 12.3 | 11.7 | 11.6 | 13.2 | 7.7 |
| any aggregate | 94.4 | 94.4 | 94.5 | 92.6 | 92.3 |
| COUNT | 74.1 | 74.5 | 74.3 | 66.2 | 59.0 |
| SUM / AVG | 17.7 | 17.6 | 17.6 | 33.8 | 39.7 |
| MIN / MAX | 7.9 | 7.9 | 8.1 | 0.7 | 0.0 |
| other aggregate | 2.2 | 2.1 | 2.3 | 2.2 | 2.6 |
| date arithmetic (interval, trunc, extract, date_add/diff) | 16.4 | 17.1 | 17.2 | 31.6 | 30.8 |
| CASE | 2.6 | 2.8 | 2.9 | 9.6 | 7.7 |
| ORDER BY | 40.0 | 40.5 | 40.7 | 66.2 | 75.6 |
| LIMIT | 24.4 | 24.4 | 24.4 | 6.6 | 10.3 |

Reading: the training set is almost all single-table aggregates with COUNT, MIN/MAX and LIMIT. Golden is join-heavier, uses SUM/AVG and date arithmetic about twice as often, uses CASE 3 times as often, and sorts far more often. Training uses MIN/MAX about 10 times as often as golden (golden 0.0 to 0.7%) and LIMIT 2 to 4 times as often. Golden has 0 to 3 items with CTE and 0 with set operations, so those two are not a training gap worth chasing.

## 3. Shape buckets, % of rows (MEASURED, count in brackets)

| bucket | A1 | A2 | A3 | golden dev | golden test |
|---|---|---|---|---|---|
| single table, no join | 80.5 (2467) | 80.4 (3006) | 80.6 (3419) | 64.0 (87) | 61.5 (48) |
| 2+ tables, no join (subquery / EXISTS) | 6.9 (213) | 7.0 (263) | 7.3 (309) | 1.5 (2) | 5.1 (4) |
| 1 join | 6.1 (187) | 6.2 (230) | 6.0 (254) | 24.3 (33) | 25.6 (20) |
| 2+ joins | 6.5 (199) | 6.4 (240) | 6.1 (259) | 10.3 (14) | 7.7 (6) |

Rows per distinct SQL by bucket (MEASURED): training 1.9 to 2.8 in every bucket; golden 1.0 to 1.3. Duplicate SQL is spread evenly across buckets, so it is not hiding a join problem.

**The main gap:** training is 80% single-table. Golden is 62 to 64% single-table. Joins are 12% in training versus 33 to 35% in golden. The gap is joins, not table coverage (section 5).

## 4. Pattern distribution, training arms (MEASURED, % of rows)

Largest patterns (MEASURED; full list in the script output):

| pattern | A1 | A2 | A3 |
|---|---|---|---|
| multi_filter | 13.1 | 13.0 | 11.6 |
| distinct_count | 6.4 | 5.9 | 5.2 |
| max_min | 7.9 | 7.9 | 7.1 |
| negation | 7.4 | 7.4 | 6.5 |
| month_bucket | 6.0 | 6.3 | 5.7 |
| two_hop_join | 6.5 | 6.4 | 5.7 |
| fk_join | 4.7 | 4.7 | 4.1 |
| anti_join_filter | 3.5 | 3.5 | 3.2 |
| filtered_count | 4.3 | 4.3 | 3.9 |
| group_count | 3.5 | 3.7 | 3.2 |
| top_n | 3.6 | 3.5 | 3.2 |
| repair | 0 | 0 | 10.6 |

Pattern names alone do not tell you the join count (`anti_join_filter` is probably NOT EXISTS, not a JOIN). The join share is in section 3 and the template view in section 6. The pattern counts are close across A1, A2 and A3 (the arms are the same template set with more paraphrases), except that A3 adds `repair` rows.

## 5. Table skew and coverage (MEASURED)

| set | distinct tables | top table | top share of rows | median rows per table | max / median |
|---|---|---|---|---|---|
| A1 | 36 | support_tickets | 12.2% | 76 | 4.9 |
| A2 | 36 | support_tickets | 12.5% | 92 | 5.1 |
| A3 | 36 | support_tickets | 12.9% | 101 | 5.4 |
| golden dev | 34 | support_tickets | 25.7% | 3 | 11.7 |
| golden test | 33 | support_tickets | 21.8% | 3 | 5.7 |

Golden tables with the lowest A3 coverage (MEASURED; "rows per golden row" = A3 rows touching the table divided by golden rows touching it):

| golden table | golden rows | A1 | A2 | A3 | A3 rows per golden row |
|---|---|---|---|---|---|
| features | 3 | 15 | 18 | 18 | 6 |
| departments | 4 | 18 | 22 | 22 | 6 |
| office_locations | 3 | 26 | 33 | 35 | 12 |
| login_events | 10 | 36 | 43 | 48 | 5 |
| audit_log | 1 | 42 | 50 | 56 | 56 |
| api_keys | 5 | 44 | 51 | 58 | 12 |
| feature_flags | 1 | 42 | 50 | 59 | 59 |
| coupon_redemptions | 6 | 43 | 56 | 61 | 10 |
| sales_reps | 5 | 51 | 58 | 61 | 12 |
| products | 11 | 45 | 53 | 66 | 6 |
| addresses | 2 | 52 | 65 | 80 | 40 |
| csat_surveys | 10 | 65 | 81 | 81 | 8 |

Finding: **no golden table is absent from training.** All 36 tables appear in every arm, and the lowest A3 count is 18 rows (`features`, golden 3). Table coverage is not the gap. The skew is mild (`support_tickets` at 13% of training rows, 22 to 26% of golden), and the bigger concern is that golden leans on a few tables for joins (see section 6). Tables with few training rows relative to golden (`features`, `departments`, `products`, `login_events`) are worth a few extra join examples each, but are not urgent.

## 6. Templates (MEASURED)

Top 15 by row count, A3 (A1 and A2 look the same, see `scripts/audit/shape_audit.py` output):

| template | rows | distinct SQL | share |
|---|---|---|---|
| multi_filter / support_tickets | 98 | 47 | 2.3% |
| multi_filter / expense_reports | 67 | 35 | 1.6% |
| multi_filter / payments | 53 | 27 | 1.2% |
| multi_filter / subscriptions | 46 | 26 | 1.1% |
| negation / support_tickets | 45 | 16 | 1.1% |
| multi_filter / subscription_events | 43 | 22 | 1.0% |
| anti_join_filter / organizations | 40 | 16 | 0.9% |
| fk_join / support_tickets | 37 | 13 | 0.9% |
| multi_filter / orders | 32 | 14 | 0.8% |
| filtered_count / support_tickets | 30 | 12 | 0.7% |
| metric / (none) | 30 | 18 | 0.7% |
| two_hop_join / ticket_comments | 30 | 10 | 0.7% |
| two_hop_join / payments | 29 | 11 | 0.7% |
| multi_filter / refunds | 27 | 14 | 0.6% |
| exists_filter / organizations | 26 | 8 | 0.6% |

The top 15 are flat (0.6 to 2.3% each), so no single template dominates. MEASURED bucket split of the top 15 (A3): 10 are single-table no join, 2 are zero-join multi-table (`anti_join_filter/organizations`, `exists_filter/organizations`), and 3 have joins (`fk_join/support_tickets` 37 rows, `two_hop_join/ticket_comments` 30, `two_hop_join/payments` 29). Join-bearing templates have far fewer rows: the largest join template (`fk_join / support_tickets`, 37 rows) is smaller than the largest single-table template (98).

Single-table templates (no join) with the most rows, A3: `multi_filter/support_tickets` 98, `multi_filter/expense_reports` 67, `multi_filter/payments` 53, `multi_filter/subscriptions` 46, `negation/support_tickets` 45, `multi_filter/subscription_events` 43, `multi_filter/orders` 32, `filtered_count/support_tickets` 30, `metric/-` 30, `multi_filter/refunds` 27.

Join-bearing templates, A3, top 15 by join rows: `fk_join/support_tickets` 37, `two_hop_join/ticket_comments` 30, `two_hop_join/payments` 29, `two_hop_join/csat_surveys` 26, `two_hop_join/email_events` 18, `fk_join/leads` 17, `two_hop_join/opportunities` 17, `two_hop_join/subscription_events` 17, `two_hop_join/order_items` 15, `fk_join/email_events` 14, `two_hop_join/api_requests_daily` 14, `two_hop_join/invoices` 14, `fk_join/payments` 13, `two_hop_join/expense_reports` 12, `fk_join/feature_usage_daily` 11.

## 7. Recommended target mix (COMPUTED)

Rule: joins total 35% (1 join 25%, 2+ joins 10%); single-table with no join capped at 50%; zero-join multi-table (subquery, EXISTS) 15%. These are the golden numbers rounded: golden joins 33 to 35%, golden 2+ joins 8 to 10%, golden single-table 61 to 64%. The 50% cap is deliberately below golden's 62% so the filler does not dominate.

Target rows per bucket at each arm's current size (N = current row count):

| arm | N | single, no join (50%) | 2+ tables, no join (15%) | 1 join (25%) | 2+ joins (10%) |
|---|---|---|---|---|---|
| A1 | 3066 | 1533 (have 2467, drop 934) | 460 (have 213, add 247) | 766 (have 187, add 579) | 307 (have 199, add 108) |
| A2 | 3739 | 1870 (have 3006, drop 1136) | 561 (have 263, add 298) | 935 (have 230, add 705) | 374 (have 240, add 134) |
| A3 | 4241 | 2120 (have 3419, drop 1299) | 636 (have 309, add 327) | 1060 (have 254, add 806) | 424 (have 259, add 165) |

Alternative if you do not want to generate: keep the current join rows and shrink the total (COMPUTED from A3 counts). A3 has 513 join rows (254 + 259). At 35% joins, N = 513 / 0.35 = 1466. Then: single 733, 2+ tables no join 220, 1 join 367 (add 113), 2+ joins 147 (drop 112, so use 147). This keeps far less data, so it is only worth it if generation is blocked.

Shape-bearing rows to generate for the recommended option: about 1,300 new rows at A3 scale (327 + 806 + 165), or about 1,140 at A2 scale (298 + 705 + 134).

Also cap duplicates (COMPUTED from A3): cap at 2 rows per distinct SQL drops 1,192 rows; cap at 3 drops 464. Apply the cap to single-table rows first.

Per-template cap for single-table templates: a cap of 25 rows per template drops 221 rows in A3 across 10 templates (COMPUTED). Templates to cap at 25: `multi_filter/support_tickets` (98), `multi_filter/expense_reports` (67), `multi_filter/payments` (53), `multi_filter/subscriptions` (46), `negation/support_tickets` (45), `multi_filter/subscription_events` (43), `multi_filter/orders` (32), `filtered_count/support_tickets` (30), `metric/-` (30), `multi_filter/refunds` (27).

## 8. What to cap, drop, or add

- **Cap, do not drop:** the single-table `multi_filter/*` and `negation/*` templates (the largest single-table group). Cap at 25 rows per template, and cap at 2 rows per distinct SQL. The usefulness of these templates for the model is not measured.
- **Drop first:** the single-table rows with duplicate SQL (paraphrase rows that repeat the same SQL more than twice).
- **Add:** join-bearing rows, weighted to the templates golden uses: `two_hop_join/*` and `fk_join/*` for the tables with the most golden joins (`support_tickets`, `payments`, `ticket_comments`, `csat_surveys`, `subscription_events`).
- **Add a few for low-coverage tables:** `features`, `departments`, `products`, `login_events` (ratio 5 to 6 training rows per golden row). Low priority.
- **Do not chase:** CTE and set operations (golden 0 to 4%, training 0%). Only add them if a new golden family needs them.
- **Repair rows (A3 only, 10.6%):** their shape was not split out. Check before the next arm. If they are mostly single-table, they count against the 50% cap too.

## 9. Not verified

- The recommended mix is a rule, not a trained result. No model was run for this audit, so there is no claim that the mix raises accuracy.
- Golden percentages carry about +/- 4 points of sampling noise at this n.
- Repair-row shape by bucket is not measured.
- `joins` counts comma joins as joins. If the golden set uses comma joins more than training does, the join gap is slightly overstated. Not checked.
