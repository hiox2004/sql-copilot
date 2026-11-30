# 14 - RAG eval runner (scripts/run_rag_eval.py)

Status: built and unit-tested with fakes (2026-11-22). NOT YET RUN against the model server or database.

## Why
`scripts/run_baseline.py` hard-codes `data/training/train.jsonl` and the lexical selector, so
retrieval variants (another example store, another selector) could not be measured with the same
scoring. This runner imports the same library functions (prompt builder, context, table selection,
repair loop, guard, verify, `results_match`), so prompts and scores are identical.

## What it adds
- `--store PATH`: any jsonl in train.jsonl row format. Default `data/training/train.jsonl`.
- `--selector NAME`: default `lexical` = `ExampleStore.top_examples` (same path as run_baseline).
  Other names are dispatched lazily to `t2sql.retrieval.examples_v2.select_examples(name, rows, question, tables, k)`.
  Rows passed in are dicts `{question, sql, tables, template}`; returned dicts must match a store row by (question, sql).
- Leak filter for ANY store: `examples_for_eval` (exact question/SQL equal to a golden item of either
  split) plus SQL near-duplicate (difflib ratio > 0.9 on normalised SQL, either split).
- `--split test` refused unless `--allow-test` (prints a warning: spend once). `--split all` refused with examples.
- Defaults: `--mode all --split dev --examples 3 --selector lexical`, so the defaults reproduce
  `run_baseline.py --split dev --examples 3`.
- Summary has run_baseline's keys plus `store_path`, `store_sha256_12`, `store_size`, `selector`, `git_head`.
  `scripts/compare_runs.py` reads the output unchanged.

## Tests
`tests/unit/test_run_rag_eval.py` (fakes only): leak filter on both splits, near-duplicate threshold,
lexical path equals `top_examples` on the leak-free store, prompt equals `build_messages`, custom selector
dispatch, missing examples_v2 fails clearly, test-split refusal, summary keys superset of run_baseline's.

## Open items
- Not run on a model server. A real run needs the server and DB; the shape check against
  `eval/results/*.json` from run_baseline is still to be done with `compare_runs.py`.
- `docs/setup.md` and `docs/results/README.md` are not updated (not in this task's file list).
- `src/t2sql/retrieval/examples_v2.py` does not exist yet; only the lexical selector works today.
