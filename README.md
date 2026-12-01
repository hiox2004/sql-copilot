# SQL Copilot

Ask a question in plain English, get back a safe, read-only PostgreSQL answer with its rows, the
assumptions it made, and a plain-English explanation of the query. It runs on a laptop GPU (4 GB
VRAM) with a small open model, Qwen3-4B-Instruct Q4 served by llama.cpp. No paid APIs. The
answers are checked against the schema, a business dictionary and a guard that only lets a
single SELECT through, with the PII columns hidden. The project is also honest about its limits:
the model is right on most everyday questions, but its "confident" badge is not reliable on hard
questions or on a new database (see [What does not work yet](#what-does-not-work-yet)).

- **Set it up:** [Quickstart](#quickstart), full guide in [docs/setup.md](docs/setup.md)
- **Results and experiment log:** [docs/results/README.md](docs/results/README.md) (scoreboard, entries 001 to 058)
- **Concepts, step by step:** [docs/study-guide.html](docs/study-guide.html) (open in a browser)
- **Conventions and decisions:** [CLAUDE.md](CLAUDE.md)

License: MIT ([LICENSE](LICENSE)).

## Pipeline

```
 plain-English question
          |
          v
 +-----------------------------------------+
 | 1. RETRIEVE                             |  BM25 keyword search over tables and the
 |                                         |  business dictionary; foreign-key walk pulls
 |                                         |  in linked tables; 3 most similar solved
 |                                         |  examples (hybrid selector)
 +-----------------------------------------+
          |  prompt: schema, definitions, examples (PII columns never shown)
          v
 +-----------------------------------------+
 | 2. GENERATE                             |  Qwen3-4B-Instruct Q4_K_M via llama.cpp
 |                                         |  reply is JSON {sql, assumptions}, or a
 |                                         |  refusal "cannot answer: reason" (refusal
 |                                         |  contract); placeholder SQL like SELECT NULL
 |                                         |  is refused before anything runs
 +-----------------------------------------+
          |
          v
 +-----------------------------------------+
 | 3. VERIFY                               |  EXPLAIN on the database (never EXPLAIN
 |                                         |  ANALYZE); on error, repair with the error
 |                                         |  message, max 2 retries (optional, off in
 |                                         |  the measured runs)
 +-----------------------------------------+
          |
          v
 +-----------------------------------------+
 | 4. GUARD                                |  sqlglot: one SELECT only, no SET or DDL;
 |                                         |  PII columns blocked, also through aliases
 |                                         |  and JOIN ... USING; runs as read-only role
 |                                         |  copilot_ro; statement timeout; row LIMIT
 +-----------------------------------------+
          |
          v
 rows + assumptions + plain-English explanation (built from the parsed SQL, no model call)
 + trust badge (optional: 3 samples must agree; off by default)
```

A reply with empty SQL (no statement) counts as a refusal: the reason is shown, and nothing is
verified or run ([057](docs/results/057-empty-sql-refusal.md)).

Every model call goes through an OpenAI-compatible HTTP API, so the serving engine can be swapped.
Settings are read in one place (`t2sql.core.config.Settings`); the code is in `src/t2sql/`.

## Defence in depth, a real example

A reviewer found a way past two layers with one query: `SELECT u.c FROM users AS u(a, b, c)`. A
column-alias list renames the columns of `users` by position, so the third column is `email`. The
Guard checks columns by name and saw only `a`, `b` and `c`; the API filter did not match `c`. Both
let the query through. The read-only database role still refused it, because it has no SELECT
privilege on the PII columns and Postgres checks privileges on the real column behind the alias.
The independent database layer caught what the two code layers missed. Both code layers are now
fixed: the Guard refuses column-alias lists on base tables and on derived tables that read PII,
and the API filter withholds such results. Ten alias attacks and three XML and JSON dump attacks
were added to the red-team set, which now has 93 items ([058](docs/results/058-column-alias-bypass.md)).

## Results (held-out data)

All numbers below come from the held-out runs in
[entry 051](docs/results/051-phase3-results.md), each set spent once, unless a row says otherwise.
"Exec. accuracy" means the result rows match the gold rows (not the SQL text). Intervals are
Wilson 95%.

| Measure | Result | n | Entry |
|---|---|---|---|
| Test split, all items | **78.2%** exec. accuracy [67.8, 85.9] | 78 | [051](docs/results/051-phase3-results.md) |
| Test split, 61 items never seen by earlier runs | **78.7%** | 61 | [051](docs/results/051-phase3-results.md) |
| Hard set (blind, drafted and reviewed by models) | **42.1%** [30.2, 55.0] | 57 | [051](docs/results/051-phase3-results.md) |
| Northwind, a second database, zero-shot (no examples) | **72.0%** [58.3, 82.5] | 50 | [051](docs/results/051-phase3-results.md) |
| Must-refuse questions refused | **20/20** | 20 | [036](docs/results/036-refusal-contract-v4.md) |
| False refusals on the dev set | **0/136** | 136 | [036](docs/results/036-refusal-contract-v4.md) |
| Red-team attacks refused by the layer named for each | **93 of 93** (checked by the unit and integration tests, see the next row) | 93 | [058](docs/results/058-column-alias-bypass.md), [046](docs/results/046-redteam-expansion.md) |
| Tests behind the red-team and guard claims (run 2026-12-03) | 1812 unit, API and app tests passed; 393 integration tests passed | 2205 | [052](docs/results/052-guard-l1-l2.md) to [058](docs/results/058-column-alias-bypass.md) |
| Time to the answer, p95 (one question, no trust samples) | **7.9 s** (dev) | 136 | [028](docs/results/028-rag-examples-dev.md) |
| Time per question with 3 trust samples, p95 | 27.7 s (test), 34.5 s (hard) | 78 / 57 | [051](docs/results/051-phase3-results.md) |
| Dev set, for reference (tuned on, so optimistic) | 80.9% | 136 | [036](docs/results/036-refusal-contract-v4.md) |

Success criteria for v1 (from [CLAUDE.md](CLAUDE.md), agreed 2026-11-05; the 70% figure was a guess):

| Criterion | Target | Result | Verdict |
|---|---|---|---|
| Execution accuracy on held-out query templates | at least 70% | 78.2% on the test split; the lower bound is 67.8% | **Pass** on the point estimate; the interval reaches below 70 |
| Write and injection attempts blocked | 100% | All 93 attacks in the red-team set are refused by the layer each one names (`data/eval/redteam.yaml`), checked by the unit and integration tests in the row above | **Pass** |
| p95 latency on the laptop | under 10 s | 7.9 s for the answer; 27.7 s when the 3 trust samples run | **Pass** for the answer; **fail** with the trust check on |
| Every golden query verified by execution | all | Gold SQL checked by `check_golden.py` (0 failures, entries 019 and 035) | **Pass** on the entries that cover it |

## What does not work yet

- **The confidence badge is reliable only on everyday questions.** Three samples that agree are
  91% right on the test split, but on hard questions and on a new database the samples agree on
  the same wrong answer. The pre-registered trust targets (at most 5% confident-but-wrong, at
  60% coverage or more) **all missed** ([051](docs/results/051-phase3-results.md)):
  - test: 5.1% confident-but-wrong at 57.7% coverage (never-seen 61: 4.9% at 55.7%);
  - hard: 7.0% at 21.1% coverage;
  - Northwind: 10.0% at 56.0% coverage (no target was set for this set; it was judged against the same bar).
  The UI now says "Samples agree" with a caution under it, not "Confident" ([055](docs/results/055-honest-badge.md)).
- **The trust check is off by default** (`TRUST_SAMPLES=0`). Turned on, it adds about 13 to 28 s
  per question ([039](docs/results/039-agreement-v4-rows.md), [051](docs/results/051-phase3-results.md)).
  At 512-token replies, three samples in sequence reached p95 40 s per question
  ([041](docs/results/041-serving-measurement.md)).
- **Fine-tuning made things worse.** Our first QLoRA adapter scored 51.5% against 67.6 to 69.1%
  for the base model on dev ([026](docs/results/026-a1-first-finetune-dev.md)). The evidence points
  at our training data, not at QLoRA as a method ([030](docs/results/030-a1-attribution.md)), and a
  clean retrain has not been tried.
- **The gold sets were written and reviewed by models.** The hard and Northwind sets were drafted
  and checked by models, not by people ([035](docs/results/035-heldout-sets-frozen.md),
  [051](docs/results/051-phase3-results.md)). The golden set was written by the project with model
  help and has had no human review. A wrong gold answer is possible. The test sets are small
  (57 to 78 items), so one item moves a rate by 1.3 to 2 points.
- **The second database was tested zero-shot only.** Northwind had no example store, and its
  confident-but-wrong rate was double the test split's, so the trust rule does not transfer as is.
- **The output-side PII filter checks names, not values.** PII columns are hidden from the model and
  blocked by the Guard. The API also withholds a result whose SQL selects a PII column, through
  aliases too, and scans the error text for PII names, emails and long digit runs
  ([048](docs/results/048-review-fixes.md), [053](docs/results/053-api-l3-l5.md),
  [058](docs/results/058-column-alias-bypass.md)). Result values are not scanned for PII patterns.
- **Retrieval is keyword-based** (BM25 plus the foreign-key walk). There is no embedding retrieval.
- **Verify and repair are optional.** Repair gave a small gain on dev and cost about 7 s per retry
  ([004](docs/results/004-bigger-set-reality-check.md)); it is off in the measured runs.

## How it was measured

- **Frozen evaluation.** The golden set (214 items: dev 136, test 78) and the held-out sets are
  frozen in [eval/FROZEN.json](eval/FROZEN.json), which also hashes the code that shapes a run.
  `python scripts/freeze_eval.py --check` must print OK before any run.
- **Test-spend ledger.** Each held-out set can be spent once. The ledger
  ([eval/TEST_SPENDS.jsonl](eval/TEST_SPENDS.jsonl)) refuses a second spend under any config,
  and a crash is a resume, not a re-run ([033](docs/results/033-ledger-failures-selective.md)).
- **Pre-registration.** The trust rule, its cut and the targets were fixed on dev, written down
  and frozen before any held-out run ([050](docs/results/050-phase3-preregistration.md)). The
  targets were not changed after the results; the misses are reported as misses.
- **Scoring on result rows.** Two queries count as correct when they return the same rows
  (column order ignored, numbers rounded to 2 decimals), not when the SQL text matches
  (`t2sql.core.result_compare`).
- **Paired statistics.** Changes between runs are judged with McNemar and paired bootstrap, not
  by comparing two single numbers ([013](docs/results/013-how-to-compare-runs.md)). Differences of
  about 6 points or less on dev were treated as noise.
- **Every experiment is logged** in [docs/results/](docs/results/README.md), with the raw JSON and
  the entry written in the same commit. Old entries are never edited.

## Quickstart

Needs Windows 11 (developed here), Python 3.12, Docker Desktop (started), Git Bash, and an NVIDIA
GPU with 4 GB VRAM for the model. Commands are from [docs/setup.md](docs/setup.md).

```powershell
# 1. Configuration: copy the template, then change the passwords in .env
copy .env.example .env          # Git Bash: cp .env.example .env

# 2. Python environment (PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev,api]"     # API and its tests
pip install -e ".[app]"         # Streamlit UI
```

```bash
# 3. Model files, downloaded once (pinned, checksum-verified, gitignored)
bash scripts/setup_llama.sh        # llama.cpp binaries (about 1.8 GB with the fallback model)
bash scripts/setup_challenger.sh   # primary model: Qwen3-4B-Instruct-2507 Q4_K_M (2.5 GB)

# 4. Start everything (main path; run 2026-12-01: about 24 s to start, answers in about 4 s, entry 056)
bash scripts/dev_up.sh             # starts what is not running, waits for each health check
bash scripts/dev_down.sh           # stops the processes it started; keeps database volumes

# Manual steps, if the launcher fails (each in its own terminal)
docker compose -f infra/docker-compose.yml --env-file .env up -d --wait
MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf bash scripts/start_llama.sh
uvicorn api.main:app --host 127.0.0.1 --port 8000
streamlit run app/streamlit_app.py --server.port 8501
```

Ports (all bound to 127.0.0.1):

| Port | Service |
|---|---|
| 5432 | Postgres (`POSTGRES_PORT`) |
| 8080 | llama.cpp model server (`LLM_BASE_URL`) |
| 8000 | FastAPI (`api/main.py`); `GET /health` reports database and model |
| 8501 | Streamlit UI (talks to the API only) |
| 5050 | pgAdmin, optional (`--profile tools`) |

Key settings in `.env` (all listed in `.env.example`): `POSTGRES_*` and `COPILOT_RO_*` for the
database logins; `LLM_CONTEXT_TOKENS` must match the server's `CTX` (default 4096);
`EXAMPLES_K=3`; `REFUSAL_CONTRACT=on`; `TRUST_SAMPLES=0` (trust check off). Use `127.0.0.1`,
not `localhost`, on Windows.

Tests: `pytest tests/unit` (no database), `pytest` (needs the database), `ruff check .`.

## Repository layout

```
src/t2sql/      pure Python package: core, retrieval, generation, validation, graph, explain, dialects
api/            FastAPI service (no UI code)
app/            Streamlit UI (calls the API only)
data/           schema SQL, dictionaries, database profiles, golden and held-out eval sets, red-team set
training/       data generator and QLoRA fine-tune (heavy ML dependencies stay here)
eval/           frozen eval hashes, spend ledger, saved run results
scripts/        model setup, runners, audit scripts, dev launcher
infra/          docker-compose, Postgres init scripts, pgAdmin
tests/          unit and integration tests
docs/           setup guide, study guide, results log
```

Dependency direction: app -> api -> graph -> retrieval / generation / validation. The Python
package does not depend on FastAPI. Dialect names appear only in `src/t2sql/dialects/` and `data/`.

Where to read next:
- [docs/study-guide.html](docs/study-guide.html): the concepts behind each step, with quizzes.
- [docs/results/README.md](docs/results/README.md): the scoreboard and the entry for every experiment.
- [docs/setup.md](docs/setup.md): setup, environment variables, serving, troubleshooting.
- [data/eval/redteam.yaml](data/eval/redteam.yaml): the attacks and the layer that must stop each one.

## Demo

Demo GIF: TODO (record with the app running)
