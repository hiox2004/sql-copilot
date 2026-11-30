# W6: wiring the trust, clarification and feedback modules into the product

Date: 2026-11-23. Scope: pipeline, API, UI, settings, tests and docs. No model server, no GPU, no
database writes, no commit. The agreement path was never run against the real model server.

## What changed

| File | Change |
|---|---|
| `src/t2sql/core/config.py` | `TRUST_SAMPLES` (0 to 4, default 0), `TRUST_TEMPERATURE` (0 to 2, default 0.7), `FEEDBACK_PATH` (default `data/feedback/feedback.jsonl`), `EXAMPLES_STORE` is now a comma-separated list (`Settings.examples_stores`, a tuple). Still the only place env is read |
| `src/t2sql/retrieval/example_service.py` | `load_example_service(paths=...)` loads every store in order and concatenates; a missing or corrupt store is skipped with a warning |
| `src/t2sql/graph/pipeline.py` | New keyword parameters, all defaulted so the old call is unchanged: `trust_samples=0`, `trust_temperature=0.7`, `sample=None`, `check_ambiguity=False`. `Answer` gained `examples_used`, `sample_seconds`, `trust_state`, `trust_reasons`, `agreement`, `clarification` |
| `api/main.py` | `Copilot` passes the trust settings and a sampler (the real `chat` at the trust temperature unless a test injects one) and `check_ambiguity=True`. New `POST /feedback`. A withheld (PII) answer gets trust `none` |
| `api/serialize.py` | `answer_to_json` groups `trust_state`, `trust_reasons`, `agreement` as `trust: {state, reasons, agreement}`; `clarification`, `examples_used`, `sample_seconds` stay top level |
| `app/view.py` | Pure helpers: `trust_view` (label, colour, sentence, reasons), `trust_sentence`, `clarification_text`; Details gained "Examples used" and the extra-checks time |
| `app/streamlit_app.py` | Badge, clarification box with the re-ask button, thumbs up/down, optional corrected SQL and comment for down votes, Details "Trust checks" list |
| `.env.example`, `docs/setup.md` | New variables, endpoint, UI elements; new section "Trust, feedback and clarification"; Last updated 2026-11-23 |

### Pipeline logic (order of work)

1. Argument checks: `trust_samples` must be an int in [0, 4], and needs a `sample` when above 0.
2. If `check_ambiguity`, `detect_ambiguity(question, dictionary)` runs before any model call. A hit returns `clarification`, no SQL, trust `none`.
3. Unchanged: retrieval, prompt, repair loop, verify, guarded run.
4. If the greedy answer did not execute, trust is `none` (`decide_state(None, [], answered=False)`).
5. If it executed: when `trust_samples > 0`, `n` extra completions run in a thread pool (at most 4 workers). Only the model calls run in threads. Each sample is parsed, guarded and run on the caller's thread, because a psycopg connection must not be shared. Any failure gives rows `None`, which never matches. Agreement is `core.consistency.agreement` (greedy included). `sample_seconds` times this step alone.
6. Flags are always computed on the greedy answer: `check_units`, `check_definitions`, `check_result`. `decide_state(agreement, flags, answered=True)`. The agreement is passed unchanged, so `0.0` is not treated as "not measured".

### Decisions the reviewer should check

- **Default state is "Check this" for every answer.** With `TRUST_SAMPLES=0`, agreement is not measured, and the agreed rule makes that `check`. This is intended, but the UI will look amber everywhere until sampling is switched on.
- **Ambiguity is on in the API, off in the pipeline default.** `check_ambiguity` is `False` by default so the library call is unchanged; the API passes `True`. The rule was never measured on real wording (see the C1 note: it fired on 0 of 136 dev and 0 of 214 golden questions). A bare "top" with no measure (for example "top customers") now asks a question. Turn it off by changing one argument in `Copilot.answer` if it annoys users.
- **Samples use the original prompt.** The trust samples reuse the first prompt, not the repaired one.
- **The API holds its lock while sampling.** With `TRUST_SAMPLES=n`, one question makes `n` more model calls while the lock is held, so the latency budget grows. Not measured against the p95 target of 10 s.
- **`.gitignore` lacks `data/feedback/`.** It is outside this task's file list, so it was not changed. Add it before real use; the feedback log holds user text.
- **Feedback is stored only.** Nothing reads the log into prompts or examples. `EXAMPLES_STORE` can list a promoted file, but that needs an evaluation first (per the F1 note).

## How verified

- `ruff check .`: all checks pass.
- `pytest tests/unit tests/api tests/app -q`: **1250 passed, 0 failed** (1186 before this task, plus 64 new). Integration tests are not in this run; they need the database.
- New tests (all with fakes, no model, no DB):
  - `tests/unit/test_pipeline_trust.py`: default call makes one model call and is never confident; explicit 0 equals default; disagreeing samples give the exact agreement share and `check`; unanimous with no flags is `confident`; failed samples and unsafe sample SQL count as disagreements; a flagged greedy answer stays `check` even when unanimous; ambiguity returns a clarification with zero model calls (and only when the check is on); unparseable reply is `none`; bad parameters refused.
  - `tests/unit/test_trust_settings.py`: defaults, ranges, temperature, feedback path, comma-separated stores, multi-store loader (concatenation, missing and corrupt files skipped, all missing gives no examples).
  - `tests/api/test_feedback_and_trust.py`: a thumbs up and a thumbs down are stored; the response holds only `ok` and `id` and never echoes the comment; `/feedback` never calls the model; over-long fields, blank question, bad or missing verdict give 422 and write nothing; control characters are removed; a busy lock gives 503 with `Retry-After`; `/ask` returns the `trust` block, `examples_used`, and the clarification with no model call.
  - `tests/api/test_serialize.py`: updated for the grouped trust block.
  - `tests/app/test_trust_view.py` and `tests/app/test_trust_page.py`: badge labels and colours, the two sentences, results without a trust block, clarification re-ask with the typed answer, empty answer warning, vote posts, the down-vote box, failed vote warning, no vote buttons without SQL.
- Existing tests touched only for renames: `tests/unit/test_example_service.py` (`paths=`), `tests/unit/test_api_hardening.py` (fake settings field `examples_stores`).

## Not verified

- The agreement path against a real llama-server with 4 slots: never run. The concurrency, the thread pool and the real `chat` call with `temperature=0.7` are covered only by fakes.
- Whether agreement or the flags separate right from wrong answers in the live product. The offline numbers in C1 and W5 are from saved results, not from this code path.
- The UI in a real browser. Only the Streamlit headless harness (`AppTest`) was used, as for earlier UI work. The colour directives are Streamlit's own; the light and dark rendering was not looked at.
- The feedback endpoint under real concurrency. The lock is tested by simulating a busy log only.
- Latency with sampling on (see the decision above).
