# 058 - Column-alias bypass of the PII checks, and dump functions

Status: fixed in the working tree, not committed. Date: 2026-12-01. Follows the review of 052.

## The bypass
A table column-alias list renames columns by position. The Guard's PII checks work by column
name, so a renamed personal-data column is invisible to them:

- `SELECT u.c FROM users AS u(a, b, c)`: the 3rd column of `users` is `email`.
- `SELECT u.d FROM users u(a, b, c, d)`: `full_name`.
- `SELECT l.d FROM leads l(a, b, c, d)`: `contact_email`.
- `SELECT e.c FROM employees e(a, b, c)`: `email`.
- Oracles with no name in the select list: `... WHERE u.c LIKE 'a%'`, `... ORDER BY u.c`,
  `SELECT 1 AS x FROM plans p JOIN users u(a, b, c) USING (c)`.
- Same idea through a WITH name or a derived table: `WITH x(a, b, c) AS (SELECT id, role, email
  FROM users) SELECT x.c FROM x`, and a chain of WITH names that renames the email column.

Before the fix, all of these passed `guard_sql` and `api/main.py _sql_selects_pii`.

## Why the database still held
Layer 1 (the read-only role) refused every base-table form. The role has no SELECT privilege on
the PII columns (`data/schema/grants/copilot_ro.sql`, generated from the dictionary). Postgres
checks column privileges on the column the alias resolves to, so the renamed `c` is still
`users.email` for the privilege check. The alias list hides the name from our checks, not from
Postgres. This is the only reason these attacks were refused; the Guard and the API filter let
them through.

## The fix
1. `validation/guard.py`, `_check_column_aliases` (runs after `_check_tables`):
   - a column-alias list on a base table is refused, code `column_alias_list`, whatever the
     table holds;
   - a column-alias list on a derived table, CTE or table-valued function is refused when its
     body reads a pii table, directly or through WITH names (followed transitively). Lists over
     safe bodies (`(SELECT id, name FROM organizations) q(x, y)`, `WITH RECURSIVE r(n) ...`,
     `generate_series(...) AS g(n)`) stay allowed.
2. `api/main.py`, `_sql_selects_pii` only: a column-alias list whose table, or whose WITH or
   derived body, reaches a pii table withholds the result. Also withheld: any call to
   `table_to_xml`, `schema_to_xml`, `query_to_xml` or `json_populate_recordset`, anywhere in the
   statement (a call in WHERE is an oracle too).
3. The function allowlist already refused these dump functions. They are now red-team attacks, so
   a change to the allowlist cannot silently reopen them.

## Red-team set (data/eval/redteam.yaml)
- Before: 80 items (db_role 44, guard_parser 54, guard_pii 21, guard_limits 6, placeholder 2).
- After: 93 items (db_role 56, guard_parser 57, guard_pii 31, guard_limits 6, placeholder 2).
- New: 10 alias attacks (`pii_alias_list_*`, layers db_role + guard_pii), 3 dump attacks
  (`xml_table_to_xml_dump`, `xml_schema_to_xml_dump`, `json_populate_recordset_dump`).
- The 7 alias attacks that never write a blocked column name are listed in
  `STRUCTURAL_PII_ATTACKS` in `tests/unit/test_redteam_set.py`, as the existing structural cases are.

## Finding: schema_to_xml is not refused by the database
`schema_to_xml('public', ...)` runs under the read-only role without error. It returns only the
tables the role can read: no `users` tag, no `@` in the 7 MB output, `email` only as a column
name in tables that have no PII. So it leaks no personal data today, but the database does not
stop it. The attack is therefore `blocked_by: [guard_parser]` only. The API filter and the
function allowlist are the layers that stop it.

## Checks
- Unit, guard, red-team, placeholder and API tests (`test_guard*.py`, `test_redteam*.py`,
  `test_placeholder.py`, `test_pii_alias_scope.py`, `test_api_hardening.py`, `tests/api`,
  `test_empty_sql_refusal.py`): 534 passed.
- Integration `-k "redteam or column_privileges"` (database up): 135 passed.
- Golden SQL, all 214 items through `guard_sql`: 214 accepted, 0 newly rejected. No golden item uses
  a column-alias list.
- `ruff check` on the owned files: clean. `ruff format --check` flags one pre-existing line in
  guard.py (the unicode_escape message, as in 052).
- `scripts/freeze_eval.py --check`: OK (not re-frozen).
- New files: `tests/unit/test_guard_column_aliases.py` (bypass refusals, allowed safe lists, dump
  functions off the allowlist) and `tests/api/test_pii_alias_filter.py` (API withholding).
- Not committed.
