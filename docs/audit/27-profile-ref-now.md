# 27. The reference date is a profile field

Problem (from 25): the pinned "today" (2026-11-05 12:00 UTC) was one global constant. Northwind
data is from 1996-1998, so the prompt told the model the wrong date and the windowed templates
("last 30 days") pointed at an empty range.

## What changed

- `data/profiles/<id>.yaml` has a required `ref_now` (ISO 8601 with a timezone). `load_profile`
  rejects a naive value (`src/t2sql/core/profile.py`).
  - `saas.yaml`, `saas_sem.yaml`: `2026-11-05T12:00:00+00:00` (unchanged behaviour).
  - `northwind.yaml`: `1998-05-07T00:00:00+00:00`. The latest `orders.order_date` is 1998-05-06
    (read-only check: `SELECT max(order_date) FROM orders`), so the reference is the day after.
- `Settings.from_env` (`src/t2sql/core/config.py`) takes `ref_now` from the profile named by
  `PROFILE_ID`. A non-blank `REF_NOW` overrides it for every profile (still needs a timezone).
  `DEFAULT_REF_NOW` stays for the unit test that keeps `02_load_schema.sh` in sync.
- Training templates (`training/data_gen/templates.py`): `generate_all(..., ref_now=...)` is a
  keyword argument. The date lives on `_Ctx` (`pin`, `pin_dt`). Module-level SQL blocks use a
  `<PIN>` placeholder, filled by `_pinned()`. The default is the saas pin, so existing callers
  behave as before.
- `training/data_gen/build_example_store.py`: `build()` and `to_row()` take `ref_now`, and `main`
  passes the profile's value.

Not changed, on purpose: `generation/prompt.py`, `core/metric_render.py`, `graph/pipeline.py`.
They already take the date as an argument, so the value flows from the profile. Their output for
saas is byte-identical (see the test).

## Tests

`tests/unit/test_profile_ref_now.py` (11 tests):
- the saas prompt digest equals the digest captured before the change (both prompt variants);
- the Northwind prompt says 1998-05-07 and contains no 2026 date;
- Settings picks the profile date, the `REF_NOW` override wins, and a naive override is refused;
- templates follow the date passed in, and reject a naive one.

## Not yet done (outside this change's files)

- `build_dataset.py:1525` still calls `generate_all` without `ref_now`, so it uses the saas pin.
  Pass the profile's `ref_now` before building a Northwind pool.
- `verbalize.py:66` (`PINNED_NOW_TEXT`), `abstain_rows.py` (saas date strings),
  `assumptions.py:33`, `feedback/promote.py:29` and `scripts/audit/*` still hold the saas date.
  Verbalize and assumptions text would be wrong for Northwind.
- `freeze_eval.py` was re-run (`eval/FROZEN.json`). It also recorded the hashes and counts of the
  uncommitted `data/eval/hard` and `data/eval/northwind` sets, which were not in the freeze before.
