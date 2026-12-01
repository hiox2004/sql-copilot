# 055 - Honest trust badge (UI wording only)

**Date:** 2026-12-01  **Scope:** `app/view.py`, `app/streamlit_app.py`, `tests/app/`. No API, scoring or model change.

## Why
Entry 051 showed that agreement between samples is reliable on everyday questions (test split: 91% selective at 58% coverage) but not on hard questions, where the model can agree on a wrong answer (hard set: 28% confident-but-wrong at the older rule). The badge said "Confident", which promised more than the check can deliver.

## What changed
- The `confident` badge now reads **Samples agree** (green), not "Confident".
- Under the badge, for `confident` only: "Agreement is a good sign on everyday questions, but on complex or unusual questions the model can agree on a wrong answer. Check the SQL and the explanation."
- Disagreement sentence is now "Samples disagreed: the model gave different answers when asked again." `check` and `checking` badges are unchanged.
- On the Answer tab, assumptions and "What this query does" are drawn above the results table. The SQL tab keeps the SQL and its read-only note.
- Footer at the bottom of the page: "Read-only. Answers can be wrong; verify important numbers."

## Tests
- `tests/app/test_honest_badge.py` (new): caption on confident only, disagreement reason, footer, and element order (assumptions and explanation before the table).
- `test_trust_view.py`, `test_trust_page.py`, `test_trust_flow_page.py` updated to the new wording.
- `pytest tests/app -q`: 52 passed. `ruff check app tests/app`: clean.

## Not changed
API fields and behaviour (`api/main.py` untouched), trust rule R3, and the stored `state` values (`confident` is still the internal name).
