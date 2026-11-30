# 02a: Hand audit of A1 train rows (paraphrase/template, index mod 4 == 0)

Owner: H2a. Labels: `data/training/audit_labels_a.jsonl` (100 rows, one JSON object per row: row_index, label, reason).
Source: `data/training/arms/A1/train.jsonl`. `row_index` = 0-based line number in that file.

Every label below is MEASURED: my own reading of each question/SQL/assumptions triple against the CLAUDE.md business definitions, the schema column lists in the prompts, and the dictionary value lists. Computed checks are marked COMPUTED. Nothing here is NOT VERIFIED unless stated.

## Sample and its limit

- Eligible rows: `meta.kind` in {paraphrase, template}, index mod 4 == 0. Taken in index order, first 100.
- MEASURED: all 100 sampled rows are `kind = template` (index range 0 to 396). The file is ordered template-first: template rows are indices 0 to 1592, paraphrase rows start at 1593.
- So this sample says nothing about paraphrase rows, which are the noisier kind. The paraphrase rows are the ones that matter for the noise question. H2b or a second sample should draw from index >= 1593.

## Counts (MEASURED, my reading, n = 100)

| label | count |
|---|---|
| ok | 100 |
| drift | 0 |
| ambiguous | 0 |
| bad_sql | 0 |

Assumptions present on 22 of 100 rows (all NULL-exclusion or money-to-dollars notes, plus one customer = organization note). None of the 100 asks for "this month", a time window, MRR, revenue, churn, active users or open tickets, so the CLAUDE.md business rules are checked but not stressed here.

## Ten weakest rows (borderline, all labelled ok)

These are the closest calls. None is a real error in my reading.

1. row 392, Q "Count the tickets whose status is open." SQL `status = 'open'`. Literal filter. The open+pending rule applies to the phrase "open tickets", which this question does not use. Borderline on intent.
2. row 80, Q "What is the average amount of chargebacks in dollars?" SQL `AVG(amount_cents / 100.0)` from refunds. Relies on the saas.yaml synonym chargebacks = refunds. A chargeback and a refund are different things in real life.
3. row 8, Q "Number of customers without prospects." SQL NOT EXISTS leads.converted_org_id. Reading of "prospect of a customer" is the lead converted into that org. Plausible, not the only reading.
4. row 24, Q "How many bills have no transactions with status failed?" SQL NOT EXISTS payments with status failed. Literal reading. A bill with no transactions at all also qualifies, which the wording does not exclude.
5. row 0, Q "Count tokens that never have any api usage records." SQL NOT EXISTS api_requests_daily on api_keys. Correct per synonyms, but a reader must know tokens = api_keys.
6. row 68, Q "Average max redemptions per row in discount codes." Odd wording, correct aggregate.
7. row 88, Q "...strictly greater than the average error count..." SQL AVG over all rows. AVG ignores NULL, so it matches the non-NULL population. Correct, but only because AVG skips NULLs.
8. row 260, Q "Count of different converted org id per status among prospects, as n." Correct; NULL converted_org_id is ignored by COUNT DISTINCT.
9. row 276, Q "Count of different org id per priority among tickets, as n." Counts organizations (customers), per the CLAUDE.md rule. Correct.
10. row 176, Q "Number of different org id among coupon usage records." Counts organizations via coupon_redemptions.org_id. Correct.

Row 84 ("not enabled") was checked too: feature_flags.enabled is NOT NULL in data/schema/02_schema_extra.sql, so `enabled = FALSE` is exact.

## Patterns (MEASURED on the 100 sampled rows)

- meta.kind: template 100, paraphrase 0.
- meta.style: template 100.
- meta.pattern: distinct_count 23, filtered_count 16, anti_join_filter 12, count 8, distinct_per_group 7, exists_filter 7, case_ratio 6, distinct_values 6, anti_join 5, case_bucket 5, avg 4, boolean_filter 1.
- No drift, ambiguity or bad SQL in any pattern. The weakest pattern on wording is anti_join_filter / anti_join ("no X"), where the reading of "no" matters (rows 8, 24). That is a wording risk, not a measured error.

## Out-of-sample observations (COMPUTED plus spot reading, NOT part of the 100 labels)

While checking the business rules I found real defects in the paraphrase block. They are outside this sample and are listed so H2b can confirm them. Row numbers are file indices.

- MRR paraphrases: 40 rows ask about MRR but none of the SQL has `status IN ('active','past_due')`. The string check is crude. Some are legitimate per-event questions on subscription_events (for example 1666, 1667 "average MRR before each event type", which should not be filtered). Spot-read, real defects: 1698 and 1699 ("total monthly recurring revenue from active subscriptions") use `status = 'active'` only, which drops past_due and breaks the CLAUDE.md MRR definition.
- Revenue paraphrases: 45 rows mention revenue without `status = 'succeeded'` on payments. Spot-read, real defects: 1770 (monthly revenue running total built from invoices.amount_cents, not payments), 1947 ("total revenue ... from all orders", orders.total_cents with no status filter). 1617 ("revenue from refunded orders") is a correct question that names another status, so a naive filter would wrongly flag it.
- Column and value checks over all 3066 rows (COMPUTED): 0 rows with a bad column reference, 0 literal values missing from the dictionary value lists for their column, 0 NOW()/CURRENT_DATE uses. The 68 "unknown table" flags from a first pass were a parser false positive on `EXTRACT(YEAR FROM col)`; all 68 rows are EXTRACT rows.
- Time window (COMPUTED): the 10 template "this month" rows all use the pinned date and date_trunc, and all carry an assumption. The paraphrase "this month" rows were not checked.

## Proposed automatic filters (for the patterns above)

1. Metric-definition filter (catches the MRR and revenue defects). Per metric, a required fragment: MRR must read `subscriptions.mrr_cents` with `status IN ('active','past_due')`; revenue must read `payments.amount_cents` with `status = 'succeeded'`. Exempt subscription_events and questions that name another status (for example "refunded"). Expect false positives on per-event questions, so review the hit list before dropping. Effect NOT VERIFIED.
2. Time-window filter. If the question says "this month", the SQL must contain the pinned literal `TIMESTAMPTZ '2026-11-05 12:00:00+00'` and the assumptions must mention the month. Already true for the 10 template rows checked; the same check on paraphrase rows is NOT VERIFIED.
3. Schema and value filter. Run each SQL through the existing Guard plus EXPLAIN (validation/verify.py). Add a literal-in-dictionary check for `col = 'x'` and `col IN (...)` against the dictionary values. Both found 0 failures across all 3066 rows (COMPUTED), so this filter is a safety net, not a main lever. The column check needs EXTRACT handled before reuse.
4. Wording-risk filter. Route "no X" / NOT EXISTS rows and rows with "average"/"share" to a second-model or human check. This targets the borderline readings above, not measured errors. Effect NOT VERIFIED.

## Files

- Labels: `data/training/audit_labels_a.jsonl` (100 rows).
- This note: `docs/audit/02a-noise.md`.
- Scratch sample dump: `C:\Users\hiox2\AppData\Local\Temp\claude\73919ba86daafaa3\8e9a02a5-3202-4cbb-b152-0c795fa658d8\scratchpad\sample100.json`.
