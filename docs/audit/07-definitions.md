# Audit 07: definition conflicts in training data (2026-11-11)

Question: do training rows contradict the business definitions the model sees in its prompt
(CLAUDE.md "Business definitions", `data/dictionaries/saas.yaml`)?

Tools: `python scripts/audit/definition_audit.py` (read-only, sqlglot postgres AST for the SQL side,
keyword rules for the question side). Output: `data/training/definition_conflicts.jsonl`
(161 findings: one line per row and rule). Re-run: same command, `--summary-json PATH` for counts.

Labels: **MEASURED** = counted by the script. **READ** = my hand-reading of sampled rows.
**UNVERIFIED** = not checked.

## 1. Headline

- **MEASURED.** 50 unique questions conflict. Each one appears in all three arms, so the arms carry
  the same conflicts. A1: 50 rows, A2: 53, A3: 58. The extra A2/A3 rows are duplicates from
  `schema_shuffle` (A2 3, A3 4) and `repair` (A3 4).
- **MEASURED.** Every conflict is a `paraphrase` row (the LLM verbalizer) or a duplicate of one.
  The 1593 `template` rows in A1 have 0 conflicts. The pool has 0 flagged rows.
- **MEASURED.** In A1, 35 of the 50 template originals use neutral wording ("Total total amount of
  all purchases"). 15 use "mrr_cents column". The verbalizer then wrote MRR or revenue into the
  question. **Root cause is the verbalizer, not the templates.**
- **READ.** Conflicts by kind: revenue 30 unique (revenue_source 20, revenue_status 10),
  MRR 15 (no_status 6, status_set 4, source 5), open tickets 5. Zero for churn, active users,
  active customers, this month, big account and customer (the metric-generated questions are
  consistent).

## 2. Counts per metric per arm (rows; unique questions in brackets)

| Metric | A1 | A2 | A3 | Pool |
|---|---|---|---|---|
| MRR | 15 [15] | 15 [15] | 17 [15] | 0 |
| Revenue | 30 [30] | 33 [30] | 35 [30] | 0 |
| Open tickets | 5 [5] | 5 [5] | 6 [5] | 0 |
| Churn, active users, active customers, this month, big account, customer | 0 | 0 | 0 | 0 |
| **Total rows** | **50** | **53** | **58** | **0** |
| Share of paraphrase rows (A1 has 1473) | 3.4% | | | |

Rule hits (A1): mrr_no_status_filter 6, mrr_status_set 4, mrr_source 5, revenue_source 20,
revenue_status 10, open_tickets_status 5. The same counts hold in A2 and A3, plus the duplicates.

## 3. Worst 10 (all in A1; same questions in A2 and A3)

1. "What is the total monthly recurring revenue in dollars from all active and past-due subscriptions?"
   SQL: `SUM(mrr_cents) FROM subscriptions` with no status filter. Counts trialing and canceled.
2. "Total MRR for enterprise plans in dollars?" No status filter. Same overstatement.
3. "Show me the total MRR in dollars for pro plan subscriptions" No status filter.
4. "What is the total revenue from all successful payments, ...?" SQL sums all payments, including failed and refunded.
5. "What is the total revenue from PayPal payments in dollars?" No status filter.
6. "What is the total revenue in dollars from card payments?" No status filter.
7. "What are the top five organizations by total revenue from payments" Joins payments to orders, no status filter.
8. "What is the total monthly recurring revenue in dollars from canceled subscriptions" MRR never includes canceled.
9. "What percentage of support tickets are currently open or pending?" Numerator counts `status = 'open'` only.
10. "What is the average MRR per subscription in dollars?" Averages `subscription_events.mrr_cents_after`, not subscriptions.

## 4. Templates and generator source

Template keys of the conflicting rows (A1): multi_filter|subscriptions 8, multi_filter|orders 5,
two_hop_join|payments 4, multi_filter|payments 4, multi_filter|subscription_events 3, sum|orders 2,
two_hop_join|invoices 2, group_agg|plans 2, case_ratio|support_tickets 2, sum|subscriptions 2, others 1 each.

Where the patterns are emitted in `training/data_gen/templates.py`:
- `multi_filter`: `_extra_enum` (lines ~444-538), `_extra_table` (~577).
- `sum`, `avg`: `_measure_patterns` (~265, 273), `_extra_table` (~596).
- `two_hop_join`: `_join_patterns` (~401), `_extra_joins` (~789-830).
- `group_agg`: `_extra_enum` (~484).
- `running_sum`, `case_ratio`, `anti_join_filter`: `_window_patterns` (~1036, 1098, 1150).

**READ, the fix location.** `training/data_gen/verbalize.py`:
- `business_definitions` (line ~387) gives the LLM the metric text, so it treats any money sum as
  the metric.
- `leak_problems` (line ~495) has no check for defined terms. Nothing stops "revenue" or "MRR" when
  the SQL does not meet the definition.
- The template wording avoids MRR on purpose (`_Ctx.words`, line ~114: "name the column literally").
  The verbalizer then undoes that.

I did not edit generator code (per the brief). **UNVERIFIED:** that a gate in `leak_problems` would
remove all 50. It would catch the cases the script catches, and the script has 0 known false positives.

## 5. Recommendation per conflict kind

| Kind (unique) | Example | Recommendation |
|---|---|---|
| revenue_status (10) | "total revenue from card payments" | **Fix the SQL**: add `status = 'succeeded'`. The question does not say status; the definition does. |
| revenue_source (20) | "revenue from refunded orders", "invoice revenue", "revenue by plan tier" | **Rewrite the question** where it names orders, invoices, plans or campaigns ("order totals", "invoice amounts paid"). **Fix the SQL** (payments, succeeded) or drop where it says "revenue" generically. |
| mrr_status_set (4) | "MRR from active subscriptions", "from canceled subscriptions" | **Rewrite the question** to "active-status subscriptions only (not past_due)" where the SQL is right for the question. **Drop** the canceled ones. |
| mrr_no_status_filter (6) | "MRR for pro plan subscriptions" | **Fix the SQL**: `status IN ('active','past_due')`. |
| mrr_source (5) | "average MRR per subscription" from `subscription_events` | **Drop.** This is a history average under the metric name. |
| open_tickets_status (5) | "low priority open tickets", "% open or pending" | **Fix the SQL**: `status IN ('open','pending')`. |
| gray: "mrr_cents column" sums (12 unique, not flagged) | "total mrr_cents column of contracts ..." | **Keep.** The question names the column. Stop the verbalizer from renaming it to MRR (see section 4). |

## 6. Hand review: false positives and false negatives

- **Flagged, READ.** I read the question and rule of all 50 unique flagged items, and the SQL of the
  first 42 in that listing. Clear false positives:
  **0 of 50**. Three are judgment calls where the question itself asks for a non-standard measure
  ("from refunded orders", "from canceled subscriptions", "summing MRR after each event"). The rule
  is right, and the fix is to rewrite the question.
- **Unflagged, READ.** I read 45 unflagged questions (random sample, seed 7) out of 806 unique
  questions that use metric words. False negative: **1 of 45** ("total MRR ... summing the MRR after
  each subscription event", a history sum under the metric name). That is about 2%, with a very wide
  confidence interval at n=45.
- **Deliberate exclusion, READ.** 29 MRR questions use history words (before, after, event) and read
  `subscription_events`. 27 are real history questions and are correctly excluded. 2 are name clashes
  (see the false negative above).
- **Found while reviewing, now fixed in the script.** About 10 unique false positives came from the
  `this_month` upper bound (`date_trunc(...) + INTERVAL '1 month'`), and some from ranking
  subscriptions by `mrr_cents` without SUM. Also: "open or pending" wording was missed, and revenue from plan
  tables was missed. All are fixed, and the counts above are after the fixes.

## 7. Definition gap to decide (not a training conflict)

**MEASURED.** `data/dictionaries/saas.yaml` `big_accounts` requires `status = 'active'`. CLAUDE.md says
big account = enterprise plan (no status). The yaml itself says "Assumed ... confirm this". No training
row conflicts with either version, so no rows change. Decide which definition wins and align the other
(the prompt and the eval both depend on it).

## 8. Not covered (UNVERIFIED)

- Column-level questions like "mrr_cents column" are not classified as MRR questions by design (12 rows).
- The rules read only the table names and column names they know. Subqueries are checked as
  separate SELECTs. Status filters written as `<>`, `NOT IN` or inside `OR` are treated as unknown and
  skipped, so some conflicts there would be missed. No such case appeared in the sample.
- The script does not check that the question's meaning matches the SQL beyond these metric rules.
