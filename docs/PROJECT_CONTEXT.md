# SQL Copilot: project context and current direction

Last updated 2026-11-23. One file for a newcomer (or a new agent): what the project is, how we got here, where the build stands, what to do next. Facts come from the repo files named in each section; anything unconfirmed is marked UNVERIFIED. Numbers are dev-split numbers unless stated, and the test split is unspent.

## 0. The short version (plain words)
- **What it is:** you type a business question in English; it writes one safe, read-only SQL query for our demo company database, runs it, and shows the rows plus the assumptions it made. It runs entirely on this laptop with a small open model (no paid APIs).
- **What works:** giving the model 3 similar solved examples before each question raised accuracy on our practice exam from about 68% to about 79% (136 questions, dev only). Safety layers keep any wrong answer from changing data.
- **What does not work yet:** about 1 answer in 5 is still wrong, and wrong answers look as confident as right ones. On 11 hard hand-written probes through the live product, 1 passed, 2 were partly right and 8 failed.
- **What we tried and parked:** our first fine-tune scored 51.5% against 68% for the untouched model. The evidence points at our training data (too few joins, copied style, noisy labels), not at fine-tuning as a method; a retrain on clean data was never run. We parked it and bet on retrieval, which was cheaper to get right (entry 030).
- **What we built to be defensive:** an agreement check (ask several times, compare the results), flags for known mistakes, clarifying questions, a feedback loop with human review, and an independent auditor agent. Most are built and tested but not yet measured end to end or switched on.
- **What we need to decide next:** see section 4 (definitions, the one-time test-split spend, whether to switch on the agreement check).

---
## 1. What the project is and how it is built

**Purpose.** SQL Copilot turns a plain-English business question into one safe, read-only PostgreSQL query, runs it, and returns the rows plus the assumptions the model made. It is a learning project; each piece is explained in `docs/study-guide.html`.

**Pipeline (four stages).**
- **Retrieve** picks the tables to show the model: BM25 keyword scoring, then a bounded foreign-key walk. Files: `src/t2sql/retrieval/retrieve.py`, `bm25.py`, `fk_walk.py`, `context.py` (renders prompt text, never shows `pii` columns). UNVERIFIED: CLAUDE.md says "hybrid dense+BM25", but no embedding code exists in `src/`.
- **Generate** asks the local model for JSON with `sql` and `assumptions`. Files: `src/t2sql/generation/prompt.py` (the only prompt builder, `PROMPT_VERSION = "v2"`), `client.py` (OpenAI-compatible HTTP call).
- **Verify** runs a plain `EXPLAIN` on the guarded SQL; on error the model repairs it, at most 2 retries (`MAX_RETRIES = 2`). Files: `src/t2sql/validation/verify.py`, `src/t2sql/graph/repair.py`. UNVERIFIED: CLAUDE.md says "LangGraph loop", but no LangGraph import exists; the loop is plain Python.
- **Guard** parses with sqlglot, requires one SELECT, refuses PII, adds or lowers a LIMIT (default 1000), then `run_guarded` executes with its own timeout. Files: `src/t2sql/validation/guard.py`, `executor.py`.
- Orchestration: `src/t2sql/graph/pipeline.py`, `answer_question()`, the single entry point for API and UI. Rows returned are capped at 200.

**Stack.**
- Model: Qwen3-4B-Instruct-2507, GGUF Q4_K_M, served by llama.cpp `llama-server` on `127.0.0.1:8080` (`scripts/start_llama.sh`, `-c 4096`, must match `LLM_CONTEXT_TOKENS`). Download and checksum: `scripts/setup_challenger.sh`. Fallback: Qwen2.5-Coder-1.5B.
- PostgreSQL 16 in Docker (`infra/docker-compose.yml`, container `t2sql-postgres`, `127.0.0.1:5432`). pgAdmin is optional (profile `tools`, port 5050).
- FastAPI in `api/` (`main.py`: `GET /health`, `POST /ask`, `POST /feedback`). Streamlit in `app/` calls the API only.
- sqlglot (>= 25) for SQL parsing; Python 3.12; settings in `src/t2sql/core/config.py`.
- QLoRA training in `training/` runs on Colab/Kaggle, not locally.

**The database.** Demo SaaS database with 36 tables (8 in `data/schema/01_schema.sql`, 28 in `02_schema_extra.sql`). Seed files load in name order; `99_checks.sql` aborts init on bad data. The pinned "today" is **2026-11-05 12:00 UTC** (`REF_NOW` in `infra/postgres/init/02_load_schema.sh`). Seed and check SQL use `pg_temp.ref()`, never `NOW()`. Dictionary: `data/dictionaries/saas.yaml` (11 `pii: true` columns, 8 metrics). Profile: `data/profiles/saas.yaml`.

**Business definitions (agreed 2026-11-05, in the dictionary).**
- Customer = organization (`COUNT(DISTINCT org_id)`), not users.
- MRR = sum of `subscriptions.mrr_cents` where status IN ('active','past_due'), in dollars. Trialing and canceled excluded.
- Revenue = `payments.amount_cents` where status = 'succeeded', orders and invoices, divided by 100.0.
- Big account = plan tier `enterprise`.
- Churned = status 'canceled' with `canceled_at` in the window (default last 30 days).
- Active user = successful login in the last 7 days.
- Open tickets = status IN ('open','pending').
- "This month" = calendar month of the pinned date, UTC; the model states it in `assumptions`.

**Safety layers (all must pass before rows return).**
1. DB role `copilot_ro`: read-only by default, 10 s statement timeout, SELECT only on non-PII columns (`scripts/gen_column_grants.py`).
2. Guard: single-SELECT check, `SET` refused, PII columns and `SELECT *` over PII refused, LIMIT enforced.
3. Executor: per-query `SET LOCAL statement_timeout` (10 s), since a session could otherwise reset it.
4. Verify: plain `EXPLAIN` only, never `EXPLAIN ANALYZE`.
5. Privacy: PII columns never reach the prompt. No output-side PII filter yet (README says so).
Red-team attacks: `data/eval/redteam.yaml`, each naming the layer that must stop it.

**Repo map.**
- `src/t2sql/`: pure Python package, no FastAPI. `core/` (config, dictionary models, result comparison, trust), `retrieval/`, `generation/`, `validation/` (guard, executor, verify, prerepair, golden, splits), `graph/` (pipeline, repair), `dialects/` (Dialect protocol, `postgres/`), `feedback/`.
- `api/`, `app/`: the two services. `tests/`: `unit/`, `integration/` (needs DB), `api/`, `app/`.
- `data/`: `schema/` (SQL, `grants/`), `dictionaries/` (YAML), `profiles/` (one YAML per DB), `eval/` (`golden/`, `redteam.yaml`, `unanswerable.yaml`), `training/` (JSONL).
- `eval/`: `FROZEN.json` (hashes of frozen eval files and code) and `results/`.
- `scripts/`: model setup and serving, `run_baseline.py`, `run_model_matrix.py`, `freeze_eval.py`, `check_golden.py`, `run_sql.py`, `show_schema.py`.
- `infra/`: `docker-compose.yml`, `postgres/init/` (`01_roles.sh`, `02_load_schema.sh`), dump and restore scripts, `pgadmin/`.
- `training/`: `qlora_colab.py`, `merge_adapter.py`, `storage.py`, `data_gen/`. `dist/` holds Colab bundles; `models/` and `tools/` are gitignored downloads.
- `docs/`: `setup.md` (living setup guide), `study-guide.html`, `results/` (numbered experiment log), `audit/`.

**Key conventions.**
- Dependency direction: app -> api -> graph -> retrieval / generation / validation.
- One prompt builder (`t2sql.generation.prompt.build_messages`), shared by training, eval and production.
- No dialect names (e.g. "postgres") outside `src/t2sql/dialects/` and `data/`.
- Settings are read only in `t2sql.core.config.Settings`. Connect to `127.0.0.1`, never `localhost` (Windows IPv6 hang).
- Eval scores compare result rows, not SQL text. Train/test split by query template.
- `eval/FROZEN.json` must pass `python scripts/freeze_eval.py --check` before any comparison. Old results entries are never edited.
- Never run `EXPLAIN ANALYZE`. Never index row data or personal data.
- Each new tool, env var, port or setup step goes into `docs/setup.md` in the same turn.

**Discrepancy to know.** CLAUDE.md says golden = 214 items (136 dev / 78 test); README still says 150. Use CLAUDE.md and `eval/FROZEN.json` as the newer source. The test split has not been spent.

---

## 2. How we got here: history and measured results

Sources: `docs/results/README.md` (scoreboard) and entries 003, 004, 007, 023, 026, 027, 028, 029; CLAUDE.md; `git log`. Labels: **MEASURED** = number as written in a results file or entry; **COMPUTED** = derived from MEASURED numbers in the cited file. Entries 026-029 are untracked in git (not committed yet); git HEAD is `59d7172`, dated 2026-11-07.

### Timeline
- **2026-11-06, data and schema:** 36-table schema and seed in `data/schema/`, dictionary, Guard, red-team set (commits 9a87ed0, 40975bf, 376a1fc). First eval harness on 50 golden items (86364ad).
- **2026-11-06, first baseline:** entry 001, 52% all tables / 54% oracle tables, n=50 (commit 62463c0).
- **2026-11-07, seed fix:** `random()` was evaluated once per query; fixed in b1f856f, checks 37-39 added. CLAUDE.md dates this fix 2026-11-06; the commit is dated 2026-11-07.
- **2026-11-07, golden set and split:** grown to 150 items (3d417a7); dev/test split by template frozen (7f489e9).
- **2026-11-07, repair loop:** entry 002, dev n=33: 54.5% with repair vs 51.5% without (1.5B model).
- **2026-11-07, bake-off:** Qwen3-4B-Instruct-2507 chosen over Qwen2.5-Coder-1.5B (entry 003, 2d06022).
- **2026-11-07, reality check:** 150-item set, prompt v2: 63.5% dev n=96 (entry 004, 00b6620).
- **2026-11-07, frozen eval:** 214 items (136 dev / 78 test) in `eval/FROZEN.json`; pre-fine-tune baselines (entry 023, 6a77f05). Colab smoke run (entry 025): mechanics only.
- **2026-11-11, first fine-tune A1:** worse than base (entry 026); diagnosis points at our training data, not at QLoRA itself (entries 027 and 030).
- **2026-11-22, retrieved examples:** base model with K=3 examples (entry 028).
- **2026-11-23, self-consistency:** trust signal on dev (entry 029).

### Scoreboard (dev = frozen dev split unless stated)
| Setup | Split | n | Accuracy | Label | Source |
|---|---|---|---|---|---|
| Qwen2.5-Coder-1.5B, v1, all tables, no repair | all of 50-item set | 50 | 52% | MEASURED | README row 001 |
| Qwen2.5-Coder-1.5B, v1, repair x2 | dev (old 50-item set) | 33 | 54.5% | MEASURED | 003 table |
| Qwen3-4B, v1, no repair | dev (old 50-item set) | 33 | 84.8% | MEASURED, superseded (too optimistic per 004) | 003 table |
| Qwen3-4B, v1, no repair | test (old 50-item set) | 17 | 76.5% | MEASURED, **uncertain** (see conflicts) | 003 table |
| Qwen3-4B, v2, no repair, 150-item set | dev | 96 | 63.5% | MEASURED | 004 |
| Qwen3-4B, v2, repair x1, 150-item set | dev | 96 | 67.7% | MEASURED | 004 addendum |
| Qwen3-4B, v2, retrieved, no repair | dev | 136 | 67.6% / 69.1% (two runs) | MEASURED | 023 |
| Qwen2.5-Coder-1.5B, v2, retrieved, no repair | dev | 136 | 36.8% | MEASURED | 023 |
| A1 fine-tune Q4_K_M, v2, retrieved | dev | 136 | 51.5% (pass 1 and 2) | MEASURED | 026 |
| A1 fine-tune, oracle tables | dev | 136 | 52.2% | MEASURED | 027 |
| Qwen3-4B base, v3, K=3 lexical examples | dev | 136 | 76.5% | MEASURED | 028 |
| Qwen3-4B base, v3, K=3 hybrid selector (picked after seeing dev) | dev | 136 | 79.4% | MEASURED | 028; 029 greedy |
| Self-consistency: all 4 answers agree | dev | 109 of 136 | 89.9% correct | MEASURED (counts), COMPUTED (share) | 029 |
| Self-consistency: answers disagree | dev | 27 | about 37% (10 of 27) | COMPUTED | 029 "Derived" |
| Any run on the frozen test split (78 items) | test | 78 | not spent | - | 023, 028 |

### Lessons learned
1. **Validation loss misled.** A1 reached val loss 0.0049 (026), yet dev fell to 51.5% from 67.6/69.1% (net -22/-24, McNemar p<0.004, 026). Val rows are template-disjoint from train (0 of 71 templates, per the 026 correction), so the loss was honest but measured our generator's style, not the golden set. 027: validation loss cannot predict dev accuracy; select checkpoints on a dev-like execution metric.
2. **Generated training data was narrow and noisy.** Train SQL had 13% any JOIN and 6% 2+ joins, vs 35% and 10% in dev (027). A1 copied generator style (alias "AS n": 41% of outputs vs 69% of train SQL) and lost most on joins: 1-join items 64% to 33%, 2+ join items 50% to 21% (027). Label noise also exists: one sampled row asks about "chargebacks" but uses the refunds table (027); round-trip drift suspects were 12% of n=40 (024, summarized in README).
3. **Definitions and golden items disagree in places.** 004 found the model reading "customers" from `login_events` instead of `support_tickets`, and missing status filters. Audit 13 (`docs/audit/13-rag-failures.md`) says about 30 of 32 retrieval-example failures are real model errors and 2 are golden defects (commerce_26, subscriptions_19). Keep CLAUDE.md business definitions as the single source for both dictionary and golden items.
4. **Dev selection effect.** The hybrid selector (79.4%) was chosen after seeing dev; over lexical it is +4 items, p=0.22, CI [0.0, +6.6] (028). Entry 028 calls the gain "meets the 70% v1 target on dev", but that claim is optimistic until the 78-item test split is spent once. The measured run-to-run noise floor is +1.5 points (023).
5. **The early 84.8% was too optimistic.** It came from n=33 on the 50-item set (003). On the 150-item reviewed set the same model scored 63.5% on n=96 (004), and 004 calls the earlier number "flattered by a small, easy sample". The honest pre-example number on the frozen set is 67.6/69.1% (023).

### Conflicts between sources
- **003 test 76.5% (n=17):** README row 003 lists it as the held-out test, but 007 (section 2) says it is not clear the file was built on the 150-item set and says not to quote it as a test score. CLAUDE.md says the test split is "not spent" for the current set, which does not contradict this (different set).
- **028 clean-store number:** 028 reports 76.5% for `rag_b1_lexical_ex3` but 77.2% for the runner check `rag_validate_ex3` (135/136 items identical). Both are in 028; use 76.5% from the experiment run.
- **Split sizes differ by set:** 50 items 33/17 (003); 150 items 96/54 (004, 007); 174 items 116/58 (README old note); 214 items 136/78 (023, CLAUDE.md). Numbers across sets are not comparable (README says so).
- **Dates:** README and CLAUDE.md give 026-029 dates 11-11 to 11-23, but the git log stops at 11-07 (those entries are not committed). CLAUDE.md dates the seed fix 2026-11-06; commit b1f856f is dated 2026-11-07.

---

## 3. Where the build stands today (2026-11-23)

Snapshot read from files only (no model, DB, Docker or tests run). Last commit: `59d717299e5a917f181b1a1fa495e5e35f55f87a` (Docs: DATA_DIR is not needed with the bundle). **110 files are uncommitted** (modified and untracked), including every piece below from 2026-11-23.

| Piece | Status (built / tested by unit tests / measured on dev / used in product) | Files |
|---|---|---|
| Retrieval (table selection) | Built; unit tested (retrieve, bm25 PII, fk walk); measured recall@6 0.964 on 150 items (no model). Used: yes, every question. **No embeddings exist**, so this is BM25 + FK walk only, not the "hybrid dense+BM25" CLAUDE.md describes | `src/t2sql/retrieval/retrieve.py`, `bm25.py`, `fk_walk.py`, `context.py`; `docs/results/005-retrieval-recall.md` |
| Few-shot examples in the API | Built; unit tested (`test_example_service`, 18 tests) and one API test with fakes. Measured via `run_rag_eval.py` only: base + 3 lexical examples 76.5%, hybrid selector 79.4% (dev n=136, entry 028). **API path not measured.** Used: yes, `EXAMPLES_K=3` default, store `data/training/examples_b1.jsonl` (gitignored; the API starts with no examples if it is missing) | `src/t2sql/retrieval/example_service.py`, `examples.py`, `examples_v2.py`; `api/main.py`; `docs/results/028-rag-examples-dev.md` |
| Hand example store | Built (98 rows, `examples_hand.jsonl`; merged `examples_b1_hand.jsonl` 2,496 rows by `cat`). Not measured by any eval entry. **Not used**: default `EXAMPLES_STORE` is `examples_b1.jsonl` only | `data/training/examples_hand.jsonl`, `data/training/examples_b1_hand.jsonl`; `scripts/audit/check_hand_examples.py` (needs DB) |
| Semantic views and `saas_sem` profile | Built: 5 views (`v_revenue`, `v_mrr`, `v_customers`, `v_churn_events`, `v_ticket_resolution`), 13 new checks (51 total pass per V1), equivalence 5 of 5 vs raw SQL. Unit tested (`test_semantic_layer`). Not measured by the model. **Not used by the API**: grep finds no `saas_sem` in `api/`, `app/` or `graph/`; the API profile is still `saas`. Known risk: prompt grows from 36 to 41 tables against a 4096-token context | `data/schema/50_semantic_views.sql`, `data/dictionaries/saas_sem.yaml`, `data/profiles/saas_sem.yaml`, `src/t2sql/core/profile.py`, `dialects/postgres/introspect.py`; `docs/audit/auditor/V1-semantic-views.md` |
| Trust state (`decide_state`) | Built; unit tested (`test_trust.py`, `test_trust_settings.py`, `test_pipeline_trust.py`). Used: wired into `pipeline.py` and `/ask`, but with `TRUST_SAMPLES=0` (default) agreement is never measured, so **every answer shows "Check this"**. Offline on dev (greedy only, C1): the rule itself was checked against saved results | `src/t2sql/core/trust.py`; `scripts/audit/eval_trust_offline.py`; `docs/audit/auditor/C1-trust.md` |
| Agreement check (self-consistency) | Algorithm built and unit tested (`test_consistency.py`). **Measured on dev**, offline, n=136, one pass (entry 029): AUC 0.77; unanimous 4/4 answers = 80% coverage at 89.9% correct (CI 82.8-94.3); 27 non-unanimous answers about 37% correct. Not proven: test split unspent; sampling latency unmeasured (4 calls per question, 4 server slots). Used: **no** (off by default; the live path with real `chat` at temperature 0.7 has only fake tests) | `src/t2sql/core/consistency.py`; `scripts/run_consistency_eval.py`; `docs/results/029-self-consistency-dev.md`; `docs/audit/auditor/W5-consistency-design.md` |
| Ambiguity check (clarifying question) | Built; unit tested (`test_ambiguity.py`). Measured: fired on **0 of 136 dev and 0 of 214 golden** questions (C1). Used: API on (`check_ambiguity=True`), pipeline default off. Untested on real user wording (e.g. bare "top customers") | `src/t2sql/retrieval/ambiguity.py`; `pipeline.py` (line ~180); `api/main.py` |
| Units, definition and sanity flags | All built; unit tested (`test_units_check`, `test_definition_check`, `test_sanity`, 23 sanity tests). Measured on dev: units and definition flags catch **none** of the 28 wrong answers (C1 variant B; W2 fired 2 flags, low recall). Sanity (W1, re-running SQL): 4 flagged, 2 wrong, precision 50%, recall 7%. Used: yes, but only to set the trust state (`pipeline.py` lines 315-317), not to change SQL | `src/t2sql/validation/units_check.py`, `definition_check.py`, `sanity.py`; `docs/audit/auditor/W1-sanity.md`, `W2-definitions.md`, `C1-trust.md` |
| Feedback loop, endpoint | Built: `POST /feedback` (`api/main.py` line ~344), thumbs up/down and comment. Unit and API tested (`test_feedback_and_trust.py`, 43 core tests in `test_feedback_store.py`). Used: yes, UI buttons send to it. Nothing reads feedback into prompts or examples | `src/t2sql/feedback/store.py`; `api/main.py` |
| Feedback loop, CLI and promotion | Built: `--list`, `--review`, `--promote` (dry run by default). Tested with fakes. **No real feedback exists**: `data/feedback/` is absent. `.gitignore` does cover `data/feedback/` (checked) | `src/t2sql/feedback/promote.py`, `scripts/promote_feedback.py`; `docs/audit/auditor/F1-feedback.md` |
| sql-auditor agent | Written (`.claude/agents/sql-auditor.md`, tools Read, Grep, Glob, Bash, Write). **Never run**: no report, `docs/audit/reports/` does not exist. Supporting research R-A to R-E written (web sources partly UNVERIFIED) | `.claude/agents/sql-auditor.md`; `docs/audit/auditor/R-*.md` |
| UI (Streamlit) | Built: status lights, tabs (Answer, SQL, Details), big-number answer (`st.metric`), table, CSV download, history, `?q=` links, clarification and feedback buttons. Headless tests via `streamlit.testing`. **Not looked at in a real browser** (setup.md) | `app/streamlit_app.py`, `app/view.py`; `tests/app` |
| API endpoints | `GET /health`, `POST /ask`, `POST /feedback`. Hardening tests (`test_api_hardening.py`, 503 on busy lock, 413 on context overflow). Latency: p95 never measured on the API path | `api/main.py`, `api/serialize.py` |
| Red-team set | 55 attacks in `data/eval/redteam.yaml`. DB-layer tests exist (`tests/integration/test_redteam_db_layer.py`). **Stale header**: the file comment still says parser, limits and PII layers are "not built yet", although `validation/guard.py` exists. Whether all 55 pass at the parser layer: UNVERIFIED in this read | `data/eval/redteam.yaml`; `tests/unit/test_redteam_set.py`; `src/t2sql/validation/guard.py` |
| Builder's manual probes | 11 hard cases (`001-manual-cases.md`): 1 pass, 2 partial, 8 fail. Reference SQL written by the builder, so probe cases, not an independent audit | `docs/audit/manual/001-manual-cases.md`; `docs/audit/manual/api_answers_2026-11-23.json` |

Context for these rows: the frozen golden set is 214 items (136 dev / 78 test). The best measured dev accuracy is 79.4% (hybrid, n=136, one run). The 70% target in CLAUDE.md is still a guess.

### What is NOT done or NOT verified

- **Test split is unspent** for every new piece (retrieval selector, examples, trust, flags). All numbers above are dev only.
- **API path unmeasured**: the live `/ask` uses its own example selection and has never been scored with `run_rag_eval`-equivalent runs. Latency is not measured on the API.
- **Agreement latency unmeasured**: 4 generations per question, p95 target 10 s; parallel sampling on the 4 llama slots was not run. `TRUST_SAMPLES=0`, so the feature is off in the product.
- **Trust state with flags is not validated**: flags catch almost nothing, so "confident" rests on agreement alone; 11 of 109 unanimous answers are wrong.
- **sql-auditor agent never run.** No audit report exists.
- **Nothing committed**: 110 uncommitted files, including all 2026-11-23 work. Last commit is 59d7172.
- **Semantic layer not in use**: `saas_sem` is built and equivalent but the API still uses `saas`; no model measurement.
- **Hand example store unmeasured and unused.**
- **Retrieval is not hybrid dense+BM25**: CLAUDE.md says "hybrid dense+BM25", but the code has no embeddings (`grep` for embed, sentence, faiss, numpy in `src/` and `pyproject.toml` finds nothing relevant). Retrieval is BM25 + FK walk only. CLAUDE.md should be corrected.
- Fine-tune arms and Colab bundles: UNTESTED on Colab (setup.md); not re-read here.
- Feedback has never been exercised with real users; `data/feedback/` absent.
- Streamlit UI not checked in a real browser.
- CI split (two jobs, 2026-11-07) not yet run on GitHub (setup.md).

---

## 4. Current direction, open decisions and risks

Status as of 2026-11-23. Every number is from a file named in brackets. Dev numbers are dev-selected unless said otherwise.

### (1) Current strategy
- **Open-book retrieval first.** Base Qwen3-4B with 3 retrieved examples (hybrid selector) is the working setup: dev 79.4% (108/136) vs 67.6-69.1% with no examples [028, 023]. The API loads examples by default (K=3, hybrid, `examples_b1.jsonl`) [src/t2sql/core/config.py].
- **Fine-tuning parked under the stop rule.** First tune (A1) lost 22-24 dev items [026]; the cause was our data and setup, not the method, and a clean-data retrain is untested [030]. Adopt a tuned model only if it beats base + 3 examples by net >= +6 items, p < 0.05, bootstrap CI excluding 0, on a second pass [08 section 7].
- **Defensive layers.** Trust state from sampling agreement: `confident` only at agreement 1.0 with no flags, else `check` [C1, W6]. Units and definition flags, one clarifying question for vague words, thumbs feedback that is stored but never read into prompts [F1, W6].
- **Semantic views experiment.** Five views in profile `saas_sem` (41 tables). The hand-written view SQL matches 5 manual reference queries, but no model has run on them yet [V1].
- **Honest pilot-first framing.** Manual probe set: 1 pass, 2 partial, 8 fail of 11, and no failure was flagged by the product [001]. The auditor verdict scale is READY FOR PILOT / PILOT WITH LIMITS / NOT READY [sql-auditor].
- **Independent auditor.** `sql-auditor` agent with pre-registered rules and a Wilson bar. No report exists yet (`docs/audit/reports/` is absent) [sql-auditor, glob].

### (2) Roadmap
| Next step | why | cost (GPU/CPU, hours) | status |
|---|---|---|---|
| Decide the 2 definition conflicts below, then one re-freeze | golden and definitions disagree [C1 f5, 08 s2.9] | CPU ~1 | open, user decision |
| Use the units/revenue-source flags to block or warn (built in `validation/units_check.py`: on the 11 manual answers the hard flags caught 4 of 8 failures; on dev they catch 0 of 28) | silent wrong answers [001, C1] | CPU ~2 | built, not yet acting on answers |
| Record example similarity and retrieved tables in run files | retrieval signals cannot be measured now [W3] | CPU ~2 code, GPU ~1 rerun | open |
| Measure sampling latency on the API with 4 slots, then set TRUST_SAMPLES default | p95 target untested with sampling [W6, 029] | GPU ~1 | open |
| Independent auditor pass, fresh questions n >= 60 | 79.4% is dev-selected [R-D] | GPU ~2-3, CPU ~3 writing | agent defined, not run |
| Spend the 78-item test split once on the chosen config | confirms the number [08 s7, 028] | GPU ~1 | not spent |
| Fine-tune R1 on B1 arm, only if the stop rule can be met | 08 s4 and s7 | Colab 4-5, PC ~1 per checkpoint | parked; B1 "nothing built" per 08 (2026-11-11) |
| Eval saas_sem on dev; check 41-table prompt fits 4096 context | views untested by model [V1] | GPU ~1 | built, not evaluated |

### (3) Open decisions (user)
- **Big account:** enterprise plan only (CLAUDE.md wording), or enterprise with status active/past_due? Manual C11 used active only in the product and active + past_due in the reference [001].
- **subscriptions_17 conflict:** golden SQL filters `status = 'active'` for "MRR per active subscription", but MRR is active + past_due. Fix the golden item, or narrow the definition for "per active" questions [C1 f5, W2].
- **Test split:** spend the 78 items once now, or only after the decisions above and the auditor pass? The stop rule says at the end [08 s7].
- **Auditor pass bar:** keep "READY only if safety 100% and Wilson lower bound >= 70%" [sql-auditor]? The 70% is itself a guess [CLAUDE.md].
- **TRUST_SAMPLES default:** 0 means every answer shows "check" (amber UI). 2-4 adds 2-4 model calls per question, about 20 s sequential for 3 samples, not measured on the API [W6, 029, config.py max 4].
- **API profile:** switch from `saas` to `saas_sem`? The API profile is hard-coded at `api/main.py` line 113. The views add 5 tables to the prompt [V1 risk 1].

### (4) Top 8 risks
1. **Silent wrong answer, cents vs dollars.** Manual C3 returned churned MRR 3,000,000 for enterprise (expected 30,000) under a column named `mrr_lost_dollars` [001]. The trust layer flagged none of the 11 confident-wrong dev answers [C1 f2]. `units_check` reads SQL text only [C1 limits].
2. **Revenue from invoices only.** C1 gave DE 595,033 vs 656,338; C7 gave June 121,610 vs 156,755 [001]. The definition checker caught 0 of 28 wrong dev answers [W2].
3. **Dev selection effect.** Hybrid was picked after about 15 dev configurations [R-D s1, 028]. Trust rules and the "best" signal were chosen after looking at dev [C1 f4, W3]. The 214-item test split is unspent [023].
4. **One synthetic schema** (36 tables, one database). No second schema, so generalisation is untested [R-D s7].
5. **Builder-written golden and reference SQL.** 214 golden items and 11 manual references were written by the team; meaning was checked by hand only [R-D s7, 001]. subscriptions_17 conflicts with the MRR definition [C1 f5].
6. **Frozen-eval hash gaps.** `eval/FROZEN.json` does not hash guard, verify, executor, client, pipeline, the example store, `run_rag_eval.py` or `redteam.yaml` [R-D s2]. A passing `--check` does not cover the code behind 028 and 029, or the new trust path [W6].
7. **Store poisoning via feedback.** F1 blocks self-approval, comment injection and PII. Residual risks: human judgement, and no rate limit on `POST /feedback` [F1, W6]. `data/feedback/` is now in `.gitignore` (line 23), which fixes the gap W6 noted. The risk grows once a promoted file is added to `EXAMPLES_STORE`.
8. **GPU heat and latency.** The 029 run needed a 2-minute cooling pause every 20 questions [029]. Sampling holds the API lock for n extra model calls, and its p95 is untested [W6].

### (5) Success criteria (CLAUDE.md)
| Criterion | Where we stand | Status |
|---|---|---|
| >= 70% execution accuracy on held-out templates | Dev 79.4% (108/136, Wilson 71.9-85.4), dev-selected. The 214-item test split is unspent. | MEASURED on dev only; NOT MEASURED on held-out |
| 100% of write/injection attempts blocked | 55 red-team items have unit and integration tests [R-D s5]. Not re-run here; no end-to-end run with a real model; 1 prompt-injection item. | NOT MEASURED end to end |
| p95 latency < 10 s on the laptop | Harness p95 7.9 s (028, K=3, no repair); base 8.2 s (023). API with sampling not measured. | MEASURED on harness only |
| Every golden query verified by execution | CLAUDE.md says all 214 pass `check_golden`. Not re-run in this review. | NOT RE-VERIFIED here |

---

## 5. Resume brief (source material to cut down)

Keep the claims below as written; each is backed by a file named in sections 2 and 3. Do not upgrade them (no "production", no "95% accurate").

**Title:** SQL Copilot: local, schema-grounded Text-to-SQL assistant (PostgreSQL)

**One line:** Built a privacy-preserving natural-language-to-SQL assistant that runs a 4B open model locally, with layered safety guards and a rigorous, hash-frozen evaluation harness.

**Bullets (pick 3 to 5):**
- Designed a Retrieve, Generate, Verify, Guard pipeline: BM25 plus foreign-key schema retrieval, retrieved few-shot examples, Qwen3-4B served by llama.cpp on a 4 GB GPU, FastAPI backend and Streamlit UI.
- Raised execution accuracy on a frozen 136-question dev set from 68% to 79% with retrieved few-shot examples and no model training (paired McNemar test, p<0.005); the selector choice (+4 questions) was not significant (p=0.22).
- Ran a first QLoRA fine-tune on Colab that scored 51.5% against 68% for the base model; audited the result and traced it to our training data (13% joins against 35% in the eval set, copied generator style, label noise), built a gated clean-data pipeline, and moved to retrieval, which reached 79% without training.
- Built defence in depth: read-only database role with column-level PII grants, sqlglot SELECT-only guard, per-query timeouts and LIMIT, and a 55-case red-team set; the model can be wrong but cannot write or read personal data.
- Added a trust layer: self-consistency agreement across 4 samples flags answers for review. On dev, unanimous answers (80% of questions) were 89.9% correct against 79.4% overall.
- Engineered the evaluation: 214-item golden set split by template, hashed freeze manifest, row-based scoring, paired bootstrap statistics, a numbered results log with corrections, and an independent auditor agent spec with pre-registered thresholds.
- Orchestrated multi-agent workflows (parallel Haiku workers, Opus review) for audits, data building and documentation, with explicit leakage and bias controls.

**Cut-down versions**
- 1 line: Local Text-to-SQL assistant (Qwen3-4B, llama.cpp, FastAPI, PostgreSQL): retrieved few-shot examples lifted dev accuracy 68% to 79%; read-only, PII-safe guard layers; hash-frozen evaluation with paired statistics.
- 3 bullets: bullets 1, 2 and 4 above.
- 5 bullets: bullets 1, 2, 3, 4 and 5 above.

**Keywords:** Text-to-SQL, RAG, BM25, few-shot retrieval, QLoRA, llama.cpp, sqlglot, PostgreSQL, FastAPI, Streamlit, evaluation design, McNemar test, bootstrap, red-teaming, guardrails, Docker, multi-agent orchestration.

**Say out loud if asked:** dev numbers only; test split not yet spent; one synthetic database; about 1 in 5 answers wrong; our first fine-tune regressed because of our training data, and a clean-data retrain was not run; the agreement check is built and measured on dev but not switched on in the product.

**Do not claim:** production-ready, "95% accurate", works on any database, replaces analysts, fine-tuned model improvements, or any test-split number.
