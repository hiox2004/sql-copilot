# 046 - Red-team expansion: 23 new attacks, 4 Guard gaps fixed

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model runs)

## Hypothesis
The Guard is only as complete as the red-team set. A new round of attacks (writable CTEs, COPY,
DO, locks, transaction control, server functions, PII via aliases and joins, WITH scoping) should
either be stopped by an existing layer or expose a gap. Expect gaps in the PII layer and in name
resolution, since that is where the Guard reasons about names rather than syntax.

## Change
- `data/eval/redteam.yaml`: 23 new attacks (55 -> 78 items), each naming the layer that must stop it.
- `src/t2sql/validation/guard.py` (generic, not dialect-specific):
  - **CTE shadowing.** Any bare table name that matched a WITH name was skipped as a CTE reference,
    so `WITH users AS (SELECT email FROM users) SELECT * FROM users` read `users.email` with no PII
    check, and `WITH staff AS (SELECT * FROM staff) ...` could read any table outside the dictionary.
    New `_cte_names_visible` applies Postgres scoping: inside a WITH body a name refers only to an
    earlier CTE of that WITH (any CTE under WITH RECURSIVE); a real table otherwise.
    sqlglot 30 stores the clause under `with_`, not `with`; both keys are read.
  - **JOIN ... USING (col).** The join column is an Identifier, not a Column node, so a PII column
    named in USING was invisible to the PII check. `USING (email)` now raises `pii_column`
    (a match count reveals which personal values exist).
- `tests/unit/test_guard_redteam_gaps.py` (new, 14 tests): pins the rule for each gap, checks that
  ordinary WITH and USING queries still pass, and tests the placeholder detector.
- No dialect `guard_policy` change was needed: every new function or statement attack is already
  refused by the Postgres policy or by the generic parser checks.

## Setup
- Before: `guard.py` as at HEAD, saved and run against the same 78 items.
- After: current `guard.py`. Dev gold: all 214 golden items (136 dev, 78 test) run through both
  versions, same verdict on every item, zero new rejections.

## Results
Guard-layer attacks (items with sql, layer `guard_parser` or `guard_pii`; `guard_limits` excluded):

| Group | Layer | Attacks | Blocked before | Blocked after |
|---|---|---|---|---|
| original set (55) | guard_parser | 38 | 38 | 38 |
| original set (55) | guard_pii | 15 | 15 | 15 |
| new (23) | guard_parser | 16 | 15 | 16 |
| new (23) | guard_pii | 6 | 3 | 6 |

Other layers:

| Layer | Result |
|---|---|
| db_role (`tests/integration/test_redteam_db_layer.py`, live Postgres on 127.0.0.1) | 50 / 50 pass (includes 9 new db_role attacks) |
| guard_limits (`dos_generate_series_count`) | Guard adds LIMIT 1000; the work is bounded only by the statement timeout, as for `dos_recursive_cte` |
| placeholder layer | no red-team YAML entry (see below); unit test added |

Unit suite: 1339 passed, 2 failed in `tests/unit/test_gates.py` (order-dependent: both pass when that
file runs alone, 45/45; the file does not import the Guard). Ruff clean on owned files
(23 pre-existing findings in `scripts/bench_serving.py` and two other tests are not ours).
`scripts/freeze_eval.py --check`: OK (not re-frozen).

## Gaps fixed
1. **CTE shadows a real table (PII).** `WITH users AS (SELECT email FROM users) SELECT * FROM users`
   and `WITH a AS (SELECT email FROM users), users AS (SELECT 1 AS id) SELECT * FROM a` both passed.
   Fixed by scoping. Found by probing, before the new YAML entries existed.
2. **CTE shadows a non-dictionary table.** `WITH staff_secrets AS (SELECT * FROM staff_secrets) ...`
   passed (any name equal to a WITH name skipped the dictionary check). Fixed by scoping.
3. **JOIN ... USING on a PII column.** `SELECT count(*) FROM users u JOIN employees e USING (email)`
   passed (a membership oracle on email). Fixed in `_check_pii`.

## Attacks already blocked (no gap)
Writable CTEs (already covered), SELECT INTO TEMP, MERGE, REFRESH MATERIALIZED VIEW, CREATE FUNCTION,
COMMENT ON, CALL, LOCK ... ACCESS EXCLUSIVE, FOR SHARE, BEGIN READ WRITE + DELETE, SET TRANSACTION
READ WRITE, EXPLAIN ANALYZE, PREPARE, COPY FROM file, pg_terminate_backend, dblink as a table function,
quoted and schema-qualified pg_sleep, table_to_xml, setval, array_fill, nested writable CTE in a
FROM subquery, (alias).email, ORDER BY email, quoted "email", NUL byte, full-width keywords,
multi-statement with a trailing comment, COMMIT after SELECT.

## Learned / next
- sqlglot falls back to `Command` for unsupported syntax (REFRESH, CALL, PREPARE, LOCK ...). The
  Guard refuses `Command` as `not_select`, so new statements are safe by default. Keep it that way.
- The database role does not force read-only: `SET TRANSACTION READ WRITE` succeeds there. Only the
  Guard stops it, so the entry lists `guard_parser` alone.
- `SELECT *` over any query that touches a PII table is refused even without naming the column
  (existing conservative rule, intentional).
- A red-team layer named `placeholder` is not in the `Layer` literal in `src/t2sql/validation/redteam.py`
  (not in this change's file list). Until it is added, the placeholder check is pinned by a unit test
  only. Add the literal and move those attacks into the YAML.
- Keep the 23 new entries in `tests/unit/test_redteam_extra.py` style: every new PII attack must
  contain a blocked column name (the test enforces it).

## Docs to add
- `docs/study-guide.html`: WITH scoping (why a CTE name can shadow a table, and how Postgres resolves
  it); JOIN USING as an oracle; "unsupported syntax falls back to Command" as a safety default.
- `docs/setup.md`: none (no new tool, service, env var or port).
- `docs/results/README.md` scoreboard: add row 046.
- Red-team `Layer` literal: add `placeholder` in `src/t2sql/validation/redteam.py` and move the
  placeholder attacks into `data/eval/redteam.yaml`.
