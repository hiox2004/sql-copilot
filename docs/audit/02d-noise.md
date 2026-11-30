# 02d: Hand audit of LLM-written paraphrases (A1 train, slice mod 6 == 3)

Scope: first 100 rows of `data/training/arms/A1/train.jsonl` with `meta.kind == 'paraphrase'`
whose index (0-based, in paraphrase order) satisfies `index % 6 == 3`. Labels in
`data/training/audit_labels_d.jsonl`. Every row was read by hand (question, SQL, assumptions)
against `data/dictionaries/saas.yaml` and the business definitions in CLAUDE.md.

Method note: all labels below are MEASURED (own reading of each pair). A few checks were
COMPUTED: plan tier uniqueness (one row per tier, queried from the DB, read-only) and the
style/pattern tallies. Nothing was verified by model output or by executing the SQL against the
question's intent. No model server was used.

## Counts (n = 100)

| Label | Count | Share |
|---|---|---|
| ok | 81 | 81% |
| drift | 10 | 10% |
| ambiguous | 6 | 6% |
| bad_sql | 3 | 3% |

So about 19% of this slice is noisy. Drift and bad_sql (13%) are the labels that would teach
wrong SQL; ambiguous (6%) teaches arbitrary choices.

## 10 worst examples

1. idx 105 (bad_sql): "total MRR ... from active subscriptions" -> `status = 'active'` only. MRR is active + past_due (CLAUDE.md).
2. idx 315 (bad_sql): "total MRR lost from downgraded" -> `SUM(mrr_cents_after)`. Lost MRR is before minus after.
3. idx 177 (bad_sql): "monthly revenue running total" -> invoices only, by paid_at. Revenue is succeeded payments, orders and invoices.
4. idx 27 (drift): "total number of API requests" -> `COUNT(*)` over daily rows, not `SUM(request_count)`.
5. idx 237 (drift): "more than five requests" -> `HAVING COUNT(*) > 5`, again counts days, not requests.
6. idx 117 (drift): "percentage of payments made by card" -> percentages for all methods; the card filter is missing.
7. idx 267 (drift): "agents on tickets that are open or pending" -> no status filter; groups all statuses.
8. idx 435 (drift): "highest MRR before a cancel event" -> no `event_type = 'canceled'` filter.
9. idx 447 (drift): "coupons valid from dates in the last 12 months" -> no date window; 12 most recent populated months.
10. idx 465 (drift): "users created each quarter in the last 8 quarters" -> no date window; LIMIT 8 over all quarters.

## Patterns

**P1. "Last N periods" done as LIMIT N with no date predicate (4 drift: idx 93, 447, 465, 567).**
Affects `month_bucket` and `quarter_bucket`. The SQL takes the N most recent populated buckets,
which can reach back past the window, skip empty months, or include future-dated rows.
Automatic filter: if the question matches `last (\d+|a|an|twelve|eight|...) (days|months|quarters)`,
reject any SQL that has no comparison on the same timestamp column against the pinned date
(`TIMESTAMPTZ '2026-11-05 12:00:00+00'`). Regex is for illustration; a parser check on the WHERE
clause is the robust version.

**P2. Wrong aggregate on api_requests_daily (2 drift: idx 27, 237).**
The table is one row per key per day with a `request_count` column. "requests" means SUM of that
column. Automatic filter: if the question says "request(s)" and the SQL uses the
api_requests_daily table with COUNT(*) and no SUM(request_count), reject.

**P3. Dictionary value named in the question but missing from the SQL (3 drift: idx 117, 267, 435).**
The question names a value that the dictionary defines (card, open/pending, cancel event) and
the SQL drops it. Automatic filter: for each column with `values:` in saas.yaml, if the question
contains a value word or its label (e.g. "card", "open", "pending", "canceled", "cancel event",
"fraud", "downgraded") then the SQL must contain that literal in a WHERE/HAVING. Reverse check:
any quoted literal in the SQL must appear in the question or the dictionary. This is cheap and
should catch most P3 cases.

**P4. Business definitions broken (3 bad_sql: idx 105, 177, 315).**
MRR, revenue and MRR lost each have a definition. Automatic filter: when the question says
"MRR" or "revenue", run the dictionary metric (`mrr`, `revenue_total`) and the candidate SQL on the
DB and reject the row if the numbers differ. This needs the DB, so it fits in the data-generation
step, not at training time. For idx 315 (MRR lost) add a rule: `event_type = 'downgraded'` must
pair with `mrr_cents_before - mrr_cents_after`.

**P5. Ambiguous wording (6: idx 57, 69, 219, 255, 297, 519).**
Five sub-types: "login count" (all attempts or successes), "feature usages" (rows or event_count),
"recorded" (before or after column), "top N subscriptions by MRR" (which statuses), "top 3 ... sorted"
with ascending order (top means highest). Automatic filter: no reliable one. Options: drop rows
whose question contains "top|highest|lowest" without an explicit direction, and drop rows with
"login", "usage" or "recorded" unless the SQL names the column. Otherwise send to the rewrite pass
with the SQL fixed as the gold reading.

**P6. Not style-specific, but verbose formal wording.**
Formal style is 6 of 14 non-ok (43%); other styles run 8-20%. The formal template ("Please
provide a list ... sorted in descending order ... then by ... ascending") packs several sort and
limit clauses into one sentence, and the drift often hides in those clauses (idx 27, 237, 267).
Automatic filter: none needed; sample formal rows at a lower rate, or check P1-P3 on them first.

**Non-issues noted (labelled ok):** `GROUP BY p.id, p.id` duplicates in fk_join and two_hop_join
(idx 63, 357) are harmless. Org attribution through users vs `tickets.org_id` (idx 153, 573) gives
the same answer if the data is consistent. `plans` has one row per tier (checked), so COUNT(*)
equals distinct tiers for idx 81 and 597.

## Breakdown

By meta.style, non-ok / total:

| Style | Non-ok | Total | Share |
|---|---|---|---|
| formal | 6 | 14 | 43% |
| imperative | 3 | 20 | 15% |
| concise | 3 | 18 | 17% |
| conversational | 4 | 22 | 18% |
| interrogative | 1 | 12 | 8% |
| colloquial | 1 | 6 | 17% |
| typo-abbreviation | 1 | 8 | 13% |

Pattern (meta.pattern) with non-ok rows: month_bucket 3 of 6, quarter_bucket 2 of 3,
two_hop_join 2 of 6, top_n 2 of 8, multi_filter 2 of 7, plus one each for having, pct_of_total,
case_bucket, distinct_per_group, rank_window, last_n_days, running_sum, max_min. Patterns with
zero non-ok: negation (9), distinct_count (8), group_count (6), fk_join (6), anti_join_filter (4).

Small counts: treat the style shares as a hint, not a finding (n = 6 to 22 per style).

## Recommended filters, in order of cost

1. P3 value-literal check (regex/parser on dictionary values). Cheap, no DB.
2. P1 date-window check for "last N" phrases. Cheap, no DB.
3. P2 aggregate check for api_requests_daily. Cheap.
4. P4 metric-value check for MRR/revenue questions. Needs DB, run once at generation time.
5. P5 ambiguity: drop or rewrite. Expect to lose about 6% of rows.

Not measured: how many of the 19 non-ok rows filters 1-3 and 5 would catch, and how many clean rows
they would wrongly drop. Filters 1-3 do not see the three bad_sql rows (P4), which need the DB check.
