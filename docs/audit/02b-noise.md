# Audit 02b: hand audit of A1 training noise (paraphrase and template rows)

Status: MEASURED (my own reading of each pair; no model, no DB run). Labels: `data/training/audit_labels_b.jsonl`.

## Sample

- Source: `data/training/arms/A1/train.jsonl` (3066 rows). Kept rows with `meta.kind` in {paraphrase, template}: 3066 rows, all of them.
- `row_index` = position in that filtered list. Sample = positions 2, 6, 10, ... (index mod 4 == 2), first 100 -> positions 2 to 398.
- **Coverage caveat (MEASURED):** the file is ordered templates first. Positions 0-1592 are all `kind=template`; the first paraphrase is at position 1593. So the sample is 100% template rows (`style=template`) and says nothing about paraphrase noise. The paraphrase half (1473 rows) is unaudited. A follow-up audit should sample positions >= 1593 (for example mod 4 == 2 within the paraphrase slice).

## Counts per label (MEASURED, n = 100)

| label | count |
|---|---|
| ok | 100 |
| drift | 0 |
| ambiguous | 0 |
| bad_sql | 0 |

No drift, ambiguity or bad SQL found in this sample. Each SQL matched its question on tables, filter values, measure and window. I checked the filter values (for example `how_to`, `fraud`, `tier2`, `EMEA`) against the schema and the dictionary; they exist.

## Business definitions (CLAUDE.md), checked on every row

- Customer = organization: 4 rows count customers by `org_id` or `COUNT(*)` on `organizations`; all correct.
- MRR, revenue, churn, active user, open tickets, this month: none appear in this sample. Not tested here.
- Chargebacks: 7 rows (idx 10, 50, 106, 154, 238, 322, 366) use the word "chargeback" and map it to the `refunds` table. This follows the dictionary synonym (`data/dictionaries/saas.yaml`, `refunds.synonyms: [chargebacks]`), not an agreed CLAUDE.md definition. Labelled ok with a caveat: a real chargeback is a bank dispute, and the schema has no dispute table. The team should confirm this mapping.

## 10 least clean examples

All 100 are labelled ok, so these are the ones with caveats (no real errors):

1. idx 322. Q: "Count transactions that have a chargeback whose reason is fraud." SQL: `payments p WHERE EXISTS (SELECT 1 FROM refunds c ... c.reason = 'fraud')`. Caveat: chargeback mapped to refunds.
2. idx 10. Q: "Number of transactions without chargebacks." SQL: `payments p WHERE NOT EXISTS (... refunds ...)`. Same caveat.
3. idx 238. Q: "How many different reason values do chargebacks have?" SQL: `COUNT(DISTINCT reason) FROM refunds`. Same caveat.
4. idx 366. Q: "How many chargebacks have reason duplicate?" SQL: `COUNT(*) FROM refunds WHERE reason = 'duplicate'`. Same caveat.
5. idx 154. Q: "What is the total number of chargebacks?" SQL: `COUNT(*) FROM refunds`. Same caveat.
6. idx 254. Q: "For each event type, how many distinct campaign id appear in email engagement records." SQL adds `WHERE event_type IS NOT NULL`. Question is silent; the NULL exclusion is in assumptions.
7. idx 266. Q: "For each status, how many distinct invoice id appear in transactions." SQL adds `WHERE status IS NOT NULL`. Same as 6.
8. idx 286. Q: "What are the possible category values of expenses?" SQL excludes NULL. Stated in assumptions.
9. idx 122. Q: "Percent of all contracts, NULL plan tier counted as not pro, with plan tier pro." SQL keeps NULL in the denominator, as asked. Correct, listed for the wording.
10. idx 398. Q: "Which 10 customers have the most addresses?" SQL orders by `n DESC, p.name ASC LIMIT 10`. Ties by name are not stated in the question; result is deterministic.

## Noise patterns

- Sample pattern mix (MEASURED): distinct_count 23, filtered_count 16, anti_join_filter 12, count 8, distinct_per_group 8, exists_filter 7, avg 5, case_bucket 5, case_ratio 5, distinct_values 5, anti_join 4, boolean_filter 1, fk_join 1.
- Drift by pattern/template/style: none observed in the 100 rows.
- The only recurring risk is the chargeback synonym (7 of 100 sampled; 60 of 3066 across the full set, COMPUTED by keyword match). It is not noise in the SQL, but it is a definition the model must learn, and the question wording may not match the schema.
- NULL handling (COMPUTED over the full 3066 rows): every row with `IS NOT NULL` in its SQL has a non-empty assumptions list (0 violations). Also 0 rows use `NOW()` or `CURRENT_DATE`.

## Proposed automatic filters (not implemented; for the pipeline owner)

| pattern seen or risk | automatic check | catches here |
|---|---|---|
| Question says "chargeback" but SQL reads `refunds` with no caveat | Keyword flag on "chargeback" in the question; route to a human or add an assumption "chargebacks are refunds in this database" | 7 of 100 (all) |
| SQL filters `IS NOT NULL` but assumptions empty (silent NULL exclusion) | Reject if `IS NOT NULL` in SQL and `assumptions == []` | 0 (rule holds on all 3066 rows) |
| Customer counted by `COUNT(DISTINCT user_id)` or users table for a "customers" question | Reject if the question contains "customer" and SQL has `users` and no `organizations`/`org_id` | not measured (0 cases in sample) |
| Money column not divided by 100.0 for a "dollars" question | Reject if question has "dollar" and SQL has `_cents` without `/ 100.0` | not measured (0 cases in sample) |
| Relative date without the pinned literal | Reject if SQL has `NOW()`, `CURRENT_DATE`, or `CURRENT_TIMESTAMP` | 0 (holds on all rows) |

The first two are the most useful for the paraphrase half, which I have not read.

## Next step

Audit a paraphrase sample before deciding that the set is clean. Sample positions >= 1593 in the kind-filtered list (MEASURED ordering above).
