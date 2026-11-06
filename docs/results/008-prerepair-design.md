# 008: Deterministic column pre-repair (design, unmeasured)

Status: module, unit tests and pipeline wiring written (see Wiring status below; the earlier "not wired" line was wrong). Hit rate not measured.

## What it does
`validation/prerepair.py: prerepair(...)` renames one mistyped column when the database says it
does not exist and exactly one non-pii column of the tables the query uses clears a difflib
ratio of 0.8 (singular/plural and `_at`/`_date` swaps are tried). The `_cents`/`_amount` swaps were REMOVED (see Lesson below).
It returns the rewritten SQL or None. The rewrite is checked on the sqlglot tree before it is
returned, so nothing else in the query can change.

## Where it plugs in
In the verify/repair flow, after Verify reports a column error and before a model retry:
1. Verify returns the error. Call `prerepair` with the bad identifier.
2. If it returns SQL, run the Guard and EXPLAIN on that SQL (no model call).
3. If that passes, use it. Otherwise fall through to the model repair loop.
Wiring belongs to the pipeline owner (`graph/pipeline.py`, `graph/repair.py`), not done here.

## Offline estimate (partial)
Counts of "column does not exist" errors in `eval/results/*.json` summaries (the summaries keep
counts, not per-item SQL, so the rewrite could not be replayed):
- Invented columns seen: org_id (most common), score, quantity, open_count, country, lead_id,
  rep_id, tier, category, ticket_id, paid_at, resolved_at, user_id, code, usage_date.
- Most of these have no close real name in the schema (e.g. org_id vs customer_id scores below
  0.8), so the expected hit rate is low. Not measured. A real estimate needs the per-item SQL and
  the schema replayed through `prerepair` (a small script over the results files).

## Lesson: unit-changing suffix swaps are not safe
The `_cents`/`_amount` swaps were removed. They made the rewrite pass the checks but change the
unit: `SUM(total_amount)` became `SUM(total_cents)`, a value 100 times too large. A rewrite must
keep the meaning of the column, not only its name, so only name-preserving swaps (plural, `_at`/`_date`)
are allowed. Any future swap that changes units needs a human decision, not a fuzzy match.

## Limits
- Only column-not-found errors. Missing tables and syntax errors are out of scope.
- The error wording lives in the caller's `error_patterns` (none by default).

## Wiring status
- `graph/repair.py: generate_with_repair(prerepair=...)`: after a failed verify, the rewrite runs
  first (no model call). A rewrite is verified with the same `verify` (Guard, then plain EXPLAIN).
  On success the result has `prerepaired=True` and no retry is used. Otherwise the existing model
  retry runs unchanged.
- `graph/pipeline.py: prerepair_rewriter(...)` builds the hook from the schema, the dictionary's
  pii columns and `dialect.missing_column_patterns` (regexes live in `dialects/postgres`).
  `answer_question` passes it and sets `Answer.prerepaired`.
- `scripts/run_baseline.py` passes the hook only with `--repair`, so the no-repair numbers do not
  change. Each item now also records `retries_used`, `prerepaired` and `error_text`.
- Tests: `tests/unit/test_prerepair_wiring.py` (fake model: one call on success, fall-through on
  None, a Guard-refused rewrite is discarded). Unit suite 407 passed, ruff clean.
- Not measured: hit rate on the golden set and on real model output. No live model server, and
  the wiring was not run against the live database in this step.
