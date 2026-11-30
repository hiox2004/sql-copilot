# 11 - Example store for B1 (task R1), 2026-11-22

Labels: MEASURED = counted by a script on the files named. COMPUTED = arithmetic on those counts.
NOT VERIFIED = not checked. No model server, no GPU, no database (guard, PII list, golden set and
dictionary all come from repo files).

## What was built
- `training/data_gen/build_example_store.py`: writes `data/training/examples_b1.jsonl` (train.jsonl row
  format, `messages` + `meta`). `python -m training.data_gen.build_example_store`. Deterministic: two
  full runs gave the same SHA-256 (MEASURED).
- Sources: `data/training/pool_b1.jsonl` (2108 verified SQL, generator template questions) and the
  paraphrases in `data/training/verbalized_kept.jsonl` that pass every gate in `training/data_gen/gates.py`
  (`gate_reject`, reused, not copied).
- `tests/unit/test_example_store_b1.py`: 13 tests with `test_no_control_chars.py` (all pass; MEASURED).

## Rules applied, in order
1. Paraphrase gates: a candidate whose gate fires is dropped (counts below).
2. Exact duplicates (normalised question + SQL) dropped.
3. Golden twins: difflib > 0.9 on normalised SQL against all 214 golden items (dev and test).
4. Definition conflicts: `definition_conflicts.jsonl` matches by normalised SQL, not by question. Only
   4 of its questions still exist as candidates, but 28 of its SQL do, and the SQL is what breaks a
   definition. Every row with a listed SQL is dropped.
5. PII: a column named in the SQL that is `pii: true` on one of the row's own tables.
6. `guard_sql` (dialect, dictionary tables, blocked PII columns). Refusals counted by rule.
7. Balance: at most 2 rows per normalised SQL (one template row first, then paraphrases); at most 12
   single-table rows per skeleton (`b1_skeleton`); single-table rows at most 40% of the store.

## Numbers (MEASURED unless marked)
| Item | Value |
|---|---|
| Candidates: template / paraphrase / paraphrases passing gates | 2108 / 1727 / 1547 |
| Paraphrase gate drops | definition:added_metric_term 100, value 43, window 21, aggregate 7, definition:open_tickets_status 9 |
| Golden twins removed | template 7, paraphrase 16 |
| Definition conflicts removed | template 11, paraphrase 4 (28 conflict SQL in total) |
| PII or guard refusals | 0 (the pool was already clean; the guard was not the binding filter) |
| Per-SQL cap drops | 170 |
| Skeleton cap drops (single-table only) | 988 |
| Single-table share cut | 1049 |
| **Store size** | **2398** (template 1633, paraphrase 765) |
| Buckets: join1 / join2 / multi-table no join / single | 773 / 449 / 217 / 959 |
| Join share (1+ join) | 51.0% |
| 2+ join share | 18.7% |
| Single-table share | 40.0% (cap) |
| Tables covered | 36 of 36 |

Compared with the old `train.jsonl` (12% joins, about 21% noisy paraphrases): joins are about 4x more
common, and every paraphrase is gate-passed. Join share is above the 33-37% of plan 08 section 2; R1 asked
for a join-rich store, so this is a deliberate deviation (COMPUTED from the counts above).

## Decisions taken (not in the brief)
- The skeleton cap (12 per skeleton) applies to single-table rows only. Applied to joins and multi-table
  rows it would remove about 105 of them (join1 87, join2 18, multi 29 cut in a diagnostic run), against the
  brief's "keep ALL join and multi-table rows". The per-SQL cap of 2 still applies to every row.
- The user message has an empty context block (`""` before `## Question`). Rendering the schema context
  needs a database introspection, which this task avoids. `load_training_jsonl` and `ExampleStore` read only
  the question and the SQL, so the few-shot path is unaffected. Anything that trains on these rows would
  need the context rendered (NOT VERIFIED that nothing does).
- Six verbalized rows have no `template` key; they use `template_key`'s fallback (`pattern|first table`).

## Checks
- Drop-in: `load_training_jsonl(examples_b1.jsonl)` gives 2398 examples; `ExampleStore` accepts them (MEASURED).
- Tests check: no golden twin, no PII column, guard passes on every row, meta keys present, determinism on
  fixtures, drop-in loading (MEASURED, 13 passed).
- Output SHA-256: `53fa5a7db16beddab7482d73788124ae999d9412aca1fac252249490b5698af7`.

## Not verified / not done
- No run of the store through `scripts/run_baseline.py --examples` (needs the model server). The effect on
  dev accuracy is unknown. Compare against the 76.5% of base + 3 examples on `train.jsonl` before adopting.
- Execution of each store SQL was not re-run here; the pool rows were verified in the earlier build.
- `docs/setup.md` and `docs/study-guide.html` not updated (outside this task's file list).
- Paraphrase re-audit (two readers, at least 95% ok, plan 08 item 4) not done.
