# 014: Constrained JSON output (design, not yet measured)

Status: code and mock-server tests done (2026-11-07). No model run yet, so no accuracy or latency numbers.

## Problem
13 of 35 dev failures were JSON-stage (no parseable answer with a string `sql`). Research item 2
(docs/research/002-iteration2.md, Q3) proposes server-side schema constraints.

## What was built
- `src/t2sql/generation/output_schema.py`: the answer schema. It reuses `OUTPUT_SCHEMA` from
  `prompt.py` (`sql`, `assumptions`) and adds an optional `tables_used` array. Prompt v2 dropped
  `tables_used`, so it is not required.
- `client.chat(..., constrained=True)`: sends `response_format={"type":"json_schema",
  "json_schema":{"name":"answer","schema":...,"strict":true}}`.
  - HTTP 400/422: one plain retry, and the Completion records `constrained=False`.
  - `finish_reason == "length"` in constrained mode raises `ModelTruncatedError`
    (a `ModelServerError` subclass, so existing handlers still catch it).
  - Default is OFF. The legacy `json_schema` argument (json_object + schema) is unchanged.
- `scripts/run_baseline.py --constrained-json`: writes `constrained_json` and
  `constrained_applied` in the summary, and `constrained` per item.

## Measuring the latency cost
Use the same server, model file, prompt version, split and flags. Only the flag differs.

1. Start the server once: `bash scripts/start_llama.sh`.
2. Run dev twice at temperature 0 (already the default):
   `python scripts/run_baseline.py --split dev --label c14_off`
   `python scripts/run_baseline.py --split dev --constrained-json --label c14_on`
3. Compare `latency_s.p50`, `latency_s.p95` and `avg_prompt_tokens` in the two summaries.
   Compare `json_valid_pct` and the count of items with `stage == "json"`.
   Also check `constrained_applied`: if it is 0 in the `_on` run, the server rejected or ignored
   the schema and the timing comparison means nothing.
4. Repeat the off run once more to estimate server noise. Only call a latency difference real if
   it is larger than the off-vs-off spread. Use `scripts/compare_runs.py` if it exists by then.

Expected cost (not measured): grammar sampling adds CPU work per token, so decode time may rise.
Prompt tokens should not change.

## GBNF identifier-level constraints (idea only, no evidence found)
- The JSON schema only fixes the shape. A grammar could also restrict `tables_used` to an enum
  of the tables retrieved for this question, so a made-up table name cannot be emitted.
- It could go further and constrain the `sql` string to identifiers in the retrieved schema.
  That needs a per-request grammar generated from the schema, and a full SQL grammar in GBNF
  is large and likely slow on a 4 GB GPU. PICARD-style checks (incremental parsing) help in
  published work, but that work used a SQLite parser, not our Postgres dialect.
- Suggested order if JSON-stage failures stay high after this: (a) enum for `tables_used`,
  (b) identifier allow-list only for the column names, (c) full SQL grammar last, if ever.
  Each step needs its own run in the results log.

## Caveats
- A grammar cannot make a truncated answer correct. Truncation raises instead of being retried
  as a parse failure.
- llama.cpp ignores or partly supports some schema keywords (`maxLength`, `maxItems`) depending
  on the build. The Completion's `constrained` flag only says the server accepted the request,
  not that every keyword was enforced. Check the pinned build's behavior before trusting it.
- Pydantic-style validation after parsing is still the real check (`parse_model_json`).
- The API maps `ModelServerError` to HTTP 503 "no model". A truncation therefore shows up as
  "model unavailable" in the API. This is a known wart; a separate error type would need a
  change in `api/main.py`, which is not part of this task.
