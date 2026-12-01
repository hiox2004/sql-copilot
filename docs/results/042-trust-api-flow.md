# 042 - Trust as a second API step (checking, then /trust)

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model run; fake model tests only)

## Hypothesis
Roadmap step 11: the agreement check (3 extra samples, about 12.75 s on the laptop, entry 039) should not
delay the greedy answer. If `/ask` returns the answer at once with state `checking`, and the UI asks
`POST /trust/{answer_id}` for the agreement after the answer is on screen, the user sees the answer at
greedy latency and the badge upgrades when the samples finish.

## Change
- `/ask` runs the greedy answer only (`trust_samples=0` in the pipeline). With `TRUST_SAMPLES>0` and a
  successful answer it returns state `checking` and an `answer_id`. Refusals, clarifications, unanswered
  and PII-withheld answers get `answer_id` null and never get a trust run.
- `POST /trust/{answer_id}` runs the samples with the same first prompt the greedy answer used
  (`src/t2sql/graph/trust_step.py`), guards and runs each sample, compares rows, and applies
  `decide_state`. Response: `answer_id`, `ok`, `error`, `sample_seconds`, `trust` (state, reasons,
  agreement). The SQL is never read from the request body.
- The answers wait in a server-side LRU (`api/pending.py`): 256 entries, 30 minutes without use, then
  404 "no longer available" for both eviction and expiry. A finished run is kept, so a second POST returns
  the same result without sampling again.
- PII: the `/trust` payload goes through `_withhold_pii` exactly as `/ask` does, so a withheld answer
  comes back with `ok` false, no trust state and the PII message.
- Locks: `/ask` holds the Copilot lock for the greedy model call, its SQL run and the flags; `/trust`
  holds it only for the sample calls and their SQL runs. Store operations use their own short lock.
- Streamlit (`app/`): shows the answer with a blue "Checking..." badge, then calls `/trust` and redraws.
  If the call fails, the badge becomes "Check this" with "could not be run", never "Confident".
- `TRUST_SAMPLES` default stays 0. With 0 the behaviour is the old one (state `check`, no `answer_id`).

## Setup
Fakes only: fake greedy model and fake sampler (`tests/api/test_trust_flow.py`), a fake connection and a
run that answers by SQL text. No model server, no database. The answer store is injected so tests can
check eviction, expiry and PII on the stored answer.

## Results
Tests (all fake, no model or database):
- `tests/api/test_trust_flow.py`: checking -> confident, samples get the greedy prompt and the trust
  temperature, checking -> check (2 of 3 agree gives 0.667), a failed sample counts as a disagreement,
  repeat POST returns the stored result, unknown id 404, client SQL ignored, LRU eviction at 2 entries,
  256-entry bound, TTL expiry with a fake clock, PII withheld on `/ask` (no id) and on `/trust` (trust
  reply carries no rows or SQL), refusals get no trust run, `TRUST_SAMPLES=0` unchanged.
- `tests/app/test_trust_flow_page.py`: the badge upgrade on the page, failure and connection error give
  "Check this", a withheld reply hides SQL and rows, and the view helpers.
- `tests/api/test_feedback_and_trust.py`: the one-step agreement test was rewritten for the two steps.

Suite: `pytest tests/unit tests/api` collects 1534 tests; the new API and app trust tests (59) pass.
One full run had 2 failures in `tests/unit/test_gates.py` (TypeError: missing `ref_now` in training
code, which this change does not touch). They pass when rerun alone; `training/` was being edited in
parallel. `ruff check` is clean for every file this change touches; 25 findings remain in
`scripts/bench_serving.py` and `tests/unit/test_bench_serving.py`, which were not touched here.

Latency: not measured here. The `/ask` path now skips the three samples; the `/trust` path costs what
entry 039 measured (about 12.75 s for 3 sequential samples, to be measured again on serving).

## What failed
- A `PendingStore` defines `__len__`, so an empty injected store is falsy and `pending or PendingStore()`
  silently replaced it. Found by the LRU test; fixed with an explicit `is not None`.
- Two fakes raced: samples run in threads, so an index taken from `len()` after append can repeat. The
  fake now hands out each SQL under a lock.
- The guard re-renders SQL (`1=0` becomes `1 = 0`), so a fake that matched on the text found nothing.

## Learned / next
- Two steps are cheap to build because the prompt and the rows are already in the pipeline's answer; the
  one thing the pipeline does not return is the first prompt, so the API records it through the `ask`
  wrapper instead of changing the pipeline.
- The answer keeps at most 200 rows, so for a cut answer `/trust` runs the greedy SQL again to compare
  full rows. Flags are recomputed on those full rows, so the reasons can change on upgrade in that case.
- Limits to know: the store lives in one process (run uvicorn with one worker; a second worker cannot see
  the id); a restart loses pending answers (the client gets 404 and asks again); the
  sample helpers `_draw_samples` and `_run_sample` are imported from `graph/pipeline.py`, which a later
  step should make public.
- Next: measure serving latency of `/trust` (roadmap step 10 measurement), then decide whether
  `TRUST_SAMPLES` defaults to 3 (not changed here).

## Docs to add (for the consolidating agent)
- `docs/setup.md`: `/trust/{answer_id}` endpoint; TRUST_SAMPLES now means a second step; store limits
  (256 entries, 30 min, one worker).
- `docs/results/README.md`: scoreboard line for entry 042 (no accuracy change; API flow only).
- `docs/study-guide.html`: "two-step trust" (answer first, check second), LRU with TTL, why the first
  prompt is recorded through a wrapper.
- `CLAUDE.md` state section: `/trust/{answer_id}` exists; Streamlit upgrades the badge after the answer.
