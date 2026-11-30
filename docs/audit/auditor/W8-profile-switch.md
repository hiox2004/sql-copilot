# W8: profile switch for the API (`PROFILE_ID`)

Date: 2026-11-24. No model server, no GPU, no server started or restarted.

## What changed

| File | Change |
|---|---|
| `src/t2sql/core/config.py` | New setting `profile_id` (default `saas`) and property `profile_path`. `Settings.from_env` reads `PROFILE_ID`. A blank value means the default. The id must match `^[a-z][a-z0-9_]*$` and `data/profiles/<id>.yaml` must exist; otherwise `ValueError` names the id, the file tried and the available profiles. |
| `api/main.py` | `Copilot` loads `settings.profile_path` (was the hard-coded `saas.yaml`). The schema read now passes `include_views=self.profile.include_views`, the same call `scripts/run_rag_eval.py --profile` makes. The dictionary, dialect and example PII filter already came from `self.profile`, so they follow the profile. The golden-collision filter reads golden questions and does not depend on the profile. |
| `.env.example` | `# PROFILE_ID=saas` with a comment. |
| `docs/setup.md` | Env table row for `PROFILE_ID`; the semantic-layer status row and the "API" bullet now say the API is switchable; Last updated bumped to 2026-11-24. |
| `docs/study-guide.html` | One paragraph in the semantic-layer section on choosing the layer at start-up. |
| `tests/api/test_profile_switch.py` | New, 10 tests with a fake dialect and fake `psycopg.connect` (no DB). Covers: default is `saas` and unchanged (dictionary equal to `saas.yaml`, `include_views=False`, no views); blank id means the default; `saas_sem` selects the sem dictionary, passes `include_views=True` and includes `v_revenue` among the tables; unknown id and malformed ids fail at start-up with a clear message (including `create_app()` with no settings); the golden-collision and PII filters of the example store still apply under `saas_sem`. |
| `tests/integration/test_profile_views.py` | New, marked `integration`, skipped when the DB is down. Reads the live schema under `saas_sem` and checks the five views and `organizations` are present. It passed against the running database. |

Frozen files were not touched. `scripts/freeze_eval.py --check` still prints OK (`api/main.py` and `config.py` are not in its `CODE_FILES`).

## How to run the API on the semantic profile

The database must be up (`docker compose -f infra/docker-compose.yml --env-file .env up -d`). Then either:

```powershell
$env:PROFILE_ID = "saas_sem"
uvicorn api.main:app --port 8000
```

or add `PROFILE_ID=saas_sem` to `.env` (an existing shell variable wins over `.env`). Leave it unset, or set `saas`, for the old behaviour. The API does not report its profile in `/health` or in its log. To confirm, ask a question about revenue: under `saas_sem` the SQL can read `v_revenue`.

Note: an API process that is already running keeps the profile it started with. Restart it to switch. This change did not restart the running server.

## Behaviour and limits

- Default (`PROFILE_ID` unset): same profile, dictionary and schema read as before.
- `saas_sem`: the prompt lists 41 tables instead of 36 (see V1 risk 1). The serving context is 4096 tokens, so the prompt-shrink step in the API may drop more context than on `saas`. This was not measured.
- A bad `PROFILE_ID` stops the import of `api.main` (`app = create_app()` runs at import), so `uvicorn` exits with the message. Nothing is served.

## Not verified

- Not run against the real model server. No answer quality, latency or prompt-size measurement under `saas_sem` through the API.
- The API was not started as a live server in this session. The unit tests build `Copilot` with fakes; only the integration test touches the live database.
- No `docs/results` entry: no experiment was run.
