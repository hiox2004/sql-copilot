# 012: Wiring status of examples (006), prerepair (008) and value hints (009)

Date 2026-11-07. Status: all three are wired behind flags or defaults that keep the old output. None of
them has a measured score yet. This entry replaces the "Wiring status" sections that were appended to
entry 006 (removed from that file, which is restored to its original text). Entries 008 and 009 are
same-day design entries and keep their own wiring sections.

## Summary
| Piece | Entry | Switch | Default | Measured |
|---|---|---|---|---|
| Retrieved few-shot examples | 006 | `run_baseline.py --examples K` (0-3) | off | no |
| Deterministic column pre-repair | 008 | `run_baseline.py --repair` (hook passed with repair) | repair off | no |
| Value hints in context | 009 | `run_baseline.py --value-hints` | off | no |

## Examples (006): wiring status (2026-11-07, implemented, NOT measured)
- `prompt.build_messages(..., examples=None)`: with no examples the text is byte-identical to v2
  (regression test in `tests/unit/test_prompt_examples.py` holds the stored v2 strings).
- With examples: section `## Similar solved questions` (`Q:` / `SQL:` on one line) placed before
  `## Question`; at most 3 examples, estimated budget 400 tokens (chars/3), lowest-ranked dropped first.
  `prompt_version(examples)` returns v3 only when something was rendered, else v2.
- `run_baseline.py --examples K` (default 0, max 3): store from `data/training/train.jsonl`, passed
  through `examples_for_eval("dev", ...)` against all golden items (both splits). Results JSON records
  `prompt_version` (v3 when K>0), `examples_k`, `items_with_examples` and per-item `examples_used`.
- Not done: training rows are not rebuilt with this builder yet (step 4 above); no baseline run.

## Prerepair (008) wiring, in brief
- `graph/repair.py: generate_with_repair(prerepair=...)`: rewrite first (no model call), verified by
  Guard then EXPLAIN; on success `prerepaired=True`, no model retry.
- `graph/pipeline.py: prerepair_rewriter(...)` and `Answer.prerepaired`.
- Details and tests: entry 008, "Wiring status".

## Value hints (009) wiring, in brief
- `render_context(..., value_hints=False)`; `run_baseline.py --value-hints` and
  `answer_question(..., value_hints=False)` pass the switch. `prompt.py` is unchanged.
- Details and tests: entry 009, "Wiring status".

## Next step
Run the dev A/B (examples 0 vs 3, value hints off vs on, prerepair with and without `--repair`) on the
174-item set, report the old-96 dev subset and the full dev split, then spend test once.

## Review fixes (2026-11-07)
- Pre-repair unit-token rule: renames that change a unit token (cents, amount, total, usd, pct, count, days, hours, seconds, ms) are refused. A reviewer found `SUM(total_amount)` rewritten to `SUM(total_cents)`: it verified and returned 100x too big.
- API: readiness, startup and shutdown use the same 5 s lock timeout as /ask (a health check no longer waits behind a long model call).
- `answer_question(prerepair=True)` by default; the baseline runs it only with `--repair` unless `--prerepair` is given, and records the setting.
