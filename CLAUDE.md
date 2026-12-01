# SQL Copilot

Schema-grounded Text-to-SQL copilot: plain-English question -> safe PostgreSQL query. Built as a **learning project**: the `tutor` agent (default, see `.claude/settings.json`) explains each piece while building it. Study material: `docs/study-guide.html`.

## Pipeline
Question -> **Retrieve** (BM25 + FK graph walk, data dictionary, K=3 retrieved solved examples; no dense retrieval yet) -> **Generate** (small open model, primary Qwen3-4B-Instruct-2507 (non-thinking, chosen by the 2026-11-07 bake-off), fallback Qwen2.5-Coder-1.5B-Instruct, Qwen3.5-4B parked; QLoRA adapter, JSON out: `sql`, `assumptions`; `tables_used` was dropped from prompt v2, see `OUTPUT_SCHEMA` in `src/t2sql/generation/prompt.py`) -> **Verify** (plain-Python loop, no LangGraph: EXPLAIN, patch with error, max 2 retries) -> **Guard** (read-only role, sqlglot SELECT-only, timeout, LIMIT) -> results + assumptions.

## Layout
- `src/t2sql/{core,retrieval,generation,validation,graph,dialects,explain}` - pure Python package, knows nothing about FastAPI
- `api/` FastAPI | `app/` Streamlit (only calls the API)
- `data/` schema, dictionaries, profiles, eval set | `training/` QLoRA + data gen (heavy deps stay here)
- `eval/` metrics | `infra/` docker | `tests/` | `docs/`

## Conventions
- Python 3.12, venv at `.venv`. Dependency direction: app -> api -> graph -> retrieval/generation/validation.
- One prompt builder shared by training, eval and production.
- No dialect names (e.g. "postgres") outside `src/t2sql/dialects/` and `data/`.
- Every dialect implements the `Dialect` Protocol; each DB has a YAML profile in `data/profiles/`.
- Eval scores compare result rows, not SQL text. Split train/test by query template.
- Never run `EXPLAIN ANALYZE`. Never index row data or personal data.
- Model serving: llama.cpp `llama-server` with a GGUF file, run natively on Windows (4 GB VRAM). Talk to it only through the OpenAI-compatible HTTP API (base URL from config) so the engine stays swappable. Train on Colab/Kaggle; evaluate the quantized GGUF actually served.
- Dictionary YAML (`data/dictionaries/<db>.yaml`) is parsed by `t2sql.retrieval.dictionary.load_dictionary` into the models in `t2sql.core.dictionary_models` (unknown fields rejected, frozen, strict strings, descriptions <= 200 chars). Metric `sql` is one complete SELECT using only `{today}` and its declared `{parameters}`. Quote YAML words like "on"/"off"/"yes"/"no". PII columns are flagged `pii: true`.
- Settings (DB logins, `LLM_BASE_URL`, pinned date) are read only in `t2sql.core.config.Settings`. Connect to `127.0.0.1`, never `localhost` (Windows IPv6 hang). Each DB has `data/profiles/<id>.yaml` (dialect, schema, dictionary path); adapters live in `t2sql.dialects`, looked up with `get_dialect`. Draft a dictionary with `python scripts/draft_dictionary.py <id>`.
- Pinned "today" = 2026-11-05 12:00 UTC (`REF_NOW` in `infra/postgres/init/02_load_schema.sh`). Never use `NOW()` in seed/check SQL (use `pg_temp.ref()`); the prompt must tell the model the same date.
- Database = 36 tables (`data/schema/`): files load in name order and `99_checks.sql` aborts init on inconsistent data. Add a check whenever you add a rule. Run on demand: `MSYS_NO_PATHCONV=1 docker exec t2sql-postgres psql -U admin -d saas -v ref_now="'2026-11-05 12:00:00+00'" -f /schema/99_checks.sql` (Git Bash mangles `/schema` without the env var).
- Secrets live in `.env` (gitignored); `.env.example` is the template.

## Business definitions (agreed 2026-11-05; these go into the data dictionary)
- Customer = organization. MRR = sum of `subscriptions.mrr_cents` where status IN ('active','past_due'); trialing and canceled excluded. past_due counts toward MRR but is not an "active customer".
- Big account = enterprise plan. Revenue = `payments.amount_cents` where status = 'succeeded', orders and invoices both, in dollars (cents / 100.0).
- Churned = status 'canceled' with `canceled_at` in the window (default last 30 days). Active user = successful login in the last 7 days.
- "This month" = calendar month of the pinned date, UTC (show it in `assumptions`). Open tickets = status IN ('open','pending').
- Login seed (fixed 2026-11-06): users are engaged / lapsing / dormant / never-logged-in, giving ~15% active in 7 days and ~43% in 30 days. Check 36 in `99_checks.sql` fails if activity turns uniform again. Checks 37-39 (added 2026-11-07) fail if dates become constant, channels degenerate or the email funnel is empty. Lesson: a volatile `random()` that does not mention the outer row is evaluated ONCE for all rows in Postgres; write `random() + 0 * row.id`.
- Dictionary content: `data/dictionaries/saas.yaml` (36 tables, 8 metrics, 11 PII columns). Metrics are rendered with `core/metric_render.py` (`{today}` becomes a timestamptz literal). `tests/integration/test_dictionary_vs_db.py` keeps it consistent with the database.
- Red-team set: `data/eval/redteam.yaml` (each attack names the layer that must stop it). DB-layer attacks are tested today; parser, limits and PII layers are tested when built. Known gap (closed): a session can `SET statement_timeout = 0`, so `validation/guard.py` rejects `SET` and `validation/executor.py` sets the timeout itself with `SET LOCAL`. Always run generated SQL through `guard_sql` then `run_guarded`; never execute model SQL directly. The Guard is only as complete as the red-team set: add every new attack to it.

## Training strategy
Decision (2026-11-05): **A (schema-specific) now, B (schema-agnostic skills + held-out schema) later.** Still write the training-data generator against an introspected schema, not hard-coded to ours, so B stays cheap. Remember the memorization risk when reading eval scores.

## Success criteria (v1, agreed 2026-11-05; revise after first baseline)
- >= 70% execution accuracy on held-out query templates (a guess; adjust once a baseline exists).
- 100% of write/injection attempts in the red-team set blocked.
- p95 latency < 10 s on the user's laptop.
- Every golden query verified by execution.

## Commands
- Start DB: `docker compose -f infra/docker-compose.yml --env-file .env up -d`
- Stop DB: `docker compose -f infra/docker-compose.yml down` (add `-v` to wipe data)
- Snapshot DB to file: `bash infra/scripts/dump_db.sh` -> `data/snapshots/saas.sql` (gitignored; seed files in `data/schema/` are the source of truth)
- Scratch copy for experiments: `bash infra/scripts/restore_db.sh` -> database `saas_scratch` (re-run to reset; refuses to touch `saas`)
- Browse DB (pgAdmin): `docker compose -f infra/docker-compose.yml --env-file .env --profile tools up -d pgadmin`, open http://localhost:5050
- Tests / lint (venv active): `pytest`, `pytest tests/unit`, `pytest -m integration` (needs DB up), `ruff check .`
- Activate venv: `.\.venv\Scripts\Activate.ps1`

## Eval and model serving (added 2026-11-06)
- Golden queries: `data/eval/golden/<domain>.yaml` (174 items: 150 + 24 in `extra_patterns.yaml`, format in `t2sql.validation.golden`). Every item must pass `python scripts/check_golden.py <file>` (Guard, execution, determinism, <= 100 rows) and `tests/integration/test_golden_set.py`. Items sharing a `template` are paraphrases; split train/test by template. Never write them with `NOW()`; use `TIMESTAMPTZ '2026-11-05 12:00:00+00'`.
- Scoring is `t2sql.core.result_compare.results_match` (rows, not SQL text; numbers rounded to 2 decimals; booleans never equal numbers).
- The only prompt builder is `t2sql.generation.prompt.build_messages` (version `PROMPT_VERSION`); context text comes from `t2sql.retrieval.context.render_context` (never shows `pii` columns). Model calls go through `t2sql.generation.client.chat` (OpenAI-compatible, base URL from `Settings.llm_base_url`).
- `guard_sql` takes a `Dialect`; database-specific refusals live in `dialect.guard_policy`, not in `validation/guard.py`.
- Model tools: `bash scripts/setup_llama.sh` (pinned, checksum-verified download into gitignored `tools/` and `models/`), `bash scripts/start_llama.sh` (server on 127.0.0.1:8080), `python scripts/run_baseline.py --mode all|oracle` (writes `eval/results/`). Helpers: `scripts/run_sql.py "<sql>"` (guarded read-only try-out), `scripts/show_schema.py [tables]`.

## First baseline (2026-11-06, prompt v1, base Qwen2.5-Coder-1.5B Q4_K_M, no retrieval, no repair loop)
Execution accuracy 52% with all tables in the prompt, 54% with oracle tables (n=50, so 2 points = 1 question); p95 latency about 4.5 s; ~25% of answers fail on invented columns (the repair loop's job). Raw results: `eval/results/baseline_*_v1.json`. Perfect retrieval barely helped, so fine-tuning and verify/repair are the bigger levers. The 70% target is still a guess.

## Results log, split, repair, API (added 2026-11-07)
- Every experiment gets an entry in `docs/results/` (scoreboard in its README). Never edit old entries.
- Golden set split by template with `t2sql.validation.splits.split_of` (frozen hash+salt; 33 dev / 17 test items). Tune only on dev (`run_baseline.py --split dev`); spend test rarely. Scoring ignores column order.
- Verify/repair: `validation/verify.py` (Guard then plain EXPLAIN, hints from schema) and `graph/repair.py`; `graph/pipeline.py: answer_question` is the single entry point used by `api/main.py` (FastAPI) and `app/streamlit_app.py` (talks to the API only). Repair is optional (`--repair`, `--retries N`): it raises "executes" but not accuracy and costs about 7 s per retry on the 4B model.
- Current numbers (measured 2026-11-07 on the original 150 items; the set is now 174, dev n=116 / test n=58, so n=96 numbers are not comparable): Qwen3-4B, prompt v2, dev n=96: 63.5% without repair, 67.7% with 1 retry (p95 17 s, too slow); hard questions 35%. The earlier 84.8%/76.5% (entry 003) came from the old 50-item set and was too optimistic. Test split on the new set not yet spent. Next lever: training data + fine-tune or retrieved examples. Served with `MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf bash scripts/start_llama.sh` (download: `bash scripts/setup_challenger.sh`).

## Docs upkeep
- Every new tool, service, env var, port or setup step goes into `docs/setup.md` in the same turn (update its status table and "Last updated").
- Every new concept or build step goes into `docs/study-guide.html`.

## Working style
Teach first, then build, then recap. Keep chat compact; put depth in the study guide.

## State 2026-12-01 (roadmap "never confidently wrong"; full status in docs/results/040)
- Production: prompt v4 refusal contract on (`REFUSAL_CONTRACT`), placeholder SQL refused before the Guard, K=3 hybrid examples. Dev 80.9% (n=136). Agreement check (`TRUST_SAMPLES`) still 0 in production.
- Business rules live in the dictionary `checks:` section, not in Python; "today" is `ref_now` in each profile (saas 2026-11-05, northwind 1998-05-07). `REF_NOW` env is only an override.
- Frozen held-out sets, spend once in Phase 3 with the ledger: test split (78; 61 never seen), `data/eval/hard/` (57), `data/eval/northwind/` (50; database `northwind`, `scripts/setup_northwind.sh`). Never tune on them.
- Next: serving measurement for 3 samples, `/trust` API flow, Northwind example store, then Phase 3.

## State 2026-12-02 (overnight)
- Added: trust as two API steps (`/ask` then `POST /trust/{answer_id}`, one uvicorn worker; `TRUST_SAMPLES` still 0 in production), SQL explainer `src/t2sql/explain` (`explanation` in `/ask`), dev launcher `scripts/dev_up.sh` and `dev_down.sh` (dry-run tested only).
- Red-team set is 80 items (entries 046 to 048); `placeholder` is a layer. Constant-only existence checks are now refused as placeholders.
- Feedback records carry `profile_id`; `promote` needs each profile's `ref_now`; non-saas rows go to `examples_feedback_<id>.jsonl`.
- Review fixes (entry 048) done: H1, M1, M2, L7. Open: L1 Guard over-blocks a reused sibling alias and bare `*` with a PII table; L2 `REF_NOW` overrides every profile; L3 `/trust` holds the lock (`/ask` 503 meanwhile); L4 TTL race; L5 error field not PII-scanned; L6 DoS only bounded by the timeout.
- Also open: `system_text` and `to_example_row` still default to saas; Northwind feedback dedupe does not yet exclude the frozen `data/eval/northwind` set.
- Serving (entry 041): setup b (`-np 3`, 2816 tokens per slot) meets the latency targets at 200 tokens but runs out of memory at 512 (see `docs/setup.md`).
- KEY FINDING (entry 041): with 512-token samples (almost none cut off), a3 = 1.0 gives coverage 83.8% and confident-but-wrong 9.6% (entry 039 had 4.4% at 200 tokens). Truncation had acted as a hidden filter. The trust rule must be re-chosen on dev before TRUST_SAMPLES is turned on.

## State 2026-12-02: Phase 3 done (entry 051)
- Held-out sets spent once each through the ledger; all four trust-rule (R3, cut 257) targets FAIL.
- Test 78: accuracy 78.2%, confident-but-wrong 5.1% at 57.7% coverage (miss by one answer and on coverage).
- Hard 57: accuracy 42.1%, confident-but-wrong 7.0% at 21.1% coverage. Northwind zero-shot 50: accuracy 72.0%, confident-but-wrong 10.0%.
- Agreement holds on normal questions and fails on hard ones (samples agree on wrong answers). Dev thresholds were optimistic.
- Held-out sets spent; new claims need new held-out data. Never re-run a spent set.

## Pre-fine-tune state (2026-11-07)
- Golden = 214 items (136 dev / 78 test), frozen in `eval/FROZEN.json`; `python scripts/freeze_eval.py --check` must print OK. The freeze also hashes the code that shapes a run.
- Baselines (entry 023, commit bf4faca) come only from `python scripts/run_model_matrix.py`, same eval and settings for every model. Do not rerun unless code hashes change. Test split lightly touched: 17/78 items scored once on 2026-11-06 (entry 032); when spending it, report all 78 and the 61 never-seen.
- Arms: A1, A2, A3 in `data/training/arms/<ARM>/` (with manifests); bundles `dist/colab_bundle_<ARM>.zip`. A4 is blocked (entry 018). Fine-tune runbook: `docs/results/022-finetune-runbook.md` (Colab steps UNTESTED).
- Serving default is `-c 4096` (`CTX` in `scripts/start_llama.sh`, must match `LLM_CONTEXT_TOKENS`).
- Training rule: rows show gold tables plus distractors; serving uses retrieval (known shift, unmeasured). Loss only on the assistant answer.
- Data pipeline entry points: `python -m training.data_gen.build_dataset --export-pool` then `--assemble --arm <ARM>`, with verbalize, qfilter, repair_pairs, abstain_rows, audit, coverage. Order in `docs/setup.md`.
- Never type a backslash followed by b in tool calls or file content; `tests/unit/test_no_control_chars.py` guards it (passes today).

## State 2026-12-03: v1 packaged
- v1 criteria met on the point estimates (entry 051): test accuracy 78.2% (Wilson low 67.8%, so the 70% bar is not certain); p95 7.9 s for the answer, but 27.7 s with the trust check on.
- Red-team: 93 attacks, all refused by the layer each one names (entries 046, 058); verified by unit and integration tests.
- Trust targets failed on all four held-out sets (entry 051): confident-but-wrong 5.1% test, 7.0% hard, 10.0% Northwind. The badge now says "Samples agree" with a caution (entry 055).
- Guard and API hardened (entries 052, 053, 058); empty SQL is a refusal (entry 057); launcher verified (entry 056).
- Next: research items one at a time, each with a fresh held-out set. Never reuse a spent set (ledger).
