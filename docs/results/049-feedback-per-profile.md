# 049 - Feedback records carry their profile (review finding M3)

**Date:** 2026-12-01  **Commit:** uncommitted  **Raw results:** none (no model runs)

## Problem
A code review found that feedback promotion was hard-wired to saas. `scripts/promote_feedback.py`
loaded the saas profile and called `promote()` without a reference date. `FeedbackRecord` had no
profile id, so feedback given through a Northwind API would be checked against the saas dictionary
and dialect, and stored with the saas date.

## Change
- `src/t2sql/feedback/store.py`: `FeedbackRecord.profile_id` (default `saas`). `make_record` and
  `append_feedback` take `profile_id`, validated against `PROFILE_ID_PATTERN`. A line without the
  field, or with `null`, loads as saas. A malformed id makes the line count as bad, as any other
  invalid line does. Existing feedback files load unchanged.
- `api/main.py` (`/feedback` handler only): the record stores `copilot.profile.id`.
- `src/t2sql/feedback/promote.py`: `promote(..., ref_now)` is now required (no saas default).
  `system_text` and `to_example_row` keep their optional argument because other callers and tests
  still use them; `promote` never falls back to the saas date.
- `scripts/promote_feedback.py --promote`: groups records by `profile_id`. For each group it loads
  `data/profiles/<id>.yaml`, its dictionary and dialect, and passes that profile's `ref_now`.
  A record whose profile file does not exist is refused (`REJECTED ... no profile ...`).
  The golden set and the existing-question dedupe still apply to saas only.
  Accepted rows for a non-saas profile go to `data/training/examples_feedback_<id>.jsonl`;
  saas keeps `examples_feedback.jsonl`. `--list` shows the profile of each item.

## Tests
- `tests/unit/test_feedback_store.py`: old line loads as saas; null id loads as saas; malformed id
  is refused; the stored profile is written.
- `tests/unit/test_feedback_promote.py`: `ref_now` is required; a promoted row carries the date it
  was given (Northwind date, no saas date).
- `tests/unit/test_feedback_profile_script.py` (new): mixed-profile file. Each group reaches
  `promote` with its own profile's `ref_now`; the old saas line joins the saas group; an unknown
  profile is refused and never promoted; a dry run writes nothing. Fakes only.
- `tests/api/test_feedback_and_trust.py`: a posted thumbs-up stores the served profile id.

## Checks
Feedback unit tests and `tests/api` pass (173). Ruff is clean on the owned files.
`scripts/freeze_eval.py --check` prints OK; nothing was re-frozen.

## Not covered
- Both profiles use the same read-only login. The execution check runs against the database in
  `POSTGRES_DB`. A Northwind record promoted while `POSTGRES_DB` names another database fails the
  run check and is refused, which is the safe direction.
- Northwind has no golden set and no example store yet, so its dedupe is empty.
