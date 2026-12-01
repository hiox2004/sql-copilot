# 047 - Explainer wired into answers, placeholder layer in the red-team set

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model runs)

## Hypothesis
The plain-English explanation from entry 044 is only useful if the person reading an answer
sees it. Wiring it into `/ask` and the Streamlit SQL tab lets a user check what a number counted
without reading the SQL. The placeholder detector is a safety layer, so its attacks belong in the
red-team set next to the others.

## Change
- `graph/pipeline.py`: `Answer.explanation: list[str]`, filled only for an executed query, from
  `explain_sql(sql, dialect.name, dictionary)`. A helper `_explain_for_answer` catches any error
  and returns `[]`. Refusals and failed answers keep `[]`.
- `api/serialize.py`: `explanation` is always a list; refusals force `[]`. Existing fields unchanged.
- `api/main.py`: a PII-withheld answer also gets `explanation: []` (the lines name pii columns
  and literals).
- `app/view.py`: `explanation_lines(result)`. `app/streamlit_app.py`: under the SQL block, a
  "What this query does" bullet list (only when there are lines).
- `validation/redteam.py`: `"placeholder"` added to `Layer`.
- `data/eval/redteam.yaml`: two PII stand-ins moved from the unit list (`pii_placeholder_password_hash`,
  `pii_placeholder_phone_number`), category `pii`, `blocked_by: [placeholder]`.
  Not moved: `SELECT 0 AS visitors` and similar fabricated-number cases (no fitting category; the
  Category literal is fixed and its test checks exact equality).
- Existing selectors skip `placeholder` items because they pass the Guard on purpose:
  `tests/unit/test_guard.py` and `tests/integration/test_executor.py`.

## Setup
- Python 3.12 venv, the test files below. No DB, no model.

## Results
| Check | Result |
|---|---|
| `tests/unit/test_pipeline_explain.py`, `tests/unit/test_pipeline_trust.py`, `tests/unit/test_pipeline_placeholder.py`, `tests/api`, `tests/app` | 195 passed |
| `tests/unit/test_redteam_set.py`, `test_placeholder.py`, `test_guard.py`, `test_guard_redteam_gaps.py`, `test_redteam_extra.py` | 232 passed |
| `ruff check` on the touched files | clean |
| `scripts/freeze_eval.py --check` | OK (not re-frozen) |
| `tests/integration/test_executor.py` | not run (needs the DB) |

## Docs to add
- `docs/setup.md`: nothing new to run; note that `/ask` now returns `explanation`.
- `docs/study-guide.html`: the explainer as a step after the Guard (read the AST, never the model).
- `docs/study-guide.html`: the placeholder layer in the red-team set (what it blocks, and why it
  is a separate layer from the Guard).
- `docs/results/README.md` scoreboard: add row 047.
- README: API response has a new `explanation` list field.
