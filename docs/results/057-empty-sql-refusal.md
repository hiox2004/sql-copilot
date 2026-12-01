# 057 - Empty SQL is a refusal (refusal contract on)

**Date:** 2026-12-01  **Commit:** 5ce283b + uncommitted

## Problem
Entry 056: the question "What is the CEO's favourite colour?" through the real API returned
`ok: false`, `refused: false`, error "expected 1 statement, got 0" after 3 attempts. The model
replied with an empty `sql` (no refusal `reason`). `refusal_aware` only raised on a non-empty
reason, so the reply went to verify and the repair loop.

## Fix
- `generation/client.py`: `sql_has_no_statement` (missing, null, blank, only `;`, or only comments)
  and `no_sql_reply_reason`. A reply with no SQL is a refusal. Its reason is the model's `reason`,
  else its first non-empty assumption, else "" (the pipeline then uses the generic sentence).
- `graph/pipeline.py`: `refusal_aware` uses it. The refusal raises `RefusalReply` before parse,
  verify or repair, so there are no retries and nothing is executed. Generic reason:
  "I could not write a query for this question."
- Contract off: unchanged (the legacy path still retries). Real SQL: unchanged (placeholder, Guard,
  verify). `parse_model_json` and `is_refusal` are untouched, so the eval scripts see no change.

## Tests (fakes only)
- `tests/unit/test_empty_sql_refusal.py`: empty with assumptions, empty with reason, empty without
  text, null, blank, `-- none`, `/* */ ;`. Each asserts refused, one model call, nothing verified
  or run. Also real SQL still runs, bad SQL still repairs, contract off still retries.
- `tests/api/test_empty_sql_refusal_api.py`: the same shapes over `POST /ask` (200, refused, reason,
  trust none, no retry, no verify or run).

## Checks
- `pytest tests/unit tests/api tests/app`: see the report line for the run.
- `ruff check .`: the new files are clean. Remaining errors are in `api/main.py` line 338 and
  `scripts/audit/test_never_seen.py`, which this change did not touch.
- `scripts/freeze_eval.py --check`: OK, matches `eval/FROZEN.json`.

## UI
`api/serialize.py` already sets `refused` and `reason` and clears trust. `app/view.refusal_text`
and `show_refusal` in `app/streamlit_app.py` show "Cannot answer: <reason>". No change needed.
