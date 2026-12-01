# 045 - One-command dev launcher (Phase 4 step 18)

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model runs; dry-run only)

## Hypothesis
Starting the stack means four terminals and a memorised order (Postgres, model, API, UI). A single
script that starts what is missing, in order, and waits for each health check, removes that friction.

## Change
- `scripts/dev_up.sh`: step 1 Postgres (`docker compose ... up -d`, wait for container health `healthy`),
  step 2 model server (`scripts/start_llama.sh` in the background, wait for `http://127.0.0.1:8080/health`),
  step 3 API (`.venv/Scripts/python.exe -m uvicorn api.main:app` on 127.0.0.1:8000, wait for `/health`),
  step 4 UI (Streamlit on 127.0.0.1:8501, wait for `/_stcore/health`).
- A step is skipped when its service already answers. `MODEL=...` overrides the model file.
- `--dry-run` prints the plan and starts nothing. `--no-ui` stops after the API.
- Each started process writes `.run/<name>.pid` and `.run/<name>.log` (`.run/` is gitignored).
- `scripts/dev_down.sh`: stops only the PIDs in `.run/` (UI, API, llama; Windows child trees via
  `taskkill /T`), then `docker compose ... down`. Never `-v`, so database volumes are kept.
- `tests/unit/test_dev_scripts.py` (9 tests): syntax, dry-run plan order and URLs, model override,
  `--no-ui`, dry-run creates no `.run/`, down never wipes volumes, bad option exits 2, no `localhost`.
- `scripts/start_llama.sh` is unchanged (owned by another agent).

## Setup
Not run for real: another agent is using the GPU, llama-server and the database. Only `bash -n`,
`--dry-run` and the unit tests were used.

## Results
| Check | Result |
|---|---|
| `bash -n` on both scripts | OK |
| `pytest tests/unit/test_dev_scripts.py -q` | 9 passed |
| `ruff check` on the new test file | clean (the repo has 51 unrelated existing ruff findings) |
| `dev_up.sh --dry-run`, `--dry-run --no-ui`, `dev_down.sh --dry-run` | plans as expected; `.run/` not created |

## What failed
Nothing failed. Not yet verified: a real start/stop cycle, the wait timeouts (120 s Postgres,
240 s model, 60 s API and UI), and whether `taskkill` reaches the Streamlit child under Git Bash.
Note: `dev_down.sh` runs `docker compose down` even when dev_up did not start Postgres, as specified.

## Learned / next
Git Bash `$!` is the MSYS PID; `/proc/<pid>/winpid` gives the Windows PID that `taskkill` needs.
The venv's `python.exe` can spawn a child interpreter, so the stop path kills the whole tree.
First real run must happen when the GPU and database are free: `bash scripts/dev_up.sh`, check
the three URLs, then `bash scripts/dev_down.sh`.

## Docs to add to docs/setup.md (not edited here)
- Section "Run everything": `bash scripts/dev_up.sh` (flags `--no-ui`, `--dry-run`, `MODEL=...`) and
  `bash scripts/dev_down.sh`; what each step waits for; logs and PIDs in `.run/`.
- Status table: a row for the dev launcher, status "Written, dry-run tested; real run pending".
- Commands list: add both scripts; note `.run/` in the gitignored list.
- "Last updated" date in setup.md.
- Study guide (separate step): one concept card on health waits and PID trees.
