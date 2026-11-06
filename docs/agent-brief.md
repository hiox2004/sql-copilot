# Shared brief for worker agents (read first, keep it in mind)

Repo: C:\Users\hiox2\Desktop\PROJECTS\SQL_generator. Shell: Git Bash: `cd /c/Users/hiox2/Desktop/PROJECTS/SQL_generator && source .venv/Scripts/activate`.
Postgres DB is running (if not: `docker compose -f infra/docker-compose.yml --env-file .env up -d --wait`).

Rules
- Edit ONLY the files your task lists as yours. Read anything. Never run `ruff format` on files you do not own. No git commit/push.
- No model server unless your task says so (only one server at a time on port 8080; stop it with `taskkill //IM llama-server.exe //F`; `pkill` does not exist).
- No dialect names (e.g. "postgres") outside src/t2sql/dialects/ and data/ (training/ may use SQL functions). Never select PII columns (`pii: true` in data/dictionaries/saas.yaml). Never use NOW(); pinned today = `TIMESTAMPTZ '2026-11-05 12:00:00+00'`. Use 127.0.0.1, never localhost.
- Model SQL always goes through `guard_sql` then `run_guarded`. One shared prompt builder: `t2sql.generation.prompt.build_messages`.
- Golden dev/test items must never reach training data or few-shot examples (`t2sql.validation.splits.split_of`, near-duplicate check difflib > 0.9).
- ruff line length 100. `ruff check .` and `python -m pytest -q <your tests>` must pass before you report. Use `python -m pytest`, not bare `pytest`.
- Tests: add focused unit tests with fakes. Do not duplicate existing helpers: grep first.
- REGEX TRAP: a backslash followed by the letter b (regex word boundary) can reach a file as a literal backspace byte (0x08) and silently break the regex. After writing any file containing regexes, run `python -m pytest -q tests/unit/test_no_control_chars.py`; if it fails, fix the bytes with Python using chr(92) + "b" rather than typing the two characters, and re-check.
- Be honest: separate MEASURED / COMPUTED / NOT VERIFIED. If it cannot work, stop and say so.
- Budget: finish in the stated minutes. Final report: at most 6 lines (done / files / test counts / unverified).

Useful facts: golden set = data/eval/golden/*.yaml (format in t2sql.validation.golden; check with `python scripts/check_golden.py <file>`). Training rows: data/training/train.jsonl, built by `python -m training.data_gen.build_dataset` (takes ~2-4 min; avoid running it unless your task says so). Results log: docs/results/ (never edit old entries; add a new numbered one and a README row). Business definitions are in CLAUDE.md.
