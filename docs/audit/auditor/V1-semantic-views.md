# V1: semantic views (friendly layer) and equivalence check

Date: 2026-11-23. Pinned date 2026-11-05 12:00 UTC. Money in dollars.

## What was built

| File | Purpose |
|---|---|
| `data/schema/50_semantic_views.sql` | Five views: `v_revenue`, `v_mrr`, `v_customers`, `v_churn_events`, `v_ticket_resolution`. Comments on every view and column. No pii columns. |
| `data/schema/99_checks.sql` | 13 new checks (section "semantic views"). All 51 checks pass on the live DB. |
| `data/schema/grants/copilot_ro.sql` | Regenerated: adds SELECT on the five views for `copilot_ro`. Only additions. |
| `data/dictionaries/saas_sem.yaml` | Copy of `saas.yaml`: the 36 raw tables + the 5 views (41 tables). Only the view block and four raw descriptions differ. Metrics unchanged. |
| `data/profiles/saas_sem.yaml` | Profile `saas_sem`, same DB, `include_views: true`. |
| `src/t2sql/core/profile.py`, `dialects/postgres/introspect.py`, `dialects/postgres/__init__.py`, `dialects/base.py` | Opt-in `include_views` (default false). Plain runs are unchanged. |
| `scripts/gen_column_grants.py` | Also grants the views (needed on a fresh volume, where the grants file REVOKEs everything after the views are created). |
| `scripts/run_rag_eval.py` | `--profile` option (default `saas`, labels unchanged for saas). |
| `tests/unit/test_semantic_layer.py`, `tests/unit/test_run_rag_eval.py` | New unit tests. |

## View definitions (summary)

- `v_revenue`: succeeded payments. Order payments take `org_id` from `orders`; invoice payments from `invoices -> subscriptions`. `amount_usd = amount_cents / 100.0`. `source` = `order` or `invoice`. 1762 rows.
- `v_mrr`: subscriptions with status `active` or `past_due`. `mrr_usd = mrr_cents / 100.0`.
- `v_customers`: one row per organization (150). Primary subscription = first of active, past_due, trialing, canceled, then latest `started_at`, then highest `id`. `mrr_usd` sums all active and past_due subscriptions of the org (0 if none). Flags come from the primary subscription. Today every org has exactly one subscription (check 99 "more than one subscription" = 0).
- `v_churn_events`: subscriptions with status `canceled`; `mrr_lost_usd`. 27 rows.
- `v_ticket_resolution`: tickets with `resolved_at` not null (resolved or closed); `hours_to_resolve`. 664 rows.

Live-DB facts used to settle the rules: 150 subscriptions, 150 distinct orgs (no org has two). Payments: 1762 succeeded, 958 order payments, 1117 invoice payments (no payment has both).

## Equivalence: view SQL vs raw reference SQL

Raw reference SQL is the one in `docs/audit/manual/001-manual-cases.md` (cases C1, C3, C7, C9, C4). Both sides were run on the live DB as `copilot_ro` and compared with `t2sql.core.result_compare.results_match` (the official scorer).

| # | Question | Raw result | View result | Match |
|---|---|---|---|---|
| a | Top 5 countries by revenue, with paying orgs | 5 rows: DE 656,338 (20), IN 570,987 (29), UK 389,825 (27), BR 366,397 (19), US 349,293 (23) | same 5 rows | PASS |
| b | Churned customers in last 30 days by tier, MRR lost | enterprise 6 / 30,000; free 2 / 0; pro 6 / 554 | same | PASS |
| c | Monthly revenue Jun to Nov 2026 with change | 06 156,755; 07 192,026 (+35,271); 08 186,393; 09 197,543; 10 215,520; 11 58,515 (partial) | same | PASS |
| d | Avg MRR per customer by industry, industries with more than 5 customers | health 14 / 1,515.14; logistics 18 / 1,293.44; media 26 / 1,201.96; education 19 / 985.89; fintech 18 / 944.11; retail 17 / 883.24 | same | PASS |
| e | Biggest customer per country by revenue | US Org 131 235,110; DE Org 148 165,720; BR Org 86 148,200; UK Org 30 141,440; IN Org 108 111,535; CA Org 13 101,309 | same | PASS |

All five match the figures in the manual-cases document.

### View SQL used

(a) Top 5 countries
```sql
SELECT c.country, SUM(r.amount_usd) AS revenue_usd, COUNT(DISTINCT r.org_id) AS paying_orgs
FROM v_revenue r JOIN v_customers c ON c.org_id = r.org_id
GROUP BY c.country ORDER BY revenue_usd DESC LIMIT 5
```

(b) Churn, last 30 days
```sql
SELECT plan_tier, COUNT(DISTINCT org_id) AS churned_customers, SUM(mrr_lost_usd) AS mrr_lost_usd
FROM v_churn_events
WHERE canceled_at >= TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '30 days'
  AND canceled_at <= TIMESTAMPTZ '2026-11-05 12:00:00+00'
GROUP BY plan_tier ORDER BY plan_tier
```

(c) Monthly revenue
```sql
WITH m AS (
  SELECT date_trunc('month', v.paid_at AT TIME ZONE 'UTC') AS month, SUM(v.amount_usd) AS revenue_usd
  FROM v_revenue v
  WHERE v.paid_at >= TIMESTAMPTZ '2026-06-01 00:00:00+00' AND v.paid_at <= TIMESTAMPTZ '2026-11-05 12:00:00+00'
  GROUP BY 1)
SELECT to_char(month,'YYYY-MM') AS month, revenue_usd, revenue_usd - LAG(revenue_usd) OVER (ORDER BY month) AS change_usd
FROM m ORDER BY month
```

(d) Average MRR per customer by industry
```sql
SELECT industry, COUNT(*) AS customers, ROUND(AVG(mrr_usd), 2) AS avg_mrr_usd
FROM v_customers WHERE is_paying
GROUP BY industry HAVING COUNT(*) > 5 ORDER BY avg_mrr_usd DESC
```

(e) Biggest customer per country
```sql
WITH r AS (
  SELECT c.country, c.name, SUM(v.amount_usd) AS revenue_usd
  FROM v_revenue v JOIN v_customers c ON c.org_id = v.org_id
  GROUP BY c.country, c.org_id, c.name),
k AS (SELECT *, RANK() OVER (PARTITION BY country ORDER BY revenue_usd DESC) AS rk FROM r)
SELECT country, name, revenue_usd FROM k WHERE rk = 1 ORDER BY revenue_usd DESC LIMIT 8
```

The Guard (`guard_sql`, profile `saas_sem`) accepts all five and all 214 golden items (0 refused).

## Verification of access

- `copilot_ro` can SELECT all five views.
- `copilot_ro` is denied `users` and `employees` (pii columns and tables), and cannot INSERT into a view.
- The Guard refuses `SELECT email FROM users` under `saas_sem` (`pii_column`).
- Dictionary `saas_sem` vs live DB (introspected with views): 41 tables, every table and column exists, no table missing either way.

## How to run with `saas_sem`

- SQL try-out: `python scripts/run_sql.py --profile saas_sem "SELECT ... FROM v_revenue ..."`
- Eval: `python scripts/run_rag_eval.py --profile saas_sem --mode all --split dev` (label gets a `_saas_sem` suffix unless `--label` is given). Expected golden rows still come from the raw golden SQL: the Guard for those uses the `saas_sem` table list, which is a superset of the raw one, so they pass.
- Model SQL is guarded against the `saas_sem` dictionary, so it may use views or raw tables.
- API: NOT switchable. `api/main.py` hard-codes `data/profiles/saas.yaml` (line 75). Running the API on `saas_sem` needs a one-line profile choice (for example an env var) in `api/main.py`. Not changed here because that file already has uncommitted edits from another change.

## Risks

1. Prompt size: `saas_sem` shows 41 tables in the prompt, not 36. The serving context is 4096 tokens (`LLM_CONTEXT_TOKENS`). Check that `--mode all` still fits before reading any score. Retrieval mode is less affected.
2. Eval numbers under `saas_sem` are a different experiment (a different prompt) and must get their own `docs/results` entry. Do not compare them to the frozen saas baselines.
3. The views are not in the frozen eval (`eval/FROZEN.json` hashes `saas.yaml` and `saas.yaml` profile only). `--check` stays OK.
4. `v_customers` assumes one subscription per org. A check fails if that ever changes, so the rule is visible.
5. Nothing was run against a model (no GPU, no model calls, per the brief).
