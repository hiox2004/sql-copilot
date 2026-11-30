# 09 - Question style: golden dev+test vs training questions (P3, read-only)

Script: `scripts/audit/question_style_audit.py` (re-run: `python scripts/audit/question_style_audit.py --top 15`).
Inputs: golden items with `split_of` in dev or test (n=214); training questions from
`data/training/arms/A1/train.jsonl` and `A3/train.jsonl` (question = text after `## Question`,
deduplicated by text per group; `meta.kind` template / paraphrase / other = schema_shuffle + repair, A3 only).

Labels: **MEASURED** = counted in the files. **COMPUTED** = heuristic regex or a derived score.
Regex features are approximate; treat differences under about 5 points as noise.

## 1. Per-group style (MEASURED counts, COMPUTED regex features)

| Feature (share of questions, %) | Golden dev+test (n=214) | Train template (n=1593) | Train paraphrase (n=1473) | Train A3-only (n=872) |
|---|---|---|---|---|
| Words, median (p10-p90) | 19 (10-29) | 10 (7-16) | 12 (7-28) | 11 (7-21) |
| Starts "How many/much" | 35.0 | 23.6 | 20.0 | 21.8 |
| Starts "Which" | 17.3 | 5.8 | 0.5 | 3.6 |
| Starts "What" | 9.8 | 12.7 | 23.8 | 17.4 |
| Starts "For/Per/Of/Across..." (For each ...) | 20.1 | 2.7 | 0.0 (in other) | 1.7 |
| Starts with imperative verb (List, Show, Give ...) | 7.5 | 32.3 | 29.5 | 29.9 |
| Starts "Can you / I want / Please" | 0.5 | 0.0 | 19.2 | 8.5 |
| Names output columns ("Columns: a, b", "return columns") | 25.2 | 0.3 | 0.0 | 0.1 |
| Rounding, dollars, percent asked | 34.1 | 21.0 | 15.5 | 19.0 |
| Explicit time window | 49.1 | 24.4 | 17.2 | 23.6 |
| Business term (MRR, revenue, churn, active, ...) | 45.8 | 20.0 | 35.8 | 25.2 |
| Any schema table/column name verbatim | 74.8 | 50.9 | 60.4 | 57.0 |
| Snake_case schema identifier verbatim | 3.7 | 5.1 | 0.0 | 3.2 |
| More than one clause (2+ separators) | 66.8 | 31.8 | 32.7 | 33.0 |
| Ends with "?" | 46.7 | 39.0 | 54.4 | 45.2 |
| Ends with "." | 53.3 | 58.3 | 18.3 | 42.5 |
| Contains a comma | 65.9 | 19.7 | 30.9 | 26.1 |
| Contains a digit | 49.5 | 32.9 | 17.8 | 26.5 |
| Contains quote characters | 4.2 | 1.1 | 6.2 | 4.0 |

All groups: no lowercase starts except 0.1% of paraphrases. Golden has no question starting lowercase.

Reading: golden questions are long, multi-clause, and spell out output shape (columns, rounding,
ordering, window). Training questions are short and mostly one-clause. Paraphrases are the most
varied but almost never name output columns (0%) and rarely state a time window (17%).

## 2. Least-like golden items (COMPUTED: max token-Jaccard vs any of 3066 unique training questions, stopwords removed; golden median 0.31)

| Score | Item | What it asks |
|---|---|---|
| 0.10 | sales_hr_13 (test) | Which cost center each department charges to (a different entity pair) |
| 0.16 | xp_left_product_units_b (dev) | Total units sold per product, zero for never-ordered; column names given; sort by name then id |
| 0.16 | xp2_support_resolve_hours_by_team_b (test) | Average resolve hours by agent team; one decimal; named output columns |
| 0.17 | commerce_08 (dev) | Top five products by units in last 90 days, only orders still paid (not refunded/canceled) |
| 0.17 | xp2_support_resolve_hours_by_team_a (test) | Same metric worded as "for resolved or closed tickets..."; round 1 decimal; named columns |
| 0.18 | usage_20 (test) | Average hours from sending to reading per notification kind; only read ones; 2 decimals |
| 0.18 | usage_25 (test) | Features used by fewer than 53 orgs in last 30 days; list counts, fewest first |
| 0.18 | xp2_support_csat_by_category_a (test) | Average CSAT per category, only tickets with a survey; 2 decimals; named columns |
| 0.19 | usage_30 (dev) | Active enterprise orgs: distinct features used in 30 days up to today; org id and name |
| 0.19 | commerce_28 (test) | Per category, % of order lines in refunded orders, last 90 days |
| 0.19 | xp_window_orders_mom_lag_a (dev) | Orders per UTC month with change vs previous month (0 for first); named columns |
| 0.20 | commerce_17 (dev) | Two customers with most orders in last 90 days, any status; name and count |
| 0.20 | xp_case_won_lost_value_pct_a (dev) | Won and lost % of closed opportunity dollar value; named columns; 1 decimal each |
| 0.20 | xp2_support_team_agent_reply_tickets_b (dev) | Per team, distinct tickets with an agent comment; unassigned excluded; named columns |
| 0.20 | subscriptions_14 (dev) | Public plans and monthly price in dollars, cheapest first |

Pattern: the far items are multi-condition asks with an explicit time window or exclusion
("only orders still paid", "only tickets with a survey"), an explicit output shape ("Columns: x, y",
"Round to 2 decimals"), and an ordering. Training questions almost never carry all three at once.

## 3. Missing styles in training (conclusion)

1. **Named output columns** (25% golden, 0% paraphrase): missing entirely.
2. **Multi-clause asks** (67% golden vs 32% train): paraphrases are one-clause.
3. **Explicit time window** (49% golden vs 17% paraphrase): windows are often implied.
4. **"For each ..." / "Per ..." openers** (20% golden vs 0-3% train): missing.
5. **"Which ..." questions** (17% golden vs 0.5% paraphrase): under-represented.
6. **Rounding and "in dollars" asks**: golden 34%, paraphrase 16%. Partly covered.
7. **Over-represented in training, not golden**: polite/first-person openers (19% paraphrase, 0.5% golden)
   and imperative openers (30% train, 7.5% golden). These are what the A1 model copied and it does not help dev.

Note: golden has snake_case identifiers only in 3.7% of questions, so the current "no snake_case in
questions" rule is not the gap. The named-column style needs a rule that allows snake_case only in an
explicit output clause.

## 4. Proposed additions to the paraphrase prompt (NOT applied; for the lead to decide)

Add to `build_messages` in `training/data_gen/verbalize.py`, after the existing rules (the existing
rule "Do not use column or table names in snake_case" must be relaxed for this clause; that is a decision):

> - Write like an analyst's request, not a command. Most questions should have two or three
>   clauses: the filter or exclusion, the grouping, and the ordering or output shape.
> - If the SQL filters a time window, say it with its length and anchor, e.g. "in the last 90 days
>   up to today" or "in the 30 days up to and including today". Never leave a window implied.
> - If the SQL returns named output columns (AS ...), say so at the end in the form
>   "Columns: <name>, <name>, sorted by <name>". Use the SQL's exact alias text in that clause only.
> - If the SQL rounds, say "rounded to N decimals"; if it divides cents by 100.0, say "in dollars".
> - About a third of questions should open with "For each ..." or "Per ...", and about a fifth
>   should be "Which ..." questions. Do not open with "Can you" or "I want" in more than one in ten.

Also add these three styles to `STYLE_GUIDE` or as new styles (`multi-clause`, `output-shape`,
`for-each`), so the rotation of 4 styles per SQL covers them.

## 5. Limits

- Counts are on our own golden set (written by us) against training questions produced by the local
  generator from the same dictionary. Both share authors, so the gap measures style, not difficulty.
- Regex features are heuristics. Clause counting counts separators, so a long list can count as many clauses.
- Nothing here measures whether a style change helps accuracy. That needs a train run and dev scoring
  (stop rule in 08 section 7).
- No model server was used. No files other than the two owned were changed.
