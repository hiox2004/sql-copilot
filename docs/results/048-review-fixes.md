# 048 Review fixes (placeholder, PII alias scope, trust after repair)

Status: fixed in the working tree, not committed. Date: 2026-12-01.

## Fixed

**H1, placeholder with a table read looked "confident".**
`SELECT 'unknown' AS customers FROM organizations LIMIT 1` was not a placeholder because a table
was read, so decide_state could say confident.
- Fix: `validation/placeholder.py` now flags a query when every output column of the top-level
  projection (the query itself, or each side of a set operation; not CTE bodies or subqueries) is
  a constant. The FROM no longer matters. Aggregates (COUNT(*)) and constants mixed with real
  columns are still not placeholders. The all-NULL rule is unchanged.
- Trade-off: `SELECT TRUE AS x FROM t WHERE ...` used as an existence check is now flagged. The
  refusal contract only refuses it when contract mode is on.
- False-positive check: `scripts/audit/eval_placeholder.py` over all 214 golden items (dev and
  test) gives 0 flags; the dev predicted-SQL run gives 0 flags.
- Tests: `tests/unit/test_placeholder.py` (new flagged cases, changed expectations for
  `SELECT 1 AS a FROM t` style queries), `tests/unit/test_pipeline_placeholder.py` (refused with
  the contract on, nothing verified or run).

**M1, PII filter let the last table win on a reused alias.**
- Fix: `api/main.py::_sql_selects_pii` collects every table per alias. If any alias maps to two
  different tables, it returns True (withheld). Fails closed.
- Tests: `tests/unit/test_pii_alias_scope.py` (the review's example, a reused alias with no PII
  table, the same table under two aliases is not a conflict, unique aliases unchanged).

**M2, trust samples used the first prompt after a repair turn.**
- Fix: `graph/repair.py` stores `RepairResult.messages`, the exact history of the successful
  model call (also in the prerepair branch). `graph/pipeline.py::answer_question` takes an
  optional `final_messages` list, filled with those messages, and `_judge_trust` now samples with
  them. `api/main.py` passes `final_messages` and uses it for the pending trust entry; the
  `_record_first_prompt` wrapper was removed. Without repair the messages equal the first prompt,
  so that flow is unchanged. `Answer` and its JSON are unchanged.
- Tests: `tests/unit/test_pipeline_final_messages.py` (fake model, BAD then GOOD via repair:
  final messages and sampled messages are the repair-turn call), `tests/api/test_trust_after_repair.py`
  (the same through /ask and /trust).

**L7, stale red-team header.**
- Fix: `data/eval/redteam.yaml` header now says the four guard layers are built (with their
  files) and that placeholder covers constants over a FROM. Note: the file has 80 items, not 78.

## Checks run

- Targeted set (api, app, placeholder, pipeline, PII, refusal, red-team, guard, example service,
  prerepair): 496 passed.
- ruff on the owned files: clean, except a pre-existing import-order warning in `api/main.py`
  (present at HEAD, not changed here).
- `scripts/freeze_eval.py --check`: OK, eval matches eval/FROZEN.json (not re-frozen).

## Not fixed, noted (from the same review)

- L1: The Guard over-blocks a reused sibling alias and a bare `*` when any PII table is present.
- L2: The REF_NOW env var silently overrides every profile's date.
- L3: /trust holds the lock for all samples, so /ask returns 503 while it runs.
- L4: A TTL race of a few ms in the pending-answer store.
- L5: The error field is not PII-scanned.
- L6: DoS queries are contained only by the statement timeout, not timed separately.
