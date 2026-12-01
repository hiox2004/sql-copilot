# 043 - Reference date and profile in the training scripts

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model runs)

## Hypothesis
Entry 038 made "today" a per-profile value for the prompt and the templates, but the training
scripts still loaded the saas profile and used the saas date (2026-11-05 12:00 UTC) as a constant.
A Northwind example store would have been dated wrong and built from saas inputs.

## Change
- `training/data_gen/profile_args.py` (new): `--profile` flag (default saas), `load_active_profile`,
  `pinned_now_text` / `pinned_now_sql` (the date as prompt text and as a SQL literal).
- `assumptions.py`: the `REF_NOW` and `DICTIONARY_PATH` defaults are gone. `assumptions_for`,
  `with_assumptions` and `coverage` take the dictionary and `ref_now` explicitly.
- `verbalize.py`: `PINNED_NOW_TEXT` is gone. `sql_facts`, `generate_for_record` and `run` take `ref_now`.
- `abstain_rows.py`: the unanswerable frame uses the reference year. The saas ambiguous rules
  (they name saas tables and definitions) moved into `_saas_ambiguous_items(ref_now)`;
  `ambiguous_items(ref_now, profile_id)` returns none for other profiles.
  `build_candidates` takes `ref_now` and `profile_id`.
- `build_dataset.py`: `_export` passes `ref_now` to `templates.generate_all` (was line ~1525, saas
  constant). `_assemble`, `_assemble_b1` and `_assemble_arm` take the profile's date instead of
  `Settings.ref_now`. `assemble_arm` no longer falls back to the saas dictionary. `_select_cli` and
  `profile_sqlglot_name(profile_id)` take the profile. `--profile` on the main parser.
- `build_example_store.py`: `--profile`, plus `--pool`, `--verbalized`, `--conflicts` (default to the
  saas files). The stats now also print `profile` and `ref_now`.
- `coverage.py`, `roundtrip.py`, `repair_pairs.py`, `devlike_val.py`: `--profile`. They loaded the saas
  profile but dated with `Settings.ref_now` (from the PROFILE_ID env), so the two could disagree.
- `src/t2sql/feedback/promote.py`: `system_text(ref_now)`, `to_example_row(..., ref_now)`,
  `promote(..., *, ref_now=None)`. `None` means the saas pin, kept only for the existing caller
  `scripts/promote_feedback.py` (not in this change's ownership; see below).
- Tests: `tests/unit/test_ref_now_everywhere.py` (new, 16 tests). Existing tests updated for the
  explicit arguments: test_verbalize, test_gates, test_abstain_rows, test_assumptions,
  test_assemble_b1, test_data_gen_build, test_feedback_promote.
- The brief said `scripts/build_example_store.py`; the module is `training/data_gen/build_example_store.py`.

## Setup
Saas outputs were captured before the change and compared after (`cmp` on the JSON dump):
assumptions, with_assumptions, sql_facts, abstain candidates, abstain records, the ambiguous rows
after with_assumptions, the promote system prompt, and the sqlglot name. The same digests are pinned
in the new test file. `build_example_store` for saas was rebuilt and compared with
`data/training/examples_b1.jsonl`.

## Results
| Check | Result |
|---|---|
| saas captured outputs, before vs after | byte-identical |
| saas `build_example_store` vs committed `examples_b1.jsonl` | byte-identical |
| new tests (`test_ref_now_everywhere.py`) | 16 passed |
| unit suite (`tests/unit`) | see final line below |
| `scripts/freeze_eval.py --check` | OK (none of the changed files is in CODE_FILES) |
| `ruff check` on changed files | clean |

## What failed
- Test fixtures that passed `dictionary=None` or called the changed functions without the new
  arguments: fixed in the tests (no behaviour change).
- `ruff check .` on the whole repo reports issues in files outside this change:
  `scripts/bench_serving.py`, `tests/api/test_trust_flow.py`, `tests/unit/test_bench_serving.py`.
- Not run: the Northwind store itself (needs the Northwind database, a pool built by
  `build_dataset --export-pool --profile northwind`, and the verbalize step).

## Still saas-only (left as they are)
- `training/data_gen/templates.py`: `generate_all` default `ref_now=SAAS_REF_NOW` (from 038). Every
  production caller passes it; about 25 unit tests rely on the default.
- `gates.py`, `qfilter.py`, `augment.py`: read `data/dictionaries/saas.yaml` for quality gates, PII
  phrases and synonyms.
- `build_dataset.golden_norms` and `build_example_store`: the leakage guard uses the saas golden set.
- `abstain_rows.py`: `EVAL_PATH_REL` is the saas unanswerable eval; the ambiguous rules are saas-only.
- `schema_aug._default_sqlglot_dialect`: profile default saas (callers pass the dialect name).
- `assumptions.TRAIN_PATH` default; `audit.py run_audit` (saas profile; uses no date).
- `scripts/audit/*` (11 files mention saas; several hard-code 2026-11-05, e.g. `golden_audit.py`
  `TODAY`, `leak_audit.py` `PINNED_DATE`). Left as-is: they are one-off analyses of the saas set and
  parameterising them is not trivial.
- `scripts/promote_feedback.py` must pass `ref_now=` (the profile's date) to `promote`; until then
  it uses the saas pin. This is the one caller outside this change.
- Database login still comes from the environment. `--profile` picks the profile (schema,
  dictionary, date), not the database.

## Learned / next
"Today" and the profile belong together: a training script that reads one from `--profile` and the
other from the environment can date rows for the wrong database. Next: build the Northwind pool
and store with `--profile northwind` once the Northwind database is up.

## docs to add (not edited here)
- `docs/setup.md`: `--profile` on `build_dataset`, `build_example_store`, `verbalize`,
  `abstain_rows`, `assumptions`, `coverage`, `roundtrip`, `repair_pairs`, `devlike_val`; the
  `--pool/--verbalized/--conflicts` flags of `build_example_store`.
- `docs/study-guide.html`: one short section on a dated profile (why the date is per database).
- `docs/results/README.md`: scoreboard row for 043.
