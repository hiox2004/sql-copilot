# 052 - Guard over-blocks (L1) and REF_NOW override warning (L2)

Status: fixed in the working tree, not committed. Date: 2026-12-01. Follows the review notes in 048.

## L1a, reused alias in sibling scopes (`validation/guard.py`)
- Before: one flat alias map; the same alias for two tables anywhere in the query was refused.
- Now: each alias use records its own SELECT scope and the SELECTs enclosing it. Two uses of one
  alias for different tables are refused only when they can see each other (same scope, or one
  nested in the other). A WITH clause opens its own scope, so a CTE body does not count as nested
  in the outer query.
- The column checks still use the flat map, but each key holds every table it may name. A PII
  column reached through a reused sibling alias is still refused.

## L1b, bare `*` with a PII table elsewhere (`validation/guard.py`)
- Before: any `*` was refused when any PII table appeared in the query.
- Now: a bare `*` is refused only when its own SELECT's FROM clause (FROM, JOIN, LATERAL) reads a
  PII table, directly, through a derived table, or through a WITH name (followed to its body).
  WHERE, select-list and other subqueries do not change what `*` returns. `alias.*` is judged by
  the tables that alias names.
- Trade-off: a derived table or CTE that reads a PII table is refused even if it only selects
  safe columns (`SELECT * FROM (SELECT count(*) FROM users) q` is refused). This is conservative
  on purpose.

## L2, REF_NOW override (`core/config.py`)
- REF_NOW still overrides the profile date for every profile. When it differs from the active
  profile's `ref_now`, a warning is logged naming both values and the profile. Equal values, a
  blank value and a missing timezone behave as before.

## Tests
- `tests/unit/test_guard_scope.py` (new, 34 cases): allowed sibling aliases, allowed stars, still
  refused ambiguity, PII through reused aliases, `*` over PII in every shape, entry 046 CTE and
  JOIN USING cases.
- `tests/unit/test_config_ref_now.py` (new, 6 cases): warning text, no warning when equal or blank,
  Northwind case, timezone still required.

## Checks run
- Guard, red-team, placeholder, config and profile-ref-now unit files: 309 passed. All 80 red-team
  items still blocked (the DB-layer integration tests were not run; they need the database).
- Golden SQL (all 214 items through `guard_sql`): verdicts before and after are identical, 0 newly
  rejected.
- `ruff check` on the owned files: clean. `ruff format --check` flags one pre-existing line in
  guard.py (the unicode_escape message, line 80, not changed here).
- `scripts/freeze_eval.py --check`: OK (not re-frozen).
- `api/main.py` not edited. Its `_sql_selects_pii` second layer is unchanged and still fails closed.
