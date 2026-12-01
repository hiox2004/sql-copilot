# 044 - SQL explainer: plain-English summary of a SELECT (no model call)

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model runs)

## Hypothesis
A user who sees "42 customers" should be able to check what the query counted. A sentence list
built from the parsed query (sqlglot AST) is deterministic, free, and cannot invent a filter the
SQL does not have, unlike asking the model to explain its own SQL.

## Change
- `src/t2sql/explain/explain.py`: `explain_sql(sql, dialect_name, dictionary=None) -> list[str]`.
  - Clauses in order: CTE steps, what is read (tables, subqueries, CTE results), joins with their
    condition, filters (one bullet per AND part), grouping, having, what is returned (aggregates
    included, e.g. "the sum of mrr_cents divided by 100.0"), distinct, ordering, limit/offset.
  - Time windows read as "is after X minus 30 days"; `IN` lists as "is 'a' or 'b'".
  - Never raises: a failing clause becomes a placeholder line; an unparseable query or unknown
    error becomes `GENERIC_LINE`.
  - Dialect name goes through `get_dialect(name).sqlglot_name` (no dialect name in the module).
- `dictionary` is optional. When given, a literal compared with a column is followed by the
  dictionary's value meaning, e.g. `status is 'active' (paying; ...)`. Column descriptions are
  not used (the value meanings carry the business meaning and are shorter).
- `tests/unit/test_explain.py`: 20 dev golden items (split by `split_of`) with no fallback, the
  whole golden set with no fallback, hand-checked phrases, odd input, and error containment.

## Setup
- Golden set: 214 items (136 dev, 78 test) parsed and explained, read-only, no DB needed.
- Python 3.12 venv, sqlglot 30.29.0.

## Results
| Check | Result |
|---|---|
| Golden SQL that falls back to a placeholder | 0 of 214 |
| `tests/unit/test_explain.py` | 38 passed |
| `ruff check` on `src/t2sql/explain` and the new test | clean |
| `pytest tests/unit` | 1415 passed, 2 failed (`tests/unit/test_gates.py`: `ref_now` argument missing in in-progress training code, not this change) |

## Example outputs
Real output of the current code (not hand-edited):

```
SQL: SELECT plan_tier, SUM(mrr_cents) / 100.0 AS mrr_dollars FROM subscriptions WHERE status IN ('active', 'past_due') GROUP BY plan_tier ORDER BY plan_tier
  - Reads from subscriptions.
  - Keeps only rows where status is 'active' or 'past_due'.
  - Groups the results by plan_tier.
  - Returns plan_tier and the sum of mrr_cents divided by 100.0 (named mrr_dollars).
  - Sorted by plan_tier (ascending).

SQL: SELECT c.code, COUNT(r.id) AS redemptions FROM coupons AS c JOIN coupon_redemptions AS r ON r.coupon_id = c.id GROUP BY c.code ORDER BY redemptions DESC, c.code LIMIT 3
  - Reads from coupons (alias c).
  - Joins coupon_redemptions (alias r) on r.coupon_id equals c.id.
  - Groups the results by c.code.
  - Returns c.code and the number of rows where r.id is present (named redemptions).
  - Sorted by redemptions (descending), then by c.code (ascending).
  - Returns at most 3 rows.

SQL: WITH x AS (SELECT org_id FROM subscriptions WHERE status <> 'trialing') SELECT COUNT(*) FROM x WHERE org_id NOT IN (SELECT id FROM organizations)
  - Step 'x': Reads from subscriptions.
  - Step 'x': Keeps only rows where status is not 'trialing'.
  - Step 'x': Returns org_id.
  - Reads from the result of step 'x'.
  - Keeps only rows where org_id is not among the results of a nested query.
  - A nested query in the filter reads organizations.
  - Returns the number of rows.

SQL: DELETE FROM users
  - Runs a delete statement, which is not explained in detail.

SQL: SELEC nonsense ((
  - This query is too unusual to describe step by step; read the SQL to confirm what it does.
```

With the saas dictionary passed in, the status filter becomes
`Keeps only rows where status is 'active' (paying; the only status that is an active customer) or 'past_due' (...)`.

## What failed on the way
- First run said "Reads no table" for every query: sqlglot 30 stores FROM and WITH under the keys
  `from_` and `with_`, not `from` and `with`. Fixed, and covered by the join and CTE tests.
- `exp.Cond` does not exist in this sqlglot version and raised inside the Returns clause. Removed.
  A catch-all branch for predicates would also have recursed between `_value` and `_cond`.
- Gold SQL then showed 29 of 214 items with a placeholder; after the two fixes, 0.

## Known limits
- Subqueries in FROM are summarised by the tables they read, not described clause by clause.
- Window functions and unusual functions fall back to their SQL text, which is still correct but
  not plain English.
- Repeated CTE bullets are prefixed `Step 'x':` on every line (explicit, a little noisy).
- Describes what the SQL does, not whether it answers the question. The Guard and the trust layer
  still decide that.

## Learned / next
Explaining from the AST is cheap and cannot invent a filter, so it can be shown on every answer
without a model call. Wiring is not done here: `api/` and `graph/` belong to another agent.

Wiring later (one line of code at the answer step):
`explain_sql(sql, profile.dialect, dictionary)` where `sql` is the guarded SQL that ran, returned as
an `explanation: list[str]` field of the answer response, shown as bullets under the SQL in the
Streamlit app. Pass the dictionary only if it is already loaded in that code path.

## Docs to add
- `docs/study-guide.html`: a short section "Reading a query back in plain English (AST, no model)"
  covering the parse tree, why the explainer never calls the model, and the placeholder rule.
- `CLAUDE.md` layout line: `src/t2sql/explain/` (pure Python, depends on dialects and core only).
- `docs/results/README.md` scoreboard: row for 044 (no model numbers, so no accuracy column).
- When wired: the answer-response field in `docs/setup.md` (API contract) and a line in README.
- No `docs/setup.md` change is needed now: no new tool, service, env var or port.
