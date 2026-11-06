# SQL Copilot

Schema-grounded Text-to-SQL copilot (PostgreSQL first): a plain-English question goes in, a
safe read-only SQL query and its result (plus the assumptions it made) come out. A learning
project: a small open model, retrieval over the schema and a business dictionary, and a
verify-and-repair loop, all built step by step.

- **Set it up:** [docs/setup.md](docs/setup.md)
- **Learn the concepts:** open [docs/study-guide.html](docs/study-guide.html) in a browser
- **Project conventions and decisions:** [CLAUDE.md](CLAUDE.md)
- **Experiment log:** [docs/results/](docs/results/README.md)

License: MIT.

## Pipeline

```mermaid
flowchart LR
    Q[Question] --> R[Retrieve<br/>dense + BM25, dictionary,<br/>FK graph walk]
    R --> G[Generate<br/>Qwen3-4B-Instruct<br/>JSON: sql, tables_used, assumptions]
    G --> V[Verify<br/>EXPLAIN, repair with the error<br/>max 2 retries]
    V --> S[Guard<br/>read-only role, SELECT-only,<br/>timeout, LIMIT]
    S --> A[Rows + assumptions]
```

Retrieval is still being wired into the pipeline; generate, verify and guard run today. Every model call goes through an OpenAI-compatible HTTP API served by llama.cpp,
so the engine can be swapped.

## Quick start

Needs Windows 11 (developed here), Python 3.12, Docker Desktop (running) and Git Bash.
Full details and troubleshooting: [docs/setup.md](docs/setup.md).

```bash
# 1. Configuration: copy the template and change the passwords
cp .env.example .env

# 2. Database: 36 tables, seeded, consistency-checked (first start takes a minute)
docker compose -f infra/docker-compose.yml --env-file .env up -d --wait   # or: make up

# 3. Python environment (Git Bash; PowerShell: .\.venv\Scripts\Activate.ps1)
python -m venv .venv
source .venv/Scripts/activate
pip install -e ".[dev,api,app]"

# 4. Model server (llama.cpp, 127.0.0.1:8080). Download once, then serve the primary model
bash scripts/setup_challenger.sh
MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf bash scripts/start_llama.sh

# 5. API (FastAPI) and UI (Streamlit, talks to the API only), in two terminals
uvicorn api.main:app --port 8000
streamlit run app/streamlit_app.py
```

`GET /health` on the API reports whether the database and the model server are reachable.
Without the model server the API still starts and `/health` still answers; questions will fail.

## Tests, lint and shortcuts

| Goal | Command | Make target |
|---|---|---|
| Start / stop the database | `docker compose -f infra/docker-compose.yml --env-file .env up -d` | `make up` / `make down` |
| All tests (unit + database) | `pytest` | `make test` |
| Unit tests only (no database) | `pytest tests/unit` | |
| Lint | `ruff check .` | `make lint` |
| Build the QLoRA training file | `python -m training.data_gen.build_dataset` | `make dataset` |
| Score the dev split of the golden set | `python scripts/run_baseline.py --split dev` | `make baseline-dev` |

`make` needs GNU make (not installed by default on Windows). Optional pre-commit hook (ruff only):
`pip install pre-commit && pre-commit install`.

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs on every push to `main` and every
pull request: a lint and unit-test job, and a job that starts the same Docker database and runs
the full test suite.

## Repository layout

```
src/t2sql/      pure Python package (core, retrieval, generation, validation, graph, dialects)
api/            FastAPI service (talks to the graph, no UI code)
app/            Streamlit UI (only calls the API)
data/           schema SQL, dictionaries, database profiles, golden eval set
training/       data generator and QLoRA fine-tune (heavy ML deps stay here)
eval/           metrics and saved results
scripts/        model setup, baseline runner, helpers
infra/          docker-compose, Postgres init scripts, pgAdmin
tests/          unit and integration tests
docs/           setup guide, study guide, results log
```

Dependency direction: app -> api -> graph -> retrieval / generation / validation.

## Safety layers

A generated query must pass all of these before rows come back. The red-team set
([`data/eval/redteam.yaml`](data/eval/redteam.yaml)) names the layer that must stop each attack.

1. **Database role:** the copilot connects as `copilot_ro`, which is read-only by default, has a
   10 s statement timeout and only SELECT grants.
2. **Guard:** the SQL is parsed (sqlglot) and must be a single SELECT; `SET` and other
   session-level statements are refused.
3. **Executor:** sets its own timeout per query (`SET LOCAL`) and applies a row LIMIT.
4. **Verify:** plain `EXPLAIN` only (never `EXPLAIN ANALYZE`, which would run the query).
5. **Privacy:** columns flagged `pii: true` in the dictionary are never shown to the model.

Not built yet: an output-side PII filter. Parser-level red-team cases are added as each layer
lands.

## Current numbers (honest, 2026-11-07)

Measured on our own 150-item golden set (`data/eval/golden/`), which was written and checked by
execution, so it is small and may not match real users.

| Setup | Execution accuracy | Latency | Notes |
|---|---|---|---|
| Base Qwen2.5-Coder-1.5B, prompt v1, no retrieval (n=50, old set) | 52% (54% with perfect tables) | p95 about 4.5 s | ~25% of answers used invented columns |
| Qwen3-4B-Instruct, prompt v2, dev split (n=96) | 63.5% without repair; 67.7% with 1 repair retry | p95 17 s with retry | Hard questions: 35% |

- The earlier 84.8% / 76.5% (entry 003) came from the old 50-item set and is **too optimistic**; it is superseded.
- The **test split has not been spent yet**, so no held-out number exists.
- Targets (v1, agreed 2026-11-05; **the 70% accuracy figure is a guess**, to be revised after
  the first baseline): at least 70% execution accuracy on held-out templates; 100% of
  write/injection attempts in the red-team set blocked; p95 latency under 10 s on the laptop;
  every golden query verified by execution.
- Latency is **not yet met** when the repair loop runs (p95 17 s against the 10 s target).
- Next lever: training data and a QLoRA fine-tune (the generator and the Colab script are
  written, the fine-tune script is **untested**; it is meant to run on Colab or Kaggle, not on the laptop).

Every experiment is recorded in [docs/results/](docs/results/README.md).

## License

MIT, see [LICENSE](LICENSE).
