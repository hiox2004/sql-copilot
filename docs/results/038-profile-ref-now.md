# 038 - Reference date ("today") per database profile

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model runs)

## Hypothesis
The pinned "today" (2026-11-05 12:00 UTC) was global, but Northwind data ends on 1998-05-06, so
relative questions, metric `{today}` and training templates would silently return nothing there.

## Change
- `data/profiles/*.yaml` require `ref_now` (timezone-aware): saas and saas_sem `2026-11-05T12:00:00+00:00`;
  northwind `1998-05-07T00:00:00+00:00` (day after the latest `orders.order_date`, checked read-only).
- `Settings` takes the date from the active profile (`PROFILE_ID`); a non-blank `REF_NOW` env var overrides.
- `training/data_gen/templates.py` and `build_example_store.py` take `ref_now` as a parameter.
- prompt, metric rendering and pipeline already took a date argument; no change needed there.
- `docs/audit/27-profile-ref-now.md`; 11 new tests; eval re-frozen (profiles hashed).

## Setup
Prompt for saas captured before the change and compared after: identical digests.

## Results
| Check | Result |
|---|---|
| saas prompt text before vs after | byte-identical |
| Unit + API + app / integration | 1432 / 313 passed (with the smoke-test fix below) |

## What failed
Still saas-dated (not yet parameterised): `training/data_gen/build_dataset.py` (~line 1525),
`verbalize.py`, `abstain_rows.py`, `assumptions.py`, `src/t2sql/feedback/promote.py`, `scripts/audit/*`.
Separate pre-existing failure fixed: `tests/integration/test_db_smoke.py` counted the 5 semantic
views as tables (41 vs 36); it now counts base tables only.

## Learned / next
"Today" is part of a database's context, not a global constant. Remaining saas-dated files must be
parameterised before a Northwind example store can be generated (entry 040, next steps).
