# 054 - Feedback promotion checks each profile against its own held-out gold

**Date:** 2026-12-01  **Commit:** uncommitted  **Raw results:** none (no model runs)

## Problem
1. `scripts/promote_feedback.py` ran the golden dedupe for saas only. Northwind feedback was promoted
   with no held-out check, so a Northwind answer could copy a frozen held-out question or SQL into
   an example store.
2. `system_text` and `to_example_row` defaulted to the saas date when `ref_now` was omitted.

## Change
- `src/t2sql/feedback/heldout.py` (new): one mapping, `HELD_OUT_GOLD_DIRS`
  (saas and saas_sem -> `data/eval/golden`, northwind -> `data/eval/northwind`), and
  `heldout_gold_for(profile_id)`. A profile not in the mapping returns None, and the script refuses
  its feedback (fail closed).
- `scripts/promote_feedback.py`: each profile group gets its own held-out gold. Gold is loaded per
  group and used for comparison only (never printed). The existing-question dedupe is still saas only,
  because only saas has an example store in this repo.
- Near-duplicate rule: unchanged `promote()` rule 6 (normalised question equal, or SQL similarity
  >= 0.85). The same function now runs for every profile.
- `src/t2sql/feedback/promote.py`: option taken = keep the default for `system_text(ref_now=None)` and
  `to_example_row(..., ref_now=None)`. Omitting it gives the saas pin and emits a DeprecationWarning.
  Only one caller relies on the default, in `tests/unit/test_ref_now_everywhere.py` (not owned here).
  `promote()` still requires `ref_now`.
- No training/ call sites used these functions, so nothing changed there.

## Checks
| Check | Result |
|---|---|
| saas row and system prompt, old code (HEAD) vs new | byte-identical (sha256 of JSON; fixed record id) |
| `tests/unit/test_feedback*.py` | 68 passed |
| `test_ref_now_everywhere.py` added to the run | passes; emits one DeprecationWarning (expected) |
| new `tests/unit/test_feedback_heldout.py` | fake profile, fake gold in tmp_path; northwind gold wired in (count only) |
| `ruff check` on owned files | clean |
| `scripts/freeze_eval.py --check` | OK (nothing re-frozen) |

## Not covered
- saas `data/eval/hard/` (frozen held-out) is not in the saas mapping. Adding it would change saas
  dedupe, so it was left for a decision.
- The Northwind example store is not built yet, so the existing-question dedupe is empty for it.
