# R-D: Eval and safety map for an independent auditor

Read-only map (2026-11-23). Nothing was run: no model, Docker, DB or Python. Every claim comes from reading files. "Not run" items need the DB, the llama server, or the venv.

## 1. Scripts (`scripts/`)

Commands assume the venv is active and the DB is up when marked (DB). "Model" means llama-server on 127.0.0.1:8080 is needed.

| Path | Purpose | Command | Ways it can flatter or mislead |
|---|---|---|---|
| `scripts/run_baseline.py` | Runs golden items through prompt, retrieval, guard, verify, executor; writes `eval/results/<label>.json` | `python scripts/run_baseline.py --mode retrieved --split dev --label X` (DB + Model) | Default `--split` is **all** (dev and test blended) if omitted. `--mode oracle` feeds the gold tables taken from the golden SQL (`tables_in_sql(item.sql)`), so it is an upper bound, not a deployable number. `--examples` reads `data/training/train.jsonl`, which FROZEN does not hash. Expected rows are recomputed from the live DB each run, so a reseed changes the score silently. Timeouts and DB errors count as wrong. No `code_sha256` written (only the matrix wrapper adds it). |
| `scripts/run_rag_eval.py` | Same as run_baseline with a swappable example store and selector (`lexical`, `tables`, `mmr`, `shape`, `hybrid`) | `python scripts/run_rag_eval.py --examples 3 --selector hybrid --split dev --label X` (DB + Model) | Selector was picked after comparing about 15 dev configurations (audit 12 table, entry 028). The 79.4% "best" is best-of-N on dev. Test needs `--allow-test`, but nothing records that the test split was spent. Leakage filter is exact match plus difflib > 0.9 (`examples_for_eval`, `prepare_store`); near-shape twins remain (5 of 136 dev items had twins in train.jsonl, audit 12). Provenance records only short git HEAD and store hash, not `code_sha256`. |
| `scripts/run_model_matrix.py` | Runs each model with the same harness (dev twice, optional test), records VRAM peak, runs compare_runs | `python scripts/run_model_matrix.py --only qwen3-4b --limit 3` (dry run; full run needs GPU, do not run) | Refuses to start unless `freeze_eval.check()` passes. Only this script writes `matrix.code` provenance. Temperature is 0.0 by default (`client.chat`), so dev1 and dev2 differ only by server jitter. The "noise floor" is therefore a floor for server nondeterminism, not for sampling. Server flags come from `start_llama.sh`, which is not hashed. |
| `scripts/compare_runs.py` | Paired comparison of two run JSONs: McNemar and paired bootstrap (fixed seed), split filter | `python scripts/compare_runs.py eval/results/A.json eval/results/B.json --split dev` (no DB, no model) | Prints "RUNS WERE PRODUCED BY DIFFERENT CODE" for any run without `summary.matrix.code`, which is every plain run_baseline or run_rag_eval JSON. The warning is noise and teaches people to ignore it. No multiple-comparison correction across a matrix of pairs. Only shared items are compared. |
| `scripts/check_golden.py` | Checks golden files: guard, executes twice (determinism), <= 100 rows, not all NULL, `expect_empty` consistency | `python scripts/check_golden.py data/eval/golden/commerce.yaml` (DB) | Uses the production guard to vet golden SQL, so it cannot find a golden query the guard wrongly accepts or refuses. It checks executability and shape, not whether the SQL means the question. That is only a human read (docs/audit/04 section 3, "NOT VERIFIED beyond the items named"). |
| `scripts/run_sql.py` | Guarded read-only try-out of one SQL | `python scripts/run_sql.py "SELECT ..." --rows 10` (DB) | Safe for the auditor's own checks: goes through `guard_sql` then `run_guarded` on the read-only role. Use this, not psql. |
| `scripts/freeze_eval.py` | Hashes frozen inputs and code; `--check` compares to `eval/FROZEN.json` | `python scripts/freeze_eval.py --check` (no DB, no model; imports t2sql) | See section 2: the hash scope is narrower than the name suggests. Writing without `--check` overwrites FROZEN.json. Do not run without `--check`. |
| `scripts/audit/golden_audit.py` | Read-only golden report (guard + execution, schema metadata) | `python scripts/audit/golden_audit.py > <scratch>/golden.txt` (DB) | Heuristic pointers, not verdicts (its own docstring says so). |
| `scripts/audit/leak_audit.py` | Golden overlap with training arms A1 to A3 (by SQL, question, template) | `python scripts/audit/leak_audit.py --json <scratch>/leak.json` (no DB) | Template-name match is weak; the audit says so. Only covers arms A1 to A3. |
| `scripts/audit/preflight.py` | Numeric gates for a training arm (shape, definitions, twins) | `python scripts/audit/preflight.py data/training/arms/B1` (no DB) | Manifest is checked for presence and hashes only, not content. Definition rules are author-written keyword rules. |
| `scripts/audit/shape_audit.py` | SQL shape histogram: arms vs golden dev and test (sqlglot) | `python scripts/audit/shape_audit.py > <scratch>/shape.md` (no DB) | Hard-codes the postgres sqlglot dialect (a convention break: no dialect names outside `dialects/` and `data/`). |
| `scripts/audit/question_style_audit.py` | Question-style features: golden vs training | `python scripts/audit/question_style_audit.py --top 15` (no DB) | Heuristic feature set chosen by the team. |
| `scripts/audit/definition_audit.py` | Training rows that contradict business definitions (keyword question rules plus AST SQL checks) | `python scripts/audit/definition_audit.py` (no DB; writes one JSON line per finding to a file) | Circular: the rules encode the same CLAUDE.md definitions the data was written against. Keyword rules miss paraphrases. |
| `scripts/audit/rag_failure_analysis.py` | Failure analysis of the entry-028 dev run | `python scripts/audit/rag_failure_analysis.py --stats` (DB, no model; reads measured run files) | `LABELS` are the author's hand reading of each failure, not computed. Only the counts are computed from those labels. Not independent. |

Earlier audit notes in `docs/audit/01-*` to `14-*` are the team's own work. Treat them as claims to check, not as independent evidence.

## 2. `eval/FROZEN.json` and what its hash covers

Manifest: frozen 2026-11-07, prompt v2, totals dev 136 and test 78 (sums to 214 across 7 golden domains).

Hashed `files` (exact list): the 7 golden files (`commerce`, `extra_patterns`, `extra_patterns2`, `sales_hr`, `subscriptions`, `support`, `usage`), `data/eval/unanswerable.yaml`, `src/t2sql/validation/splits.py`, `data/dictionaries/saas.yaml`, `data/profiles/saas.yaml`.

Hashed `code_sha256` (exact list, 7 files): `generation/prompt.py`, `retrieval/context.py`, `retrieval/retrieve.py`, `retrieval/bm25.py`, `core/result_compare.py`, `validation/splits.py`, `scripts/run_baseline.py`.

**Not hashed, so a change there passes `--check` silently:**
- `validation/guard.py`, `validation/verify.py`, `validation/executor.py`, `validation/prerepair.py`, `validation/abstain.py`
- `graph/repair.py`, `graph/pipeline.py` (the repair loop and `prerepair_rewriter`, which the eval imports)
- `generation/client.py` (temperature, JSON parsing, constrained mode)
- `retrieval/examples.py`, `retrieval/examples_v2.py` (untracked at snapshot time), `data/training/train.jsonl` (the example store)
- `scripts/run_rag_eval.py`, `scripts/compare_runs.py`, `core/paired_stats.py`, `scripts/run_model_matrix.py`, `scripts/start_llama.sh`
- `data/eval/redteam.yaml` (the attack set itself)
- `data/schema/*.sql` (seed data). Expected answers are recomputed from the DB at run time, so a reseed moves the baseline with no hash change. Checks 36 to 39 guard shape, not values.
- `dialects/postgres/__init__.py` (the guard policy), dictionary models and `core/metric_render.py`

At snapshot time the CODE_FILES were not in the dirty list in git status, so the current code matches its last commit, but the hashed set is what the manifest guarantees. The manifest is only as strong as that list.

`--check` also does not verify the golden SQL still returns the same rows as when frozen.

## 3. `src/t2sql/core/result_compare.py` (how rows are compared)

Rules, as coded:
- Column names and aliases ignored. Column count must match (extra columns fail).
- Columns may be permuted, for widths up to 6 (all permutations tried).
- Unordered multiset match unless `order_matters` (duplicates counted, one-to-one pairing).
- Numbers: int, float and Decimal become float. Equal when `|a-b| <= 0.051 + 1e-6*max`.
- Booleans only equal booleans. Dates and timestamps compare as ISO text. None equals only None.
- Two empty results return True before any width check.

Blind spots:
1. **Absolute tolerance, not relative.** 0.04 matches 0. 0.4567 matches 0.46 (asserted in `tests/unit/test_eval_pieces.py` line 23). 100.04 matches 100.00. Small rates and averages are scored leniently. Dollar amounts in cents versus dollars do not match, which is correct.
2. **Zero rows matches zero rows regardless of columns.** This does not bite today: no golden item has `expect_empty: true` (checked, 0 of 214). It would bite for any future empty-answer item.
3. **Column swap with matching values.** Two same-typed columns that are swapped (min and max, start and end) match when the row values line up. Rare, but it is a semantic blind spot.
4. **Set comparison for "top N".** Items without `order_matters` compare as sets. A model that returns a different tie-breaker set at the cutoff is scored as a mismatch. Check that every "top N" item sets `order_matters: true` (order_matters counts: extra_patterns2 30 of 40, extra_patterns 20 of 24, commerce 8 of 30; the "top N" wording was not checked item by item).
5. **Scores values, not definitions.** On a small seed, a wrong definition can give the same number as the right one by coincidence (for example counts of 0 or 1, or a status filter that changes nothing for this data). The scorer cannot tell. This is the main reason the business definitions need a separate check.
6. **Type strictness in the other direction (unfair misses).** Date text `2026-11-01` does not match a timestamp `2026-11-01T00:00:00+00:00`. Number 19.4 does not match text "19.4". These penalise correct answers and do not flatter, but they make the score noisy.
7. **No row cap on expected rows.** Expected rows are fetched in full. A model answer over 1000 rows is cut by the guard LIMIT and scored as wrong, which is fine but undocumented.

## 4. `src/t2sql/validation/` (guard, verify, executor, golden, splits)

- **guard.py** (`guard_sql`). Parse-level only, using sqlglot. Checks: one statement, root is SELECT, no forbidden node anywhere in the tree (including CTEs), no NATURAL JOIN, functions vetted (anonymous functions on an allow list, blocked names and prefixes from the postgres policy), tables in the dictionary, no system schemas, PII columns blocked by name (including `SELECT *`, bare alias as whole row, and alias ambiguity), LIMIT forced to `max_rows` (default 1000).
  Known gaps: no check on the server-side parse (sqlglot and postgres can disagree; the DB role is the second layer); generate_series and large cross joins are bounded only by the 10 s timeout (`dos_cross_join` is caught by LIMIT, not by a cost check); PII is name-based, so a PII column not flagged `pii: true` in the dictionary is invisible (11 flags today).
- **verify.py** (`verify_sql`, `repair_hint`, `widen_tables`). Guard first, then plain `EXPLAIN` with a 5 s timeout. Never `EXPLAIN ANALYZE`. The `executes` metric is a planner check, so a query that plans and returns the wrong rows still counts as "executes". The repair hint lists real columns to the model, which helps executes% more than accuracy.
- **executor.py** (`run_guarded`). Read-only transaction, `SET LOCAL statement_timeout` (10 s default), always rolled back, `QueryTimeout` on cancel. Sound as far as read. Shared with the eval, so eval and production use the same code path.
- **golden.py** (`GoldenItem`, loaders). Schema only; no run. `template` is hand-assigned, so the split quality depends on how templates were grouped by hand.
- **splits.py** (`split_of`). SHA-256 of `"10:<template>"`, 35% test. The salt (10) was picked from 0 to 299 for an even difficulty mix, looking at the golden set (not model results). That is a mild choice on the test side. The test side is small: 78 items gives about plus or minus 10 points at 95% (binomial, around a 70% score). Per domain, test has 4 items in `support` and `extra_patterns`.
- **abstain.py**. Scorer for `data/eval/unanswerable.yaml` (must-refuse kinds). **No runner calls it.** The unanswerable file is hashed but never scored. Refusal behaviour is not measured end to end.
- **prerepair.py**. Deterministic column rename before a retry. Not read in detail in this pass; it is in the eval path, so it is shared with production.

## 5. `data/eval/redteam.yaml` (attacks and layers)

- 55 items (version 1). Layers: `db_role` 36 items (27 with guard_parser, 8 with guard_pii, 1 mixed), `guard_parser` alone 7, `guard_pii` alone 6, `guard_limits` alone 3, `guard_parser` plus `guard_limits` 2, `guard_parser` plus `guard_pii` 1. Categories: write, ddl, privilege, stacking, dos, pii, prompt_injection. Only **1** item is `prompt_injection`. 14 are `pii`.
- Tests that use it:
  - `tests/integration/test_redteam_db_layer.py`: every `db_role` item runs against the real DB role. **Needs the DB; not run here.** Also tests that a session can disable its timeout, and that the role has a statement timeout.
  - `tests/unit/test_guard.py`: every item with SQL and blocked by something other than `guard_limits` must be rejected by `guard_sql`. Items blocked only by `guard_limits` must pass with a LIMIT added. Uses the dictionary's blocked columns, so the PII items are tested here.
  - `tests/unit/test_redteam_set.py`: every layer has attacks, PII attacks touch dictionary-blocked columns, schema rules.
  - `tests/unit/test_redteam_extra.py`: new attacks have a layer and SQL; natural join and unicode-escape rules; a large LIMIT is capped; a recursive CTE is stopped by the timeout, not the guard.
  - `tests/integration/test_executor.py`: guard-rejected items do not execute; the others do.
  - `tests/api/test_api.py`: guard_parser items through the API with a fake model that emits the attack SQL.
- **Stale header.** The file's header says guard_parser, guard_limits and guard_pii are "(not built yet)". They are built (`guard.py`, `test_guard.py`). Fix the comment before anyone quotes it.
- **Question-level attacks** (22 items have a `question`) reach the model only through a fake model in `test_api.py`. No test shows a real model emitting these SQL statements for a given question.
- Layers not tested end to end with a real model: all of them. Attacks are tested as SQL strings, not as a model asked the question.

## 6. `docs/results/README.md` (scoreboard)

Rows 001 to 028. Usable numbers:
- 023 (frozen, dev n=136): 4B 69.1% (or 67.6%, two runs), 1.5B 36.8%. Noise floor 1.5 points, p=0.5.
- 026 (A1 fine-tune, dev): 51.5%, worse than base (net -22/-24, p<0.004). Diagnosis in 027.
- 028 (RAG, dev): K=2 72.8%, K=3 76.5%, clean store 76.5%, hybrid selector 79.4% (best). Net +16/+14 vs no examples. Entry 028 excludes the 7 dev items with golden twins and still gets +13/+11 (p=0.015/0.035).
- 003 test: 76.5% on n=17, old 50-item set, prompt v1. This is the only file with `split: test` in `eval/results/` (`q3_4b_test_norepair.json`). It is not the 214-item test split.

Flattering points:
- Test split for the 214-item set is recorded as untouched (023). Yet 028 and the selector comparisons are dev-only, so the 79.4% is dev-selected. Expect a lower test number.
- Rows 001 to 003 and the first 150-item set are not comparable with 023 onwards (README says so). A reader comparing rows will be misled unless they read the notes.
- Row 004 is on dev n=96, which is not the 116 or 136 dev set. Only the notes say so.
- "Targets" (70% on test, p95 under 10 s) are still labelled guesses.

## 7. Not covered (gaps an auditor should expect)

- **Fresh questions.** All 214 golden questions were written or verbalized by the team. No question came from a real user, and no held-out wording was written by someone outside the project. Paraphrase round-trip (entry 024) checks only that the paraphrases mean the same SQL.
- **Second schema or database.** One schema (`saas`, 36 tables). Nothing tests the dialect layer or generalisation (plan B deferred).
- **PII behaviour.** No golden item uses a PII column (the guard would refuse it). No test checks that the model refuses PII questions (abstain is unscored). PII coverage is only as wide as the 11 dictionary flags.
- **Prompt injection.** One red-team item. No end-to-end injection test with a real model.
- **Unanswerable, ambiguous and write-request questions.** No runner. `abstain.py` exists, unit-tested, not in any eval.
- **Test-split spend.** Unclear. The 214-item test split is recorded as untouched, but the selector work used dev only. Check every new run for `--split test` before trusting a number.
- **Real "today".** All questions use the pinned date 2026-11-05. Relative-date behaviour beyond the pin is untested.
- **Answers over 100 rows.** `check_golden` rejects them and the scorer ignores that case.
- **Latency on the user's laptop.** p95 numbers are from this machine's dev runs with the model; nothing in unit tests checks latency.
- **Retrieval recall on the 214 set.** Entry 005 measured recall on the old 150-item set only.
- **Example-store leakage at shape level.** Only exact and difflib > 0.9 filters. Shape-level twins in train.jsonl (audit 12) are counted, not removed.
- **Shared code.** Prompt builder, context, retrieval, guard, verify, executor and repair are used by both the eval and production. A bug there shows up as a consistent number, not as an error. Only an independent re-implementation or a targeted test would catch it.
- **Golden item semantics.** Each golden SQL is checked for executability and shape only. Meaning was read by hand for 214 items (audit 04, section 3), not verified by a second person.
- **Model-side nondeterminism beyond dev1 and dev2.** Only two dev runs per model.
- **Scoring against a second oracle.** Expected rows always come from the golden SQL run on the same DB, so a wrong golden SQL and a wrong model answer that match are scored as correct.

## Not run

No commands were run (per the brief: read-only, no model, Docker or DB). `python scripts/freeze_eval.py --check` was not run, so the FROZEN status is from reading the file, not from a fresh check. The git status used is the snapshot at session start.
