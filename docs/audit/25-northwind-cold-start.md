# 25. Northwind cold start: what an example store needs

Question: can the B1 example store (`data/training/examples_b1.jsonl`, built for saas) be built for Northwind (`data/profiles/northwind.yaml`, `data/dictionaries/northwind.yaml`) the same way?

Short answer: the generator core is schema-agnostic; the glue is saas-bound. Roughly 6 small edits (profile and path parameters, a pinned-date anchor, golden-set paths) plus a Northwind-specific pass over business rules. The only LLM step is verbalize. Hygiene: the Northwind gold set (`data/eval/northwind/nw_golden.yaml`) was not opened. The builder must load it only as SQL for the difflib filter.

## Step table

| # | Step (file) | Verdict | Saas-specific spots (file:line) |
|---|---|---|---|
| 1 | Introspect schema (`dialect.introspect`, `build_dataset.py:1519, 1640`) | Agnostic | none; needs the Northwind DB up (`scripts/setup_northwind.sh`) |
| 2 | Dictionary load (`t2sql.retrieval.dictionary.load_dictionary`) | Agnostic | none |
| 3 | Template generation (`training/data_gen/templates.py` `generate_all`, `_simple`, `_join_patterns`, `_chain_block`, `_structure_kinds`, `_metric_patterns` 998) | Agnostic core, dictionary-driven metrics | `_PRIORITY_CHILDREN` 61-70, `_SCOPE` 73-77 (assume `orders.status`; Northwind orders has no status column, so guard by column presence); `_METRIC_VARIANTS` 904-946 and `_MORE_VARIANTS` 948 (keyed by saas metric names, inert for Northwind); `_BUSINESS_JOINS` 1262-1320 (skipped when tables are absent, `_business_joins` 1489); `humanise` 114 and `mrr` checks 181-182 |
| 4 | Pinned "today" in windows | **Saas-bound, blocker** | `PINNED_NOW` and `_PINNED_DT` at `templates.py:19, 24`, used by window patterns at 370, 587, 661, 715, 724, 1236, 1685, 1712. Pinned to 2026-11-05, but classic Northwind dates are 1996-1998, so "last N days" queries return nothing. Also `build_example_store.py:42` `REF_NOW`, `config.py:24` `DEFAULT_REF_NOW`, `verbalize.py:66` `PINNED_NOW_TEXT`. Needs a per-profile anchor. |
| 5 | Export pool (`build_dataset._export`) | Agnostic logic, saas profile | `build_dataset.py:1500` (profile path), `970` (`profile_sqlglot_name`) |
| 6 | Select SQL for verbalize (`select_for_verbalize` 1873, `_select_cli` 2054) | Agnostic logic, saas profile and saas-sized quotas | `_select_cli` 2060; quotas `SELECT_N_SQL=1100`, `SELECT_CHUNK`, skeleton/template caps 1864-1870 (sized for saas, tune for a smaller store) |
| 7 | Verbalize (`training/data_gen/verbalize.py`) | **Needs LLM** (`chat`, `verbalize.py:757-764`, temp 0.7, max_tokens 400) | prompt is generic (447; business text comes from the dictionary, 410-427); saas profile at 752 |
| 8 | Question filter (`qfilter.py`) | Agnostic, **no LLM** (line 8 says so) | `DICTIONARY_PATH` 46, `GOLDEN_GLOB` 47, `UNANSWERABLE_PATH` 48, default path in `load_pii_phrases` 141; `load_golden_questions` 157 reads the saas golden dir |
| 9 | Definition gates (`gates.py`) | Mixed | rules are saas-only: `_check_mrr` 355, `_check_churn` 401, `_check_active_users` 422, `definition_reject` 596, business regexes 67-82. Inert when tables are absent, so they should not reject Northwind SQL, but they add nothing either. `DICTIONARY_PATH` 35 with reads at 148, 162. |
| 10 | Assumptions (`training/data_gen/assumptions.py`) | Mixed | `DICTIONARY_PATH` 29, saas text 38-45, rules 162-213 keyed on saas tables. `with_assumptions` takes the dictionary as an argument, so it is generic. |
| 11 | Build store (`build_example_store.py`) | Agnostic logic, saas paths | output and input paths 37-40; profile 316; golden twins via `bd.golden_norms`, which reads `data/eval/golden` (`build_dataset.py:1086-1096`) |
| 12 | Near-dup filter | Agnostic | `scripts/run_rag_eval.py` 78 (`NEAR_DUP_RATIO=0.9`), 110-130. Build step 11 uses `B1_TWIN_RATIO` (difflib, strict > 0.9) against golden. |
| 13 | Retrieval (`examples_v2.py`, `example_service.py`) | **Agnostic** | no table or business names; regexes are English question words. `load_example_service` takes `golden_dir` as a parameter. |
| 14 | Serving config (`config.py:30, 85`) | Saas default name only | `DEFAULT_EXAMPLES_STORE = data/training/examples_b1.jsonl`; set `EXAMPLES_STORE` to the Northwind file |

## Minimal code changes

1. `build_example_store.py`: add `--profile` (default saas) and `--store-name`; pass the profile to `load_profile`, `load_dictionary`, `get_dialect`. Golden directory and ref date come from the profile or args.
2. `build_dataset.py`: `_export` (1500), `_assemble` (1583), `_select_cli` (2060), `profile_sqlglot_name` (970) take a `profile` argument. `golden_norms(sqlglot_name, golden_dir)` (1086) takes a directory.
3. `qfilter.py` and `gates.py`: functions already accept dictionaries or paths in places (`load_pii_phrases(path)`, `load_golden_questions(root)`). Thread the Northwind dictionary and golden dir through `main` and stop reading the module-level saas constants.
4. Pinned date: make `ref_now` a profile field (or a `--ref-now` arg) and pass it into `templates.generate_all` in place of `PINNED_NOW`/`_PINNED_DT` (`templates.py:19, 24`), into `build_example_store` (42), and into the verbalize prompt text (`verbalize.py:66`). Use the max date in the Northwind data, computed by a query, not a hard-coded value.
5. `templates.py`: guard `_SCOPE` on column presence. Leave the saas-keyed blocks (`_METRIC_VARIANTS`, `_BUSINESS_JOINS`) alone; they are inert.
6. Eval hygiene: in the build, load the Northwind golden SQL (dev and test) and drop any store row with `is_near_golden_sql` (`run_rag_eval.py` 115-122), i.e. `quick_ratio > 0.9 and ratio > 0.9` on `sql_key`. Also drop exact question matches. The B1 twin filter already uses difflib > 0.9 on sqlglot-normalised SQL; use the same threshold on both sides so they agree.
7. Tests: one unit test that `build_example_store.build` runs on a tiny Northwind fixture with zero saas tables.

## LLM budget (verbalize only, about 500 store rows)

- Template rows need no LLM. Paraphrase rows need a verbalize record per distinct SQL. The B1 cap is 2 rows per SQL (`PER_SQL_CAP`).
- Plan about 250 records for 500 rows (about half paraphrase, about 1.5 kept questions per record after gates). Saas got 1006 model outputs for 1100 requested SQL, so the typical call count is about 1 per record.
- Expected: about 250-300 calls. Worst case with retries (`MAX_RETRIES=2`, 3 calls per record): about 750. Each call is a 4B-model completion. Not run now: the GPU is busy.

## Zero-shot fallback (empty store)

`load_example_service` (`example_service.py` 82+) fails closed. It returns a disabled service when `EXAMPLES_K<=0`, when the golden directory is unreadable or empty, when every store file is missing (warns and skips), or when all rows are removed by the golden and PII filters. The disabled service returns no examples. `run_rag_eval.py:450` then records `examples_rendered=False`, and the prompt is built without a few-shot block. Serving works zero-shot with no error. Set `EXAMPLES_K=0` to make that explicit.

## Open risks

- Pinned-date mismatch (step 4) is the main silent failure. Windowed templates would produce empty SQL results, and the verify gate would reject them, leaving a thin store with no error.
- Serving-time golden filter reads the saas golden dir by default (`load_example_service` `golden_dir`). For Northwind, pass the Northwind golden dir too, or the filter does nothing for that set.
- Store size: `balance` and `_cap_skeletons` caps were tuned for saas (about 2400 rows). For 500 rows, re-check `SKELETON_CAP` and `SINGLE_MAX_SHARE` against the smaller pool.
