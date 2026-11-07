# Setup guide

Everything needed to get this project running on a fresh Windows machine, and how each piece works.
**This file is a living document:** every new setup step (tools, services, environments) is appended here when it is introduced.

Last updated: 2026-11-07 (baselines for both models at commit bf4faca, arms A1-A3 and per-arm bundles, fine-tune runbook 022, code hashes in freeze_eval, matrix provenance and --strict).

## Status at a glance

| Piece | Status | Section |
|---|---|---|
| Git repo (public, MIT) | Done | [Repository](#repository) |
| Python 3.12 virtual environment + `t2sql` package (editable) | Done | [Python](#python-environment) |
| Postgres 16 in Docker (36 tables, seeded) | Done | [Docker](#docker-compose) |
| pgAdmin (database browser) | Done, optional | [pgAdmin](#pgadmin-optional-database-browser) |
| Snapshots and scratch database | Done | [Snapshots](#snapshots-and-the-scratch-database) |
| Claude Code tutor agent + `teach` skill | Done | [Claude Code](#claude-code) |
| `pyproject.toml`, pytest, ruff, VS Code interpreter setting | Done (204 tests passing) | [Python](#python-environment) |
| Guard (`validation/guard.py`) and executor (`validation/executor.py`) | Done, tested against the red-team set | (library code, no setup) |
| GitHub Actions CI (`.github/workflows/ci.yml`) | Done: first green run 2026-11-06 (34 s); split into two jobs 2026-11-07, **split not yet run on GitHub** | [CI](#continuous-integration-ci) |
| Root `README.md` (overview, quick start, safety layers, honest numbers) | Done 2026-11-07 | [README](../README.md) |
| `Makefile` (`up`, `down`, `test`, `lint`, `dataset`, `baseline-dev`) | Done 2026-11-07; needs GNU make on Windows, commands also listed in README | [Make targets](#make-targets) |
| `.pre-commit-config.yaml` (ruff only, optional) | Done 2026-11-07, **hook not yet run here** | [Make targets](#make-targets) |
| `.env.example` (every variable read by `Settings`) | Done 2026-11-07, checked against `core/config.py` | [Environment variables](#environment-variables-env) |
| Draft dictionary generator (`scripts/draft_dictionary.py`) | Done | [Draft dictionary](#draft-dictionary-generator) |
| FastAPI service (`api/`) and Streamlit UI (`app/`) | Done (API tested with attacks; UI v2 2026-11-07: status lights, big-number answers, tabs, CSV, history, `?q=` links; tested headlessly with `streamlit.testing`, not yet looked at in a real browser) | [API and UI](#api-and-ui) |
| llama.cpp + Qwen2.5-Coder-1.5B GGUF (local model serving) | Downloaded by script, pinned and checksum-verified | [Local model serving](#local-model-serving-llamacpp) |
| Training data generator (`training/data_gen/`) | Written, not yet run in this setup | [Training data and QLoRA](#training-data-and-qlora-added-2026-11-07) |
| QLoRA fine-tune script (`training/qlora_colab.py`) for Colab/Kaggle | Written, **UNTESTED** (no GPU on the PC) | [Training data and QLoRA](#training-data-and-qlora-added-2026-11-07) |
| Retrieved few-shot examples (`run_baseline.py --examples K`, `answer_question`) | Built, unmeasured (see `docs/results/006`, `012`) | [Measuring the model](#local-model-serving-llamacpp) |
| Deterministic column pre-repair (`--prerepair`, default on with `--repair`) | Built, unmeasured (see `docs/results/008`, `012`) | [Measuring the model](#local-model-serving-llamacpp) |
| Value hints in the context (`--value-hints`) | Built, unmeasured (see `docs/results/009`, `012`) | [Measuring the model](#local-model-serving-llamacpp) |
| Abstention eval (`data/eval/unanswerable.yaml`, scorer) | Built, unmeasured (see `docs/results/011`) | [Measuring the model](#local-model-serving-llamacpp) |
| Frozen eval (`scripts/freeze_eval.py`, `eval/FROZEN.json`) | Written and run; `--check` must print OK before any comparison (see `docs/results/017`) | [Pre-fine-tune tooling](#pre-fine-tune-tooling-added-2026-11-07) |
| Baselines, both models (`scripts/run_model_matrix.py`, entry 023, commit bf4faca) | Done: dev runs measured; test not spent | [Pre-fine-tune tooling](#pre-fine-tune-tooling-added-2026-11-07) |
| Training arms A1-A3 (`data/training/arms/<ARM>/`, manifests) | Built; audit passes (re-run before use). A4 blocked (entry 018) | [Training data pipeline](#training-data-pipeline-added-2026-11-07) |
| Per-arm Colab bundles (`scripts/make_colab_bundle.py --arm A1`) | Built into `dist/`; **UNTESTED on Colab** | [Pre-fine-tune tooling](#pre-fine-tune-tooling-added-2026-11-07) |
| Fine-tune runbook (`docs/results/022-finetune-runbook.md`) | Written; every GPU step UNTESTED | [Training data and QLoRA](#training-data-and-qlora-added-2026-11-07) |
| Model matrix harness (`scripts/run_model_matrix.py`) | Built, unit tested; dry run only (`--limit 3`). Full baseline **not run yet** (see `docs/results/017`, `020`) | [Pre-fine-tune tooling](#pre-fine-tune-tooling-added-2026-11-07) |
| Colab bundle (`scripts/make_colab_bundle.py`) | Written, **UNTESTED** on Colab | [Pre-fine-tune tooling](#pre-fine-tune-tooling-added-2026-11-07) |
| Checkpoint storage (`training/storage.py`) | Written, unit tested with temp dirs; not run on Colab | [Pre-fine-tune tooling](#pre-fine-tune-tooling-added-2026-11-07) |
| Training data pipeline (verbalize, qfilter, repair pairs, abstain rows, assumptions, audit, coverage) | Each step written; end-to-end run not verified as one sequence (see `docs/results/020`) | [Training data pipeline](#training-data-pipeline-added-2026-11-07) |
| Server settings `CTX` and `LLAMA_EXTRA` (`scripts/start_llama.sh`) | Built; `CTX` default 4096 | [Pre-fine-tune tooling](#pre-fine-tune-tooling-added-2026-11-07) |

## Prerequisites

| Tool | Used for | Check |
|---|---|---|
| Windows 11 | Host OS (project developed here) | |
| Python 3.12 | Package code, venv | `python --version` |
| Docker Desktop (running) | Postgres, pgAdmin | `docker --version`, `docker compose version` |
| Git + GitHub CLI (`gh`) | Version control, repo creation | `git --version`, `gh auth status` |
| Git Bash (ships with Git) | Running the `.sh` helper scripts | |

Hardware this was planned around: Ryzen 5 5600H, 15.4 GB RAM, RTX 3050 Laptop with 4 GB VRAM. Docker Desktop must be **started** before any `docker` command works (otherwise: "failed to connect to the docker API").

## Repository

```
git clone https://github.com/hiox2004/sql-copilot.git
cd sql-copilot
```

`.gitattributes` forces LF line endings for `*.sh`. Without it, Windows checkouts convert them to CRLF and the scripts fail inside Linux containers.

## Python environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
python -m pip install --upgrade pip
```

Install the project and its dev tools (editable, so code changes take effect immediately):

```
pip install -e ".[dev]"
```

Everything is defined in [`pyproject.toml`](../pyproject.toml):

| Group | Packages | Why |
|---|---|---|
| Runtime | `pydantic`, `pyyaml`, `psycopg[binary]`, `python-dotenv` | Data models, YAML dictionary, Postgres driver, `.env` loading |
| Dev (`[dev]`) | `pytest`, `ruff` | Tests and lint/format checks |
| Not here on purpose | `trl`, `peft`, `bitsandbytes`, ML libraries | Heavy; they live with the training notebooks, not the API image |

Daily commands (venv activated):

| Goal | Command |
|---|---|
| Run all tests | `pytest` |
| Only fast unit tests | `pytest tests/unit` |
| Only database tests | `pytest -m integration` (auto-skipped if the DB is down) |
| Lint | `ruff check .` |
| Auto-fix lint / sort imports | `ruff check . --fix` |

Integration tests connect as the **read-only** role using values from `.env`, so start Docker first. `setuptools>=77` is required because the license is declared as the SPDX string `MIT` (the older table form is deprecated).

## Environment variables (`.env`)

```
copy .env.example .env      # PowerShell;  cp .env.example .env  in Git Bash
```

Then edit the passwords. `.env` is gitignored; `.env.example` is the committed template.

| Variable | Meaning |
|---|---|
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Main database and its admin account |
| `POSTGRES_PORT` | Host port for Postgres (default 5432) |
| `COPILOT_RO_USER`, `COPILOT_RO_PASSWORD` | The **read-only** role the copilot uses at run time |
| `PGADMIN_EMAIL`, `PGADMIN_PASSWORD` | Only used by the optional pgAdmin container |

Optional overrides (all have defaults; read by `t2sql.core.config.Settings`):

| Variable | Default | Meaning |
|---|---|---|
| `REF_NOW` | `2026-11-05 12:00:00+00` | The pinned "today". Must include a timezone. Also read by the DB loader script; a unit test keeps the two defaults equal |
| `DB_HOST` | `127.0.0.1` | Database host. Do not use `localhost` on Windows: it tries IPv6 first and hangs |
| `LLM_BASE_URL` | `http://127.0.0.1:8080/v1` | OpenAI-compatible model server (llama.cpp, later) |
| `LLM_READ_TIMEOUT_S` | `60` | Max seconds the API waits for the model server to send data (must be in (0, 600]). The connect timeout is fixed at 3 s. A question that exceeds it returns 503 |
| `LLM_CONTEXT_TOKENS` | `4096` | Model context window in tokens (prompt + reply), must match `CTX` in `scripts/start_llama.sh`. Before each model call the API estimates tokens (chars / 3.5 + the 512-token reply) and shrinks the prompt (value hints, then examples, then the lowest-ranked tables). If it still does not fit, `/ask` returns 413. Must be in [256, 131072] |

## Docker Compose

All services are defined in [`infra/docker-compose.yml`](../infra/docker-compose.yml). **Always run compose from the repo root** and pass the env file:

```
docker compose -f infra/docker-compose.yml --env-file .env <command>
```

### Services

| Service | Image | Container | Host port | Starts by default? |
|---|---|---|---|---|
| `postgres` | `postgres:16` | `t2sql-postgres` | `127.0.0.1:5432` | Yes |
| `pgadmin` | `dpage/pgadmin4:latest` (floating tag) | `t2sql-pgadmin` | `127.0.0.1:5050` | No (profile `tools`) |

Both ports are bound to `127.0.0.1`, so they are reachable only from this machine, not from your network.

### How the `postgres` service is wired

| Piece | What it does |
|---|---|
| `environment: POSTGRES_*` | The official image creates the database and admin user on first start |
| `environment: COPILOT_RO_*` | Passed through so the init script can create the read-only role |
| volume `pgdata` | Named Docker volume holding the data files; survives stop/restart/`down` |
| mount `./postgres/init` -> `/docker-entrypoint-initdb.d` | Init scripts, run **once**, in name order, only when the data volume is **empty** |
| mount `../data/schema` -> `/schema` | The schema, seed and check SQL files, read-only |
| `healthcheck: pg_isready` | Reports "healthy" when Postgres accepts connections; `pgadmin` waits for it |

### What happens on first start (empty volume)

1. `01_roles.sh` creates the read-only role `copilot_ro` (`default_transaction_read_only = on`, `statement_timeout = 10s`).
2. `02_load_schema.sh` runs every `/schema/*.sql` file in name order, passing the pinned date as a psql variable:
   `01_schema.sql` -> `02_schema_extra.sql` -> `03_seed_core.sql` -> `04_seed_extra.sql` -> `99_checks.sql`.
3. `99_checks.sql` runs 36 consistency queries. **If any rule is violated it raises an error and the whole initialisation fails** (the container will not become healthy).
4. The loader grants `SELECT` on all tables to `copilot_ro`.

`ref_include.inc` (not a `.sql` file, so the loader skips it) defines `pg_temp.ref()`, the pinned "now". Seed and check SQL must use it instead of `NOW()`.

### Everyday commands

| Goal | Command |
|---|---|
| Start Postgres | `docker compose -f infra/docker-compose.yml --env-file .env up -d` |
| Is it healthy? | `docker ps` |
| Open a SQL shell | `docker exec -it t2sql-postgres psql -U admin -d saas` |
| Read-only shell (as the copilot) | `docker exec -it -e PGPASSWORD=<COPILOT_RO_PASSWORD> t2sql-postgres psql -h localhost -U copilot_ro -d saas` |
| View logs | `docker compose -f infra/docker-compose.yml logs postgres` |
| Stop, keep data | `docker compose -f infra/docker-compose.yml down` |
| Stop and **delete all data** | `docker compose -f infra/docker-compose.yml down -v` |
| Rebuild from scratch | `down -v`, then `up -d` (takes under a minute) |
| Run data checks on demand | `MSYS_NO_PATHCONV=1 docker exec t2sql-postgres psql -U admin -d saas -v ref_now="'2026-11-05 12:00:00+00'" -f /schema/99_checks.sql` |

### pgAdmin (optional database browser)

```
docker compose -f infra/docker-compose.yml --env-file .env --profile tools up -d pgadmin
```

Open <http://localhost:5050>. It runs in desktop mode (no login screen). The server entry comes from `infra/pgadmin/servers.json`; the first connection asks for the `POSTGRES_USER` password from `.env`. Stop it with `... --profile tools stop pgadmin`. Its settings live in the `pgadmindata` volume.

## Snapshots and the scratch database

Three ways the data is "saved": the seed files in git are the recipe (source of truth); `data/snapshots/saas.sql` is a plain-SQL snapshot; `saas_scratch` is a disposable copy.

| Goal | Command (Git Bash, repo root) |
|---|---|
| Write a snapshot | `bash infra/scripts/dump_db.sh` -> `data/snapshots/saas.sql` (gitignored) |
| Create / reset the scratch DB | `bash infra/scripts/restore_db.sh` -> database `saas_scratch` |
| Restore another snapshot | `bash infra/scripts/restore_db.sh data/snapshots/other.sql my_db` |

`restore_db.sh` refuses to overwrite the main database. Experiment (INSERT/UPDATE/DELETE, broken queries) only in `saas_scratch`; the copilot itself only uses the read-only role on `saas`.

## Continuous integration (CI)

`.github/workflows/ci.yml` runs on every push to `main` and every pull request, in two jobs:

- `lint-and-unit` (no Docker): `ruff check .`, then `pytest tests/unit -q`.
- `integration` (Docker Compose): `cp .env.example .env`, `up -d --wait` (builds the database and runs the consistency checks), then `pytest -q` for everything. If it fails, the last step prints the database log.

Both jobs use `setup-python` with pip caching. Status: the single-job version was **verified** on 2026-11-06 (lint, database build and all tests, 34 seconds). The two-job split of 2026-11-07 is **not yet run on GitHub**. Action versions are unchanged: GitHub warns that Node 20 actions (`checkout@v4`, `setup-python@v5`) are deprecated; bump them when newer majors are confirmed.

## Make targets

`Makefile` in the repo root (run from the repo root, venv active; needs GNU make, which Windows does not ship; the commands are the same without make):

| Target | Runs | Notes |
|---|---|---|
| `make up` | `docker compose -f infra/docker-compose.yml --env-file .env up -d --wait` | Needs `.env` |
| `make down` | `docker compose -f infra/docker-compose.yml down` | Data kept; wipe with `-v` by hand |
| `make test` | `pytest -q` | Unit plus database tests (DB tests skip when the DB is down) |
| `make lint` | `ruff check .` | |
| `make dataset` | `python -m training.data_gen.build_dataset` | Writes `data/training/train.jsonl` |
| `make baseline-dev` | `python scripts/run_baseline.py --split dev` | Needs the model server on 127.0.0.1:8080 |

Optional pre-commit hook (ruff only, config in `.pre-commit-config.yaml`): `pip install pre-commit`, then `pre-commit install` once. It runs `ruff --fix` on staged files. Status: the config is written, the hook has not been exercised on this machine yet.

## Swapping in a rebuilt database without losing the old one

When seed files change, you can test the new data first without touching the real database (this is how the login seed was fixed on 2026-11-06):

```
docker exec t2sql-postgres psql -U admin -d postgres -c "CREATE DATABASE saas_fix"
# load each file: psql -d saas_fix -v ref_now="'2026-11-05 12:00:00+00'" -f /schema/<file>.sql   (prefix with MSYS_NO_PATHCONV=1 in Git Bash)
# when happy (no open connections): ALTER DATABASE saas RENAME TO saas_old; ALTER DATABASE saas_fix RENAME TO saas;
docker exec t2sql-postgres psql -U admin -d saas -c "GRANT SELECT ON ALL TABLES IN SCHEMA public TO copilot_ro"
```

`saas_old` is the previous version; drop it (`DROP DATABASE saas_old`) once you are sure. A fresh volume (`down -v`, `up -d`) always builds the current seed files.

## Local model serving (llama.cpp)

The copilot talks to a local model server over an OpenAI-compatible HTTP API (`LLM_BASE_URL`, default `http://127.0.0.1:8080/v1`). Two scripts manage it; nothing is installed system-wide.

```
bash scripts/setup_llama.sh     # once: download + verify + extract (about 1.8 GB)
bash scripts/start_llama.sh     # run the server on 127.0.0.1:8080 (Ctrl+C to stop)
```

### Exactly what is downloaded, and from where

| File | Size | Source | SHA-256 (verified by the script) |
|---|---|---|---|
| `llama-b12175-bin-win-cuda-12.4-x64.zip` (llama.cpp build b12175, Windows x64, CUDA 12.4) | 289 MB | `github.com/ggml-org/llama.cpp/releases/download/b12175/` | `cc6d557c...c39c0985` |
| `cudart-llama-bin-win-cuda-12.4-x64.zip` (CUDA 12.4 runtime DLLs) | 391 MB | same release | `8c79a9b2...e32ae1d6` |
| `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf` (the model, 4-bit) | 1.1 GB | `huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF`, pinned to commit `f86cb2c1...` | `cc324af0...933bb046` |

Full hashes are in `scripts/setup_llama.sh`. Licence of the model: Apache-2.0 (not gated, checked 2026-11-06). llama.cpp is MIT. Note: llama.cpp "releases" are automated nightly builds (all marked pre-release), so the build is pinned by tag.

### Where it lands (all gitignored, never committed)

| Path | Content |
|---|---|
| `tools/downloads/` | The two zip files, kept so re-runs need no re-download |
| `tools/llama.cpp/b12175/` | Extracted binaries (`llama-server.exe`, ...) plus the CUDA DLLs next to them |
| `models/qwen2.5-coder-1.5b-instruct/` | The GGUF model file |

### Why these choices
- **CUDA 12.4 build:** the NVIDIA driver here (580.x) supports CUDA 13.0, and a 12.4 build runs on it. The 13.5 build might need a newer driver, so it is avoided.
- **Q4_K_M:** the usual balance of size and quality; 1.1 GB leaves plenty of the 4 GB VRAM for the context.
- **Fallback:** if the GPU build misbehaves, the Vulkan build (`llama-b12175-bin-win-vulkan-x64.zip`, 38 MB, no CUDA runtime needed) works on NVIDIA too; swap the zip name and hash in the script.
- **Verification:** every download is checked against a pinned SHA-256 and deleted on mismatch; extraction is repeated whenever its stamp file (`tools/llama.cpp/b12175/.extracted-from`) is missing or differs. The hashes come from GitHub's and Hugging Face's own metadata recorded on 2026-11-06 (trust on first download, not an independent signature), and the extracted executable is not re-hashed at start-up. The server binds to `127.0.0.1` only.
- **Re-running** the setup script is safe: valid files are skipped.

### Measuring the model (baseline)

With the database up and the server running: `python scripts/run_baseline.py --mode all` (whole schema in the prompt) and `--mode oracle` (only the tables each golden answer needs, i.e. what perfect retrieval would give). Results go to `eval/results/`. Extra flags: `--split dev|test|all` (tune on dev; use test only for final numbers), `--mode all|oracle|retrieved` (`retrieved` uses the real table retriever), `--repair` (EXPLAIN check plus up to 2 repair retries; `--retries N` sets the cap), `--prerepair` / `--no-prerepair` (deterministic column rename before a retry; default on iff `--repair`), `--examples K` (0-3 retrieved few-shot examples from `data/training/train.jsonl`, prompt becomes v3 when used; default 0), `--value-hints` (list allowed values of small closed columns in the context; default off), `--label NAME`. The model read timeout is set with `LLM_READ_TIMEOUT_S` (see Environment variables; default 60 s, raise it for slow CPU-bound runs). Every experiment gets an entry in `docs/results/`. The prompt also contains the dictionary's reference SQL for metrics, as production will, so metric-style questions are partly answered in the prompt; read scores with that in mind.

## Draft dictionary generator

Reads the live database structure (as the read-only role; no rows) and writes a draft dictionary for a person to complete. Needs the database running and `pip install -e ".[dev]"` done (this adds `sqlglot`).

```
python scripts/draft_dictionary.py saas      # -> data/dictionaries/saas.draft.yaml
```

The profile `data/profiles/saas.yaml` says which dialect and schema to read. `*.draft.yaml` is gitignored (regenerate any time); the finished `saas.yaml` is what gets committed. Pipe-free and safe to re-run: it only overwrites the draft file.

## API and UI

Two optional groups in `pyproject.toml`: `api` (FastAPI, uvicorn, httpx) and `app` (Streamlit, requests).

```
pip install -e ".[dev,api]"        # API and its tests (CI installs this)
pip install -e ".[app]"            # add the Streamlit UI
uvicorn api.main:app --port 8000   # start the API (needs the DB; the model is optional for /health)
streamlit run app/streamlit_app.py # the UI, talks to API_URL (default http://127.0.0.1:8000)
```

| Endpoint | Purpose |
|---|---|
| `GET /health` | `{"status","db","model"}`. Never fails: `db` and `model` are booleans (model = `GET {LLM_BASE_URL}/models` within 2 s) |
| `POST /ask` `{"question": "..."}` | 3 to 500 characters. Returns the answer JSON (`ok`, `sql`, `rows`, `assumptions`, ...). HTTP 200 even when `ok` is false; 422 for bad input; 503 when the DB or model server is down; 502 when the model's reply was cut off (`answer truncated`); 413 when the prompt cannot fit `LLM_CONTEXT_TOKENS` even after shrinking |

UI features (`app/`): status lights from `/health` (cached 15 s), example questions in the sidebar, a "Recent" list that re-shows old answers without calling the model, one-value answers as a big number, tables with CSV download (formula-looking text is neutralised), tabs Answer / SQL / Details (Details says when repair or the broad-search fallback ran), and shareable links such as `http://127.0.0.1:8501/?q=How%20many%20customers%20do%20we%20have%3F` (runs once on load). Display rules live in `app/view.py`; the page itself is tested with `pytest tests/app -q` (fake HTTP, no servers needed). Accent colour is set in `.streamlit/config.toml`; background and text follow light/dark.

The API holds one read-only database connection and answers one question at a time (a lock). `API_URL` is read only by the UI. Tests: `pytest tests/api -q` (uses a fake model, so no model server is needed; DB tests skip when the DB is down).

## Claude Code

| File | Role |
|---|---|
| `CLAUDE.md` | Project memory loaded every session: pipeline, layout, conventions, commands |
| `.claude/settings.json` | `"agent": "tutor"`: default agent for new sessions (restart Claude Code in this folder to apply) |
| `.claude/agents/tutor.md` | Teaching-first agent: explain, build, recap, check question |
| `.claude/skills/teach/SKILL.md` | Lesson format and rules for extending the study guide; invoke with `/teach` |

Study material: open `docs/study-guide.html` in a browser (single self-contained file).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `failed to connect to the docker API` | Docker Desktop is not running. Start it and retry |
| Init script changes have no effect | Init scripts run only on an empty volume. `down -v` then `up -d` |
| Container never becomes healthy | Likely a failed consistency check or SQL error: `docker logs t2sql-postgres` |
| `psql: ... C:/Program Files/Git/schema/...: No such file` | Git Bash rewrites `/schema/...` paths. Prefix the command with `MSYS_NO_PATHCONV=1` |
| `.sh` script fails with `\r: command not found` | CRLF line endings. Run `sed -i 's/\r$//' <file>`; `.gitattributes` prevents it for new checkouts |
| Port 5432 or 5050 already in use | Change `POSTGRES_PORT` in `.env`, or stop the other program |
| VS Code shows "Unresolved import: yaml / pydantic" though tests pass | The editor is using a different Python. `.vscode/settings.json` points it at `.venv`; if it still shows, press Ctrl+Shift+P, "Python: Select Interpreter", choose `.venv`, then "Developer: Reload Window" |
| A Python script that connects to the DB hangs for a long time | Host was `localhost` (IPv6 first). Use `127.0.0.1` (the default in `Settings`) |
| Windows blocks `Activate.ps1` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |

## Training data and QLoRA (added 2026-11-07)

Two steps, run on different machines. Nothing here needs a GPU on the PC.

**1. Generate the training data (on the PC, needs the database running).**

| Goal | Command |
|------|---------|
| Build the training file | `python -m training.data_gen.build_dataset` (from the repo root, venv active) |
| Keep at most N examples | add `--limit N` |
| Output | `data/training/train.jsonl` (gitignored, regenerated from the seed, never committed) |

The generator fills templates from the introspected schema, executes every candidate through the Guard and the read-only role, drops duplicate SQL shapes and questions that are too close to the golden set. Dev and test templates are excluded.

**2. Fine-tune on Colab or Kaggle (untested so far).** The steps are in [`training/README.md`](../training/README.md). In short: push the repo or upload `train.jsonl` and `src/`, open a GPU runtime (T4 is enough for 4B in 4-bit), run `training/qlora_colab.py` cell by cell, download the adapter, export a Q4_K_M GGUF with llama.cpp, place it in `models/<name>/`, then serve and evaluate it locally as in the baseline section.

Known to need checking on the first run: trl and peft API versions, fp16 on T4 (bf16 on A100/L4), and Colab disk space for the merged model (about 8 GB). Record every fix in `docs/results/`.

## Planned setups (not done yet)

These are decided but not installed. Each gets a full section above when it is done.

- **Retrieval libraries** (sentence-transformers, rank_bm25, networkx) and **LangGraph** as those stages are built.


## Challenger / primary model download (added 2026-11-07)
`bash scripts/setup_challenger.sh` downloads Qwen3-4B-Instruct-2507 Q4_K_M (2.5 GB, Apache-2.0) from `huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF` (a community re-pack of Qwen's weights), pinned to commit `a06e946b...`, SHA-256 `3605803b...c67e597` checked, into the gitignored `models/qwen3-4b-instruct-2507/`. It fits the 4 GB GPU with about 300 MB spare (3.77 GB used at `-c 8192`). Serve it with `MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf bash scripts/start_llama.sh`.

## Pre-fine-tune tooling (added 2026-11-07)

Everything below runs from the repo root, venv active, database up for the scripts that need it.
The status of each piece is in [`docs/results/020`](results/020-prefinetune-status.md).

### Frozen eval and the model matrix

```bash
python scripts/freeze_eval.py                 # write eval/FROZEN.json (SHA-256 of golden files, split rule, dictionary, profile, prompt version, item counts)
python scripts/freeze_eval.py --check         # must print OK; exit 1 if anything changed since freezing
python -m pytest -q tests/unit/test_model_matrix.py
python scripts/run_model_matrix.py --only qwen3-4b --limit 3   # dry run only, not a result
python scripts/run_model_matrix.py            # full dev baseline for the default models (two dev runs each)
python scripts/run_model_matrix.py --model my-tuned=models/tuned/x-Q4_K_M.gguf   # add a tuned model (LABEL=PATH, repeatable)
python scripts/run_model_matrix.py --include-test   # test split, once per model set, for final numbers only
```

The matrix starts `llama-server` on 127.0.0.1:8080 for each model with the same flags as `start_llama.sh`, waits for `/health`, runs `run_baseline.py --mode retrieved` (prompt v2, no repair), samples peak VRAM with `nvidia-smi`, and stops the server. Exit code 2 means the frozen eval no longer matches; exit code 3 means something already listens on 8080 (stop it first). Output: `eval/results/matrix_<model>_<run>.json` and `eval/results/matrix_summary_<time>.md`. Compare models only with the `compare_runs.py` verdicts in the summary.

Stop a server on Windows with `taskkill //IM llama-server.exe //F`. `pkill` does not exist in Git Bash on this machine.

### Server settings: `CTX` and `LLAMA_EXTRA`

`scripts/start_llama.sh` reads two environment variables besides `MODEL`:

| Variable | Default | Meaning |
|---|---|---|
| `MODEL` | `models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf` | GGUF file to serve |
| `CTX` | `4096` | Context window passed as `-c`. Must equal `LLM_CONTEXT_TOKENS` in `.env` (default 4096). Entry 016 measured peak VRAM 3165 MiB at 4096 and 3741 MiB at 8192 on the 4 GB card |
| `LLAMA_EXTRA` | empty | Extra raw llama-server flags, word-split and appended, e.g. `LLAMA_EXTRA="--flash-attn"`. Passed through unchanged; check the server log to confirm each flag is accepted |

Example: `CTX=4096 MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf bash scripts/start_llama.sh`.

### Colab bundle

```bash
python scripts/make_colab_bundle.py           # -> dist/colab_bundle.zip and dist/colab_bundle.zip.sha256
python scripts/make_colab_bundle.py --strict  # fail if any data file is missing
```

The zip holds `data/training/{train,val,train_25,train_50}.jsonl` (whichever exist), a `manifest.json` (sizes, SHA-256, git commit), the prompt builder source for reference, `training/masking.py`, `training/sweep.yaml` and `requirements-train.txt`. It never includes `.env`. **UNTESTED on Colab.**

### Colab training environment variables

Read by `training/qlora_colab.py` (set them in the notebook before the training cell; the defaults are in the file):

| Variable | Default | Meaning |
|---|---|---|
| `MODEL` | `qwen3-4b` | Model label used by the notebook (the file comments name the 1.5B model as the alternative) |
| `SMOKE` | `0` | `1` = 50 rows, 20 steps, prints peak memory. Run this first |
| `LR` | `2e-4` | Learning rate |
| `R` | `16` | LoRA rank |
| `EPOCHS` | `2` | Epochs |
| `SAVE_EVERY` | `50` | Optimizer steps between checkpoints |
| `HF_TOKEN` | unset | Optional. If set, checkpoints also go to a private Hugging Face repo. Never printed |
| `HF_REPO` | `your-user/sql-copilot-ckpts` | The private HF repo name used with `HF_TOKEN` |

Checkpoints are written to local disk, then copied to Drive (`/content/drive/MyDrive/sql_copilot/ckpts`), Kaggle output (`/kaggle/working/ckpts`) and the HF repo when configured. A failing backend is logged and skipped. Resume picks the newest complete checkpoint on any backend. The library is `training/storage.py` (no CLI); see the study guide section "Checkpointing for an unreliable Colab".

## Training data pipeline (added 2026-11-07)

Order of the steps, as the code is written. Outputs are gitignored in `data/training/`. Nothing here has been run end to end as one sequence; **NOT VERIFIED as a whole**.

| # | Command | Needs | Reads -> writes |
|---|---|---|---|
| 1a | `python -m training.data_gen.build_dataset --export-pool data/training/pool.jsonl` | DB (read-only role), slow: every query runs twice | templates -> Verifier -> verified records `{sql, tables, pattern, template, question}` (no chat messages yet) |
| 1b | `python -m training.data_gen.build_dataset --assemble [--verbalized P] [--repair P] [--abstain P --with-abstain] [--pool P] [--out-dir DIR]` | DB (schema) | pool + optional verbalized, repair, abstain rows -> chat rows, composition targets, `train.jsonl`, `val.jsonl`, learning-curve subsets, `val_paraphrase.jsonl`, manifest |
| 2 | `python -m training.data_gen.verbalize --input PATH [--output PATH] [--limit N] [--model-label NAME] [--seed N]` | DB and model server (writes questions with the local model) | verified SQL records -> `verbalized.jsonl`. Resumable: finished SQL hashes are skipped; failures go to `<output>.failed.jsonl` |
| 3 | `python -m training.data_gen.qfilter --in verbalized.jsonl --out FILE [--per-sql 2] [--skeleton-cap N] [--report]` | none | candidate questions -> chosen questions (clean, reject, golden guard, consistency pick). `--report` prints reject reasons |
| 4 | `python -m training.data_gen.repair_pairs [--train PATH] [--n 500] [--seed 0] [--per-row 2] [--out PATH]` | DB | breaks verified SQL in realistic ways, keeps only failures the real verify step explains -> `repair.jsonl` (separate file) |
| 5 | `python -m training.data_gen.abstain_rows [--out PATH] [--seed 0]` | DB | refusal and ambiguity rows -> `abstain.jsonl` (ablation, not in `train.jsonl`; see `docs/results/018`) |
| 6 | `python -m training.data_gen.assumptions [--path FILE]` | none | read-only report of the assumption text the SQL implies |
| 7 | `python -m training.data_gen.audit [--dir DIR]` | none | leakage and safety checks on `data/training/*.jsonl`; **exits 1 on any violation** |
| 8 | `python -m training.data_gen.coverage [--train PATH] [--out PATH]` | DB | coverage report; by default **overwrites** `docs/results/015-training-coverage.md`, so pass `--out` to a scratch path for a dry look |

The `--assemble` step takes the verbalized output as qfilter's kept file (`--verbalized`), so qfilter runs before 1b. `--extra` is the older merge option of the v2 builder and is not the v3 path. **Status (2026-11-07, per the coordinator):** `data/training/train.jsonl` is a PLACEHOLDER built from templates plus schema shuffle only, until the verbalizer run finishes; rebuild with 1b after the verbalized file is complete. `val_paraphrase.jsonl` in `data/training/` is currently empty (0 bytes).

**Lessons from review (2026-11-07):**
- Base and tuned runs are comparable only when their code hashes match, not just the eval hashes. `scripts/freeze_eval.py` today hashes eval, dictionary, profile and prompt files only. A `code_sha256` field is planned but **is not in the script yet**.
- Training context is not serving context. Training rows show the gold tables plus 1-3 BM25 distractors (about a fixed share of rows show all tables, the fallback case). Serving uses retrieval. This is a known train/serve shift, not yet measured.

## Windows tip: stop a server

```
taskkill //IM llama-server.exe //F
```

Use the double slash inside Git Bash (a single `/` is read as a path). In PowerShell use `taskkill /IM llama-server.exe /F`.
