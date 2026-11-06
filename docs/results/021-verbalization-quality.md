# 021 Verbalization quality review (manual, 60 rows)

Date: 2026-11-07. Scope: LLM-written training questions in `data/training/verbalized.jsonl`.
Status: manual estimate. One reviewer (an AI agent reading each question against its SQL), no second rater, no model calls, no DB writes.

## Method
- Snapshot: 207 rows copied to the scratchpad at the start of the review (the file is still being appended to; rows added later are not covered).
- Sample: 60 rows, `random.Random(0).sample(range(207), 60)`. Pattern mix: anti_join_filter 19, anti_join 9, case_bucket 8, case_ratio 8, count 7, avg 6, distinct_count 2, boolean_filter 1. Each row has 4 candidates, so 240 candidates were judged.
- Verdicts per candidate, against the SQL and the dictionary / CLAUDE.md definitions:
  - **E (EXACT)**: the SQL's result is exactly what the question asks.
  - **D (DRIFT)**: the question adds a filter, window or ordering the SQL does not apply, drops one it applies, or uses a different filter set (e.g. "active", "this month", "most recent", "above only").
  - **W (WRONG)**: the question names a different quantity or aggregate, a different counted entity, a different bucket boundary, or the opposite direction (e.g. "rate" for AVG, "percentage" for a count, "customers" for a subscription count).
  - **S (STYLE)**: a flag on top of the verdict: junk abbreviation ("rev"), meta gloss "(rev = ...)", spec-speak, or a mojibake-like artifact. Overlaps E/D/W. Snake_case and SQL-keyword leaks: 0 found in the sample.
- Judgement rules used for borderline cases: "currently" alone = snapshot, counted as E. "still need an agent to reply" = no agent comment, counted as E. "submitted" equated with "being reviewed / pending review" = D, because the dictionary does not define the status. "open tickets" is judged against the SQL (`status = 'open'`), not against the business definition (see SQL findings).

## Counts (240 candidates, 60 rows)

| Verdict | Count | Share |
|---|---|---|
| E (exact) | 168 | 70.0% |
| D (drift) | 39 | 16.3% |
| W (wrong) | 33 | 13.8% |
| S (style flag, overlaps above) | 18 | 7.5% |

By style (E / D / W; bad = D+W as share of the style's candidates):

| Style | E | D | W | Bad rate |
|---|---|---|---|---|
| colloquial | 26 | 6 | 8 | 35% |
| concise | 21 | 4 | 3 | 25% |
| conversational | 25 | 3 | 5 | 24% |
| formal | 24 | 4 | 2 | 20% |
| imperative | 17 | 2 | 3 | 23% |
| interrogative | 21 | 6 | 2 | 28% |
| typo-abbreviation | 21 | 4 | 4 | 28% (plus 17 S flags) |
| vague-but-answerable | 13 | 10 | 6 | 55% |

By pattern (E / D / W / bad rate; S flags listed separately):

| Pattern | E | D | W | Bad rate | S |
|---|---|---|---|---|---|
| anti_join | 26 | 7 | 3 | 17% | 3 |
| anti_join_filter | 63 | 9 | 4 | 17% | 8 |
| avg | 13 | 3 | 8 | 46% | 1 |
| boolean_filter | 1 | 3 | 0 | 75% (n=4) | 0 |
| case_bucket | 10 | 6 | 16 | 69% | 3 |
| case_ratio | 25 | 5 | 2 | 22% | 1 |
| count | 22 | 6 | 0 | 21% | 1 |
| distinct_count | 8 | 0 | 0 | 0% | 1 |

Reading: vague-but-answerable questions and the case_bucket and avg patterns are where the scope errors concentrate. The case_bucket errors are almost all bucket-boundary errors (see below).

## Drift rate estimate (manual, n = 240 candidates from 60 rows)
- Drift or wrong (D+W): 72 of 240 = **30%** (about 24-36% at 95%, normal approximation). Drift alone 16%, wrong alone 14%.
- Per-row: not computed.
- Caveat: one reviewer, no inter-rater check, and several borderline calls (listed above). Treat this as a rough estimate for deciding whether prompt work is worth it, not as a measurement.

## Examples

Each example gives the SQL and the question. IDs are the row index in the snapshot.

### DRIFT (8)
1. #18 `SELECT COUNT(*) AS n FROM organizations p WHERE NOT EXISTS (SELECT 1 FROM subscriptions c WHERE c.org_id = p.id)`
   "Show me the number of customers with no active subscription" (adds "active"; SQL counts any status)
2. #107 `SELECT ROUND(AVG(price_cents / 100.0), 2) AS average FROM products`
   "What is the average price of all products in the system, considering only active items?" (adds an active filter)
3. #37 `... FROM employees p WHERE NOT EXISTS (... expense_reports c ... c.category = 'software')`
   "How many employees have not reported any software-related expenses in the past month?" (adds a window)
4. #113 `SELECT COUNT(*) AS n FROM login_events WHERE success = FALSE`
   "how many failed logins happened this week?" (adds a window)
5. #136 `SELECT CASE WHEN mrr_cents_after > (SELECT AVG(mrr_cents_after) FROM subscription_events) ... FROM subscription_events ...`
   "... using the most recent MRR value after each event?" (adds an ordering concept the SQL does not use)
6. #90 `... FROM users p WHERE NOT EXISTS (... support_tickets c ... c.status = 'pending')`
   "How many people don't have any open support tickets that are still waiting on them?" (open is not pending)
7. #181 `SELECT COUNT(*) AS n FROM opportunities`
   "How many sales opportunities are currently in the pipeline?" (adds an open-stage filter)
8. #122 `SELECT CASE WHEN score > (SELECT AVG(score) FROM csat_surveys) THEN 'above_average' ELSE 'at_or_below_average' END AS bucket, COUNT(*) AS n FROM csat_surveys WHERE score IS NOT NULL GROUP BY 1 ORDER BY 1`
   "How many surveys scored above average?" (drops the at-or-below bucket the SQL returns)

### WRONG (8)
1. #91 `SELECT ROUND(AVG(error_count), 2) AS average FROM api_requests_daily`
   "What's the average error rate in daily API requests?" (rate is not a count average)
2. #24 `SELECT COUNT(*) AS n FROM subscriptions p WHERE NOT EXISTS (SELECT 1 FROM invoices c WHERE c.subscription_id = p.id)`
   "I want to know how many customers have never had an invoice issued for their subscription." (counts customers, SQL counts subscriptions)
3. #126 `SELECT CASE WHEN amount_cents > (SELECT AVG(amount_cents) FROM invoices) THEN 'above_average' ELSE 'at_or_below_average' ...`
   "How many invoices are above or at the average invoice amount?" (equal values go to at_or_below in the SQL)
4. #122 (same SQL as DRIFT 8)
   "What percentage of survey responses were above the average satisfaction score?" (percent instead of counts)
5. #111 `SELECT ROUND(AVG(mrr_cents / 100.0), 2) AS average FROM subscriptions`
   "What is the average monthly revenue per customer?" (average per subscription, not per customer)
6. #154 `SELECT ROUND(100.0 * SUM(CASE WHEN event_type = 'reactivated' ...) ... FROM subscription_events`
   "Show me the percentage of subscriptions that were reactivated" (events, not subscriptions)
7. #107 `... AVG(price_cents / 100.0) ...` (dollars)
   "What's the avg price of prod in cents, rounded to 2 decimals?" (answer is in dollars)
8. #61 `SELECT COUNT(*) AS n FROM organizations p WHERE NOT EXISTS (... subscriptions c ... c.status = 'trialing')`
   "How many organizations have moved past their free trial period?" (different set: past a trial is not "never on trial now")

### STYLE (8)
1. #0 `SELECT COUNT(*) AS n FROM api_keys p WHERE NOT EXISTS (... api_requests_daily ...)`
   "What's the count of api keys with no rev in requests log?" (junk "rev" token)
2. #136 subscription_events case_bucket SQL
   "... (Use 'mrr' for monthly recurring revenue)" (meta instruction leaked into the question)
3. #35 `... FROM campaigns p WHERE NOT EXISTS (... leads c ... c.status = 'new')`
   "How many camapigns have no new leads? (rev: no)" (gloss that means nothing)
4. #202 `SELECT COUNT(DISTINCT label) AS n FROM api_keys`
   "What is the total count of distinct API key labels, without any time window or filters?" (spec-speak)
5. #180 `SELECT COUNT(*) AS n FROM office_locations`
   "How many officelocatins do we have? (rev = not relevant here)" (misspelling plus meta gloss)
6. #85 support_tickets / ticket_comments
   "... haven't had a comment from the customer yet? (rev = revenue, cust = customer)" (gloss)
7. #130 case_bucket on orders
   "... and how many in each rev group?" (junk token; "rev" reads as revenue, which the SQL does not compute)
8. #56 `... FROM organizations p WHERE NOT EXISTS (... orders c ... c.status = 'paid')`
   "Show me the count of orgs w/ no paid orders, rev'd or not" (junk "rev'd")

## Systemic issues (not counted above)
- **Null exclusion never stated.** Every case_bucket SQL has `WHERE <col> IS NOT NULL`. None of the 24 case_bucket candidates in the sample mention it. A strict reading makes them all DRIFT. It changes the count whenever a column is nullable (e.g. `coupons.max_redemptions`, unlimited = NULL).
- **Ordering never stated.** Case_bucket SQL uses `ORDER BY 1`, and the questions never say how to order the buckets.
- **Bucket boundary.** The SQL puts ties in `at_or_below_average`. Candidates said "above or at" (about 12 WRONG in the sample, counting the boundary-only errors) or "above and below" / "above or below" (DRIFT or WRONG).
- **"rev" as a junk token.** Most of the 18 S flags are a made-up abbreviation of "revenue" or a gloss. This is the typo-abbreviation style's main failure.
- **No snake_case or SQL keywords leaked** in the 240 candidates (the qfilter hard rejects did their job here).

## SQL and dictionary findings (not verbalizer errors, but they affect every question about these SQLs)
1. **#25 subscription_events anti-join is degenerate.** Every subscription has a `created` event (seed `03_seed_core.sql` line 129). The DB check (read-only, `SELECT count(*) ... NOT EXISTS`) returned 0 of 150 subscriptions with no events. The SQL always answers 0, so the four questions about it are not testable as written. Drop or redefine the template.
2. **MRR and average monthly revenue ignore the business definition.** CLAUDE.md says MRR = `mrr_cents` for status IN ('active','past_due'). #111 averages `mrr_cents` over all subscriptions with no status filter, and the questions say "monthly revenue" or "from active subscriptions" (DRIFT).
3. **Open tickets.** The dictionary says open tickets = status IN ('open','pending'). The SQLs in #66 and #85 use `status = 'open'` only (#90 uses 'pending'). The questions say "open", so they match the SQL but not the definition.
4. **Golden-set gap.** The `pii_phrase` filter's "email" false positive (below) removes most email_events questions, which are the only path to the email funnel in training.

## qfilter report (`python -m training.data_gen.qfilter --in <snapshot> --out <scratchpad>/kept.jsonl --report`)
Run on the full 207-row snapshot (the `--out` flag needs a file path; a directory fails with PermissionError). Result: 828 candidates in, 396 kept, 432 dropped: `per_sql_cap` 392, `pii_phrase` 30, `near_duplicate` 6, `too_short` 3, `golden_overlap` 1.

- **pii_phrase (30): false positives, all of them.** Every rejection matches the bare substring "email" (in `load_pii_phrases()`, from a dictionary `pii: true` column). Examples: "How many leads have no email events attached to them?", "List the number of campaigns with no email opens." The filter is a substring match, so it would also catch any future phrase "body" or "subject" inside a longer word (both are on the PII list). Fix: match on word boundaries, and make the phrase list specific ("contact email", "email address") instead of "email".
- **too_short (3): false positives.** "Total support agents?" (3 words) is a valid question. MIN_WORDS=4 is too strict for count questions.
- **per_sql_cap (392): not a quality filter.** It keeps two candidates per SQL by consistency. Of the 168 E candidates in the sample, 88 were kept (52%). Among the 122 candidates the filter did not keep, 42 were D or W (34%), and among the 118 it kept, 30 were D or W (25%). So the consistency pick barely separates good from bad. It does not detect DRIFT or WRONG at all, and it cannot, since it has no SQL-aware check.
- **near_duplicate (6), golden_overlap (1):** not inspected in detail. Only 6 near-duplicate examples were printed; NOT VERIFIED.

## Five prompt changes for `training/data_gen/verbalize.py` (not applied)
1. **Name every WHERE condition and its NULL rule.** Add to the prompt: "List each condition from the SQL's WHERE and HAVING clauses, including IS NOT NULL, and make the question state each one in plain words. Do not drop one." Targets the null omissions and the status drop-offs (DRIFT 1, 4).
2. **Forbid invented scope.** Add a banned-words list: "active", "current", "currently", "this week", "this month", "recent", "past month", "available", "pipeline", "open", "most recent", "still" unless the SQL has that exact filter or that wording is in the dictionary's definition. Targets DRIFT 2, 3, 4, 6, 7, 5.
3. **State the aggregate and the counted entity.** Require the question to name the noun the SQL counts (subscriptions, events, invoices, not customers) and the aggregate (count, percentage, average, distinct count). Forbid "rate" unless the SQL divides, and forbid "percentage" unless the SQL multiplies by 100. Targets WRONG 1, 2, 4, 5, 6.
4. **Fixed bucket boundary wording.** Give the exact wording for CASE splits: "above" means strictly greater than the average; "at or below" covers the rest. Forbid "above or at", "above or below", and "at or above", and require the question to name both buckets. Targets the boundary WRONGs (about 12) and DRIFT 8 omissions.
5. **No glosses, no junk abbreviations, no meta.** Remove the "typo-abbreviation" instruction to invent abbreviations like "rev". Ban parentheticals and any text about the question itself: "(rev = ...)", "(Use ... )", "without any time window or filters". Add a reject rule in qfilter: a parenthesis that does not come from the SQL, or the token "rev". Targets all 17 STYLE flags.

Bonus (not in the five): add the same SQL-aware check to `qfilter` as a cheap pre-step: reject a question whose number-words or banned words are absent from the SQL. Keep the model-based scoring out of this loop.

## Limits
- 60 of 207 rows; 240 of 828 candidates. Rows appended after the snapshot are not covered.
- Manual reading by one reviewer. No second rater, no inter-rater agreement.
- The DB check was one count query (subscriptions without events). The other SQL findings are from reading the SQL and dictionary, not from running the queries.
- The docs/results README row for this entry was not added; the README owner should add it.
