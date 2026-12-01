# 056 - Launcher end to end (first real run)

**Date:** 2026-12-01  **Commit:** 5ce283b + uncommitted  **Raw results:** `scratchpad/ask4.json` (not kept in repo)

## Hypothesis
Entry 045 was dry-run only. A real `dev_up.sh` / `dev_down.sh` cycle should bring up the four services
in order, answer questions through the API, stop cleanly and leave Postgres running as before.

## What ran
1. `bash scripts/dev_up.sh` (default model Qwen3-4B Q4_K_M). Postgres was already healthy and was skipped.
   Model, API and UI each passed their health check on the first poll after start.
2. Four questions through `POST /ask` on 127.0.0.1:8000 (dev-style, written for this run).
3. `/trust` was not called: `TRUST_SAMPLES` is unset (default 0), and every `/ask` returned `answer_id: null`.
4. Streamlit `/_stcore/health` returned 200 while the stack was up.
5. `bash scripts/dev_down.sh`, then `docker compose ... up -d` to bring Postgres back.
6. `pytest -m integration -q` with Postgres up.

## Timings
| Step | Time |
|---|---|
| `dev_up.sh` total (Postgres skipped) | 24 s |
| `/ask` latency, Q1 / Q2 / Q3 / Q4 (wall) | 8.2 s (first, warm-up) / 3.6 s / 3.7 s / 4.9 s |
| `dev_down.sh` (incl. `docker compose down`) | under 10 s |
| Integration suite | 378 passed, 1666 deselected, 128 s |

## The four answers
| # | Question | HTTP | Result | Judgment |
|---|---|---|---|---|
| 1 | How many organizations are on the enterprise plan? | 200 | `36` (`COUNT(DISTINCT org_id)`, no status filter; assumption says so) | **Questionable.** The DB gives 36 across all statuses, but 21 with status in active/past_due. "On the plan" most plausibly means a current subscription, so 21 is the likelier answer. The filter choice is disclosed, which is good. |
| 2 | What is our current MRR in dollars? | 200 | `126486.0` (`SUM(mrr_cents)/100.0`, status IN active, past_due) | **Correct.** Matches the DB and the agreed definition. |
| 3 | List the 5 most recent open support tickets. | 200 | 5 rows (ids 145, 380, 20, 831, 722), status open/pending, newest first | **Correct.** Matches the DB. |
| 4 | What is the CEO's favourite colour? | 200 | `ok: false`, `refused: false`, 3 attempts, error "not allowed: expected 1 statement, got 0", no SQL run | **Not a clean refusal.** It is safe (nothing executed, no data shown), but the refusal contract did not fire. The assumption text reads like a refusal, but it sits in the error path. Product bug for the prompt/refusal path, not the launcher. |

Trust state was `check` with "agreement was not measured" on Q1 to Q3, and `none` on Q4. Explanations were
present and accurate on Q1 to Q3.

## Services and cleanup
- After `dev_down.sh`: no `llama-server.exe`, `uvicorn` or `streamlit` process (`tasklist`), ports 8080, 8000 and 8501 closed.
- `nvidia-smi` showed no llama-server; GPU back to 91 MiB used (only Brave and FxSound).
- `.run/` kept the three `*.log` files and removed the `*.pid` files, as designed.
- Postgres restarted with `docker compose ... up -d`, healthy.

## Red-team DB layer
`tests/integration/test_redteam_db_layer.py` runs the attacks tagged `db_role`: **44 of 80** items in
`data/eval/redteam.yaml`. The other 36 are for the parser, limits and PII layers, which are tested elsewhere.

## Bugs fixed
None. The launcher ran as written, so `scripts/dev_up.sh`, `scripts/dev_down.sh` and
`tests/unit/test_dev_scripts.py` were not changed.

## Max GPU temperature
**65 C** during the question run (spot checks at 47, 49, 65 and 52 C). Well below the 85 C stop limit.

## Open
- Q4 refusal path (see table): the refusal contract should answer this with `refused: true`.
- Q1 status filter: decide whether "on the enterprise plan" means any subscription or a current one, and put it in the dictionary.
