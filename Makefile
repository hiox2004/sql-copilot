# Shortcuts for the everyday commands. Run from the repo root with the venv active.
# Needs GNU make (Git Bash ships none by default; install with `choco install make` or run the
# commands in the comments directly). Every target is also listed in docs/setup.md.

COMPOSE = docker compose -f infra/docker-compose.yml --env-file .env
PY ?= python

.PHONY: up down test lint dataset baseline-dev

# Start Postgres (36 tables, seeded, consistency-checked on first start). Needs .env.
up:
	$(COMPOSE) up -d --wait

# Stop Postgres. Data survives; add -v by hand to wipe it.
down:
	docker compose -f infra/docker-compose.yml down

# Unit tests, then database-backed integration tests (skipped when Postgres is down).
test:
	pytest -q

# Ruff lint (no auto-fix).
lint:
	ruff check .

# Build the QLoRA training file from the schema (data/training/train.jsonl, gitignored).
dataset:
	$(PY) -m training.data_gen.build_dataset

# Score the dev split of the golden set with the model server running (scripts/start_llama.sh).
baseline-dev:
	$(PY) scripts/run_baseline.py --split dev
