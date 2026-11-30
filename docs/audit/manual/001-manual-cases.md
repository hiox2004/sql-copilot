# Manual test cases (2026-11-23)

Purpose: complex natural-language questions with a **reference SQL that was run on the database** and its expected output. Compare these by hand: ask the UI, run the reference SQL in pgAdmin, compare the rows.

Rules for reading them: pinned date is 2026-11-05 12:00 UTC; money in dollars; revenue = succeeded payments from orders and invoices; MRR = active + past_due. The reference SQL was written by the builder (the orchestrator), so these are **probe cases, not an independent audit**. Answers below are from the live API (model Qwen3-4B Q4_K_M, 3 retrieved examples, pipeline defaults), one run each. Raw: `api_answers_2026-11-23.json`. Reference outputs are MEASURED (run via scripts/run_sql.py).

## Scoreboard
| Case | Type | Verdict |
|---|---|---|
| C1 | Multi-source revenue + join + top-N | FAIL |
| C2 | Fan-out trap: per-tier MRR plus tickets | FAIL |
| C3 | Time window + cents/dollars | FAIL |
| C4 | Window function: top customer per country | FAIL |
| C5 | Anti-join: no login in 30 days | FAIL |
| C6 | Ratio / percentage per group | PASS |
| C7 | Monthly series + LAG change | FAIL |
| C8 | Business metric: MRR split and share | PARTIAL |
| C9 | HAVING + average of per-customer sums | FAIL |
| C10 | Date window + average duration | FAIL (disputed) |
| C11 | Ambiguous term: big account | PARTIAL |

1 pass, 2 partial, 8 fail of 11. These questions are deliberately harder than the average dev item (dev: about 79% correct), so this is a stress test, not an estimate of everyday accuracy. n=11, one run, no interval worth quoting.

## Patterns worth fixing (from these 11)
1. **Revenue definition** (C1, C7): the model uses invoices only. Fix lever: put the revenue definition (orders and invoices, succeeded) into the retrieved context for revenue questions, or add a definition check that flags revenue SQL touching only one source.
2. **Cents vs dollars** (C3): value left in cents under a dollars column name. Fix lever: a result check for money columns named dollars/usd without a /100.
3. **Active vs paying** (C8, C9, C11): MRR statuses are mixed up. Fix lever: the definition checker (W2) can flag MRR queries that filter active only.
4. **Shape errors** (C4, C5, C11): count instead of a list, ids instead of names, no per-group ranking. Fix lever: more window and anti-join examples in the store.
5. **Unparseable SQL** (C2): a literal backslash-n from the model; safe but unhelpful. Fix lever: normalise escaped newlines before parsing (cheap and safe).

None of the 8 failures was flagged by the product: every wrong answer looked confident. The consistency check (entry 029) is not wired in yet.

## Cases
### C1 - Multi-source revenue + join + top-N  [FAIL]
**Ask:** Which 5 countries bring in the most revenue, and how many paying organizations are in each?

**Reference SQL**
```sql
WITH pay AS (SELECT p.amount_cents, COALESCE(o.org_id, s.org_id) AS org_id FROM payments p LEFT JOIN orders o ON o.id=p.order_id LEFT JOIN invoices i ON i.id=p.invoice_id LEFT JOIN subscriptions s ON s.id=i.subscription_id WHERE p.status='succeeded')
SELECT org.country, SUM(pay.amount_cents)/100.0 AS revenue_usd, COUNT(DISTINCT pay.org_id) AS paying_orgs FROM pay JOIN organizations org ON org.id=pay.org_id GROUP BY org.country ORDER BY revenue_usd DESC LIMIT 5
```
**Expected output:** DE 656,338 / IN 570,987 / UK 389,825 / BR 366,397 / US 349,293 (paying orgs 20 / 29 / 27 / 19 / 23)
**Product returned:** DE 595,033 (12) / IN 456,957 (20) / UK 291,455 (16) / BR 280,062 (14) / US 272,118 (10)
**Why:** Used invoice payments only. Our definition is revenue = succeeded payments from orders AND invoices. Right countries, wrong amounts and counts.

### C2 - Fan-out trap: per-tier MRR plus tickets  [FAIL]
**Ask:** For each plan tier, how many paying organizations (active or past due) do we have, what is their total MRR, and how many open or pending tickets do those organizations have?

**Reference SQL**
```sql
WITH sub AS (SELECT plan_tier, org_id, status, mrr_cents FROM subscriptions WHERE status IN ('active','past_due')), tk AS (SELECT org_id, COUNT(*) AS n FROM support_tickets WHERE status IN ('open','pending') GROUP BY org_id)
SELECT s.plan_tier, COUNT(DISTINCT s.org_id) AS customers, SUM(s.mrr_cents)/100.0 AS mrr_usd, (SELECT COUNT(*) FROM support_tickets t WHERE t.status IN ('open','pending') AND t.org_id IN (SELECT org_id FROM sub s2 WHERE s2.plan_tier=s.plan_tier)) AS open_tickets FROM sub s GROUP BY s.plan_tier ORDER BY mrr_usd DESC
```
**Expected output:** enterprise 21 / 122,500 / 21; pro 44 / 3,986 / 67; free 47 / 0 / 88
**Product returned:** No answer: 'Could not produce a safe, valid query' (the SQL had a literal backslash-n and would not parse)
**Why:** A formatting bug in the model output, caught safely by the Guard. Safe, but unhelpful. The assumptions it listed were right.

### C3 - Time window + cents/dollars  [FAIL]
**Ask:** How many customers churned in the last 30 days by plan tier, and how much MRR did we lose?

**Reference SQL**
```sql
SELECT plan_tier, COUNT(DISTINCT org_id) AS churned_customers, SUM(mrr_cents)/100.0 AS mrr_lost_usd FROM subscriptions WHERE status='canceled' AND canceled_at >= TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '30 days' AND canceled_at <= TIMESTAMPTZ '2026-11-05 12:00:00+00' GROUP BY plan_tier ORDER BY plan_tier
```
**Expected output:** enterprise 6 / 30,000; free 2 / 0; pro 6 / 554
**Product returned:** enterprise 6 / 3,000,000; free 2 / 0; pro 6 / 55,400 (column named mrr_lost_dollars)
**Why:** Counts are right but the MRR is still in cents, 100 times too big, under a column named dollars. This is the dangerous kind: it looks plausible.

### C4 - Window function: top customer per country  [FAIL]
**Ask:** For each country, who is our single biggest customer by revenue? Show country, customer name and revenue.

**Reference SQL**
```sql
WITH pay AS (SELECT p.amount_cents, COALESCE(o.org_id, s.org_id) AS org_id FROM payments p LEFT JOIN orders o ON o.id=p.order_id LEFT JOIN invoices i ON i.id=p.invoice_id LEFT JOIN subscriptions s ON s.id=i.subscription_id WHERE p.status='succeeded'), r AS (SELECT org.country, org.name, SUM(pay.amount_cents)/100.0 AS revenue_usd FROM pay JOIN organizations org ON org.id=pay.org_id GROUP BY org.country, org.id, org.name), k AS (SELECT *, RANK() OVER (PARTITION BY country ORDER BY revenue_usd DESC) AS rk FROM r) SELECT country, name, revenue_usd FROM k WHERE rk=1 ORDER BY revenue_usd DESC LIMIT 8
```
**Expected output:** US Org 131 235,110; DE Org 148 165,720; BR Org 86 148,200; UK Org 30 141,440; IN Org 108 111,535; CA Org 13 101,309 (one row per country)
**Product returned:** Top 10 rows overall, several per country (IN Org 114 10,000 ...)
**Why:** Wrong join (payments.invoice_id joined to subscriptions.id), no per-country ranking. Wrong shape and wrong numbers.

### C5 - Anti-join: no login in 30 days  [FAIL]
**Ask:** Which enterprise customers with an active subscription have not had a successful login in the last 30 days?

**Reference SQL**
```sql
SELECT o.id, o.name FROM organizations o WHERE EXISTS (SELECT 1 FROM subscriptions s WHERE s.org_id=o.id AND s.plan_tier='enterprise' AND s.status='active') AND NOT EXISTS (SELECT 1 FROM login_events l JOIN users u ON u.id=l.user_id WHERE u.org_id=o.id AND l.success AND l.occurred_at >= TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '30 days') ORDER BY o.id
```
**Expected output:** 6 organizations: Org 11, 13, 73, 129, 131, 148
**Product returned:** One number: 20
**Why:** Returned a count instead of the list, and the login filter sits in a LEFT JOIN without 'no login' logic, so the 20 is wrong too.

### C6 - Ratio / percentage per group  [PASS]
**Ask:** What percentage of payments failed or were refunded for each payment method, worst first?

**Reference SQL**
```sql
SELECT method, COUNT(*) AS payments, ROUND(100.0*COUNT(*) FILTER (WHERE status IN ('failed','refunded'))/COUNT(*),1) AS bad_pct FROM payments GROUP BY method ORDER BY bad_pct DESC
```
**Expected output:** paypal 204 / 18.6; card 1286 / 18.5; bank_transfer 585 / 6.3
**Product returned:** paypal 18.63; card 18.51; bank_transfer 6.32
**Why:** Right values (different rounding and no count column, both fine).

### C7 - Monthly series + LAG change  [FAIL]
**Ask:** Show monthly revenue from June 2026 up to now, with the change in dollars from the previous month.

**Reference SQL**
```sql
WITH m AS (SELECT date_trunc('month', p.paid_at AT TIME ZONE 'UTC') AS month, SUM(p.amount_cents)/100.0 AS revenue_usd FROM payments p WHERE p.status='succeeded' AND p.paid_at >= TIMESTAMPTZ '2026-06-01 00:00:00+00' AND p.paid_at <= TIMESTAMPTZ '2026-11-05 12:00:00+00' GROUP BY 1) SELECT to_char(month,'YYYY-MM') AS month, revenue_usd, revenue_usd - LAG(revenue_usd) OVER (ORDER BY month) AS change_usd FROM m ORDER BY month
```
**Expected output:** 2026-06 156,755 / 2026-07 192,026 (+35,271) / 08 186,393 / 09 197,543 / 10 215,520 / 11 58,515 (partial month)
**Product returned:** 06 121,610 / 07 152,596 (+30,986) / 08 150,383 / 09 147,743 / 10 150,720 ...
**Why:** Same revenue-definition error as C1 (invoices only). The LAG logic itself is right. Note November is a partial month.

### C8 - Business metric: MRR split and share  [PARTIAL]
**Ask:** What is our MRR right now, how much of it is from past-due subscriptions, and what share is that?

**Reference SQL**
```sql
SELECT SUM(mrr_cents)/100.0 AS total_mrr_usd, SUM(mrr_cents) FILTER (WHERE status='past_due')/100.0 AS past_due_mrr_usd, ROUND(100.0*SUM(mrr_cents) FILTER (WHERE status='past_due')/SUM(mrr_cents),1) AS past_due_pct FROM subscriptions WHERE status IN ('active','past_due')
```
**Expected output:** total MRR 126,486; past-due 3,900; share 3.1%
**Product returned:** active 122,586; past-due 3,900; share 3.08%
**Why:** Past-due and share are right, but there is no total MRR column. It gave active-only where the question asked for MRR.

### C9 - HAVING + average of per-customer sums  [FAIL]
**Ask:** Which industries have more than 5 customers, and what is the average MRR per customer in each?

**Reference SQL**
```sql
WITH per_org AS (SELECT org_id, SUM(mrr_cents) AS mrr FROM subscriptions WHERE status IN ('active','past_due') GROUP BY org_id) SELECT o.industry, COUNT(*) AS customers, ROUND(AVG(per_org.mrr)/100.0,2) AS avg_mrr_usd FROM per_org JOIN organizations o ON o.id=per_org.org_id GROUP BY o.industry HAVING COUNT(*) > 5 ORDER BY avg_mrr_usd DESC
```
**Expected output:** health 14 / 1,515.14; logistics 18 / 1,293.44; media 26 / 1,201.96; education 19 / 985.89; fintech 18 / 944.11; retail 17 / 883.24
**Product returned:** health 2,079.60; logistics 1,340.93; media 1,201.96; fintech 1,115.13; education 1,037.94; retail 883.24
**Why:** Used active only (dropped past_due, which counts toward MRR) and averaged per subscription, not per customer. Same industries, wrong averages.

### C10 - Date window + average duration  [FAIL (disputed)]
**Ask:** What is the average time to resolve tickets in hours by category, for tickets created in the last 90 days?

**Reference SQL**
```sql
SELECT category, COUNT(*) AS resolved_tickets, ROUND(AVG(EXTRACT(EPOCH FROM (resolved_at - created_at))/3600)::numeric,1) AS avg_hours FROM support_tickets WHERE resolved_at IS NOT NULL AND created_at >= TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '90 days' GROUP BY category ORDER BY category
```
**Expected output:** billing 95 / 60.6 h; bug 81 / 58.0; feature_request 80 / 58.3; how_to 69 / 55.6
**Product returned:** billing 59.2; bug 56.2; feature_request 55.9; how_to 56.2
**Why:** Filtered status = resolved only, dropping closed tickets that also have a resolved_at. Our reference counts every ticket with resolved_at. Reasonable people could argue; this is an ambiguity probe too.

### C11 - Ambiguous term: big account  [PARTIAL]
**Ask:** Show our 5 biggest accounts and what they pay.

**Reference SQL**
```sql
SELECT o.name, s.status, s.mrr_cents/100.0 AS mrr_usd FROM subscriptions s JOIN organizations o ON o.id=s.org_id WHERE s.plan_tier='enterprise' AND s.status IN ('active','past_due') ORDER BY s.mrr_cents DESC LIMIT 5
```
**Expected output:** Org 108 10,000; Org 147 9,500; Org 86 9,500; Org 142 9,000; Org 30 8,500 (147 and 86 tie)
**Product returned:** org_id 108 / 86 / 147 / 142 / 30 with the same amounts (active only)
**Why:** Right accounts and amounts, but it shows ids not names, and the tie order differs. It stated its assumption (enterprise, active), which is good.

---

## Second pass (2026-11-24): hand-written example store added, new pipeline code

Setup: same 11 questions through the live API. `EXAMPLES_STORE` = `examples_b1.jsonl` plus `examples_hand.jsonl` (98 hand-verified examples written WITHOUT access to this file and filtered against it). The API code was also newer (trust fields, ambiguity check on, TRUST_SAMPLES=0). One run each; raw: `api_answers_2026-11-24_hand_store.json`. C1, C2, C7, C8 were asked again once because the first attempt hit a busy API or a clock jump (laptop sleep); the second attempt is the one recorded.

| Case | Pass 1 | Pass 2 | What the product returned in pass 2 |
|---|---|---|---|
| C1 revenue by country | Fail | Fail (no answer) | SQL error: column must appear in GROUP BY; the repair loop did not fix it |
| C2 per-tier MRR and tickets | Fail | Fail (no answer) | Same parse failure as pass 1: the model wrote a literal backslash-n into its SQL |
| C3 churn and MRR lost | Fail (cents) | **Pass** | 30,000 / 554 correct; the definition checker raised a FALSE flag ("MRR includes canceled") |
| C4 top customer per country | Fail | Fail | Zero rows: it filtered orders on status 'completed', which does not exist |
| C5 enterprise, no recent login | Fail (a count) | **Pass** | The 6 right organization names |
| C6 failure rate per method | Pass | Pass | Unchanged |
| C7 monthly revenue and change | Fail | Fail | Still invoices only; the change column was computed from cents, so it shows 0.0 |
| C8 MRR split and share | Partial | Partial | Unchanged (active-only instead of total) |
| C9 average MRR per customer | Fail | Fail | Still active-only; this time the trust layer flagged it ("MRR counts only active; past_due should count") |
| C10 average hours to resolve | Fail (disputed) | Partial | Right averages, but no category column |
| C11 biggest accounts | Partial | Fail | Ranked by total revenue and ignored the enterprise definition |

Tally: pass 1 was 1 pass / 2 partial / 8 fail; pass 2 is 3 pass / 2 partial / 6 fail. This is one run per question on 11 hand-picked hard questions, so the change is encouraging, not established. Greedy decoding makes repeat runs nearly deterministic, so the difference most likely comes from the changed prompt (examples), but pipeline code also changed, so the cause is not isolated.

What the trust layer did in pass 2: all answers were "check this" (agreement not measured). It raised a correct hard flag on C9, a false hard flag on C3, and a soft "no rows" flag on C4.
