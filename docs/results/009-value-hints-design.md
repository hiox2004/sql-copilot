# 009 - Value hints in the context renderer (design, not yet run)

**Status:** implemented behind `render_context(..., value_hints=False)`. Default off, so the
prompt v2 output is byte-identical (regression test in `tests/unit/test_context_values.py`).
No model run yet: no model server was up when this was written.

## What it does
For each rendered, non-pii column with a small closed value set, append `in {a, b, c}` to the
column list, e.g. `status varchar in {active, past_due, trialing, canceled}`. The value set is the
CHECK-constraint values from introspection, plus any values the dictionary lists for that column.

- Pii columns never get hints (they are already removed by `blocked_columns`).
- Free-text columns have no value set, so they never get hints.
- More than 12 values: no hint (not a small closed set).
- At most 600 characters of hint text per table; later columns in that table are left unhinted.

## Cost on the real schema (36 tables, measured 2026-11-07)
- Table text without hints: 11,212 chars.
- With hints: 12,083 chars (+871 chars, about +217 tokens at chars/4). 24 enum columns in total.
- Measured with `render_tables` on the live introspected schema plus `data/dictionaries/saas.yaml`.

## Expected benefit
Targets wrong-literal errors such as `'Active'` vs `'active'` or `'cancelled'` vs `'canceled'`.
Not yet measured. Whether it helps depends on how often the baseline fails on literals; check
the failure list in `eval/results/` before claiming a gain.

## How to A/B on dev
1. Add a `--value-hints` flag to `scripts/run_baseline.py` that passes `value_hints=True` to
   `render_context`. Do not change the prompt builder: the hint text is context, not prompt code.
2. Run `--split dev` twice with the same model, same retries (0), same prompt version: once off,
   once on.
3. Compare execution accuracy and the count of literal-mismatch failures. With n=96 dev items,
   about 4 points is one question-sized step, so treat differences under about 5 points as noise.
4. Only then spend the test split, once.

## Wiring status (2026-11-07)
- `scripts/run_baseline.py --value-hints` (default off) passes `value_hints` to `render_context`
  and records `"value_hints": true|false` in the summary next to `prompt_version`.
- `t2sql.graph.pipeline.answer_question(..., value_hints=False)` passes the same switch through.
- `src/t2sql/generation/prompt.py` is unchanged: the context is rendered outside the prompt builder.
- Tests: `tests/unit/test_value_hints_flag.py` (fakes, no DB or model): off equals the default
  prompt, on adds `in {...}` hints, pii `email` never appears, pipeline passes the flag through.
- Not verified: no model run, no `--split dev` A/B yet. `--help` shows the flag.
