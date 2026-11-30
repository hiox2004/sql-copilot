# Audit 02c: hand audit of A1 training noise, LLM-written paraphrase half

Status: MEASURED (my own reading of each pair; no model, no SQL executed). Labels: `data/training/audit_labels_c.jsonl`. Small read-only `psql` checks were used for column values (addresses.kind, subscription_events.event_type, refunds.reason, campaigns.ended_at, invoices.paid_at, api_keys.revoked_at, opportunities.stage). Companion to `docs/audit/02b-noise.md`, which only sampled template rows.

## Sample

- Source: `data/training/arms/A1/train.jsonl`, rows with `meta.kind == "paraphrase"` (1473 rows, in file order).
- `paraphrase_index` = position in that filtered list, 0 to 1472. Sample = index mod 6 == 0, first 100: indices 0, 6, 12, ..., 594.
- Each row: question = text after `## Question` in `messages[1]`; SQL and assumptions = JSON in `messages[2]`.
- Labels: ok / drift / ambiguous / bad_sql, strict reading. A synonym counts as fine only if `data/dictionaries/saas.yaml` lists it.

## Counts per label (MEASURED, n = 100)

| label | count | share |
|---|---|---|
| ok | 77 | 77% |
| drift | 8 | 8% |
| ambiguous | 13 | 13% |
| bad_sql | 2 | 2% |

Non-ok total: 23 of 100 (95% interval roughly 15% to 31%, n = 100). This is higher than the template half (02b found 0 of 100), so the paraphrase half is the noisy half.

Non-ok by style (MEASURED, small n): imperative 8/26, formal 7/18, typo-abbreviation 3/7, interrogative 2/13, conversational 1/13, colloquial 1/9, concise 1/14. Formal and imperative carry most of it, but the counts are too small to rank styles reliably.

Non-ok by pattern: negation 7/7 (all ambiguous, all NULL handling). Every other pattern is 0 to 2 of its rows. No template key appears twice among the drift rows.

## Ten worst examples

1. **P318** (rank_window, feature_usage_daily, formal), drift. "top 10 organizations by highest feature usage count" returns feature_usage_daily row ids, not organizations.
2. **P366** (fk_join, payments, typo), drift. "payment id and the count of rows for each payment" joins to orders and returns order ids.
3. **P24** (multi_filter, orders, interrogative), bad_sql. "total revenue from refunded orders" sums orders.total_cents. CLAUDE.md defines revenue as succeeded payments.
4. **P354** (sum, orders, formal), bad_sql. "total revenue ... one-off purchases" sums orders.total_cents with no status filter, against the revenue definition.
5. **P222** (two_hop_join, subscription_events, imperative), drift. "total MRR before upgrade" sums mrr_cents_before over all event types. The `upgraded` filter is missing.
6. **P138** (distinct_count, refunds, typo), drift. "distinct refund amounts ... reason customer request or fraud" has no reason filter.
7. **P438** (month_bucket, org_settings, typo), drift. "updates with a value" is not applied (only updated_at NULL is excluded).
8. **P84** (left_join_zero, products, imperative), drift. "order counts" per product counts order_items rows (line items).
9. **P504** (left_join_zero, features, formal), drift. "number of usage events" counts feature_usage_daily rows, not the sum of event_count.
10. **P108** (distinct_per_group, opportunities, formal), drift. "the pipeline stage with the highest count" (singular) returns every stage; no LIMIT 1.

## Template reword check (MEASURED)

For each paraphrase I found the template row with the same `meta.template`. 96 of 100 have a template row with identical SQL. The other 4 (P66, P96, P114, P204) have a template family with the same key but different SQL (for example dollars instead of cents); I judged them against the family.

| reword vs template question | count | rows |
|---|---|---|
| genuine reword, same meaning | 83 | all other rows |
| partly: adds or drops a condition, window or measure | 15 | P24, P84, P108, P132, P138, P180, P186, P198, P222, P312, P354, P438, P504, P510, P516 |
| off: different entity | 2 | P318, P366 |

Pattern in the "partly" rows: the template question omits a LIMIT or a NULL qualifier that its SQL has (P180, P186, P516 invent "last eight quarters"; P132, P198, P312, P510 drop "non-NULL"). The paraphrase then sends the model to a SQL the question does not literally ask for.

## Patterns and automatic filter ideas

1. **Negation and NULL handling (7 of 7 negation rows; P132, P198, P312, P342, P414, P510, P582).** `<>` and `NOT IN` drop NULL rows, but the question does not say so. Filter: for any SQL with `<>` or `NOT IN` on a nullable column, require an explicit `IS NOT NULL` in the SQL and the matching assumption, or the question must mention missing/null/defined/specified. Otherwise drop the row. Cheaper: generate the NULL clause into the template and let the paraphrase keep it.
2. **Dropped or added filter value (P138, P222, P438).** A value or condition word in the question has no counterpart in the SQL. Filter: map dictionary values (for example refund reason `fraud`, subscription_events `upgraded` labelled "moved to a higher tier", `value` on org_settings) to SQL literals. Flag a row when the question names a dictionary value whose literal is not in the SQL. "Upgrade" needs a synonym entry for `upgraded` to be checkable.
3. **Wrong entity or measure noun (P318, P366, P84, P504).** The question's head noun does not match the table in FROM or the GROUP BY. Filter: take the question's entity nouns and match them to the dictionary synonyms of the FROM table (table synonyms exist for most tables). Flag when the entity noun belongs to a table not in the SQL. Measure words ("order counts", "usage events") need a rule: if the question says "counts" of a child table and the SQL uses COUNT(*) on the parent, flag. This is a heuristic, expect some misses.
4. **Revenue and MRR terms (P24, P354, P114, P540).** The CLAUDE.md terms are mapped to the wrong table. Filter: when the question contains "revenue", require payments with status 'succeeded' in the SQL. When it contains "MRR", require subscriptions.mrr_cents with a status filter or flag as ambiguous. Both need a short term list in the filter code, not in the prompt.
5. **Singular "the X with the highest/lowest" without LIMIT (P108).** Filter: singular article plus superlative in the question and no LIMIT in the SQL, flag.
6. **Relative windows ("last N quarters", "going back") (P180, P186, P516).** The SQL takes the N latest quarters that have rows, not N quarters back from the pinned date (2026-11-05). Filter: a question with "last N quarters" or "going back" must have a date bound in the SQL, or flag as ambiguous. Also fix the template so the window is stated in the question.

## Limits

- One reading per row, strict on synonyms. Some drift labels (P84, P504) rest on my reading of "order counts" and "usage events"; a second reader could call them ok.
- 100 rows gives wide intervals. Per-pattern counts are 1 to 7 rows and are not reliable rankings.
- No SQL was executed, so ok means "the SQL matches the question as read", not "the SQL returns the right rows".
- NOT VERIFIED: whether the golden set contains any of these exact question wordings (not checked; the golden split rules were not part of this task).
