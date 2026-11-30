# 12 - Few-shot example selectors (task R2), 2026-11-22

OFFLINE proxy only. These numbers do NOT measure model accuracy. No model server was run.

## What was built (MEASURED: files exist, tests pass)
- `src/t2sql/retrieval/examples_v2.py`: `select_examples(name, store, question, tables, k)` with
  selectors `lexical` (same BM25 ranking as `ExampleStore.top_examples`), `tables`, `mmr`, `shape`, `hybrid`.
  Stdlib plus sqlglot, deterministic. `load_store` reads flat rows and training chat rows.
- `scripts/eval_example_selectors.py`: runs every selector on the golden DEV items (136 of 214).
- `tests/unit/test_examples_v2.py`: 15 tests (lexical equals the baseline store on a fixture).
- `src/t2sql/retrieval/examples.py`, `prompt.py`, `run_baseline.py` and the other hashed files were not touched.

## Table (COMPUTED by scripts/eval_example_selectors.py, 136 dev items)
cover = some example's tables contain all gold tables; joins = some example has the gold join count;
skel = some example has the same SQL skeleton (literals replaced); distinct = mean distinct patterns among the K picked.

| selector | store | K | cover % | joins % | skel % | distinct |
|---|---|---|---|---|---|---|
| lexical | train.jsonl | 1 | 51.5 | 69.9 | 0.0 | 1.00 |
| lexical | train.jsonl | 2 | 61.8 | 71.3 | 0.0 | 1.65 |
| lexical | train.jsonl | 3 | 65.4 | 73.5 | 0.0 | 2.24 |
| lexical | pool_b1.jsonl | 1 | 59.6 | 56.6 | 0.0 | 1.00 |
| lexical | pool_b1.jsonl | 2 | 69.1 | 69.9 | 0.0 | 1.71 |
| lexical | pool_b1.jsonl | 3 | 73.5 | 78.7 | 0.0 | 2.33 |
| tables | train.jsonl | 1 | 77.2 | 18.4 | 0.0 | 1.00 |
| tables | train.jsonl | 2 | 80.1 | 20.6 | 0.0 | 1.12 |
| tables | train.jsonl | 3 | 80.9 | 21.3 | 0.0 | 1.21 |
| tables | pool_b1.jsonl | 1 | 74.3 | 8.8 | 0.0 | 1.00 |
| tables | pool_b1.jsonl | 2 | 75.7 | 9.6 | 0.0 | 1.69 |
| tables | pool_b1.jsonl | 3 | 75.7 | 11.0 | 0.0 | 2.34 |
| mmr | train.jsonl | 1 | 51.5 | 69.9 | 0.0 | 1.00 |
| mmr | train.jsonl | 2 | 59.6 | 72.8 | 0.0 | 1.96 |
| mmr | train.jsonl | 3 | 63.2 | 73.5 | 0.0 | 2.91 |
| mmr | pool_b1.jsonl | 1 | 59.6 | 56.6 | 0.0 | 1.00 |
| mmr | pool_b1.jsonl | 2 | 72.1 | 78.7 | 0.0 | 1.98 |
| mmr | pool_b1.jsonl | 3 | 78.7 | 86.0 | 0.0 | 2.89 |
| shape | train.jsonl | 1 | 58.1 | 30.1 | 0.0 | 1.00 |
| shape | train.jsonl | 2 | 64.7 | 34.6 | 0.0 | 1.30 |
| shape | train.jsonl | 3 | 72.8 | 34.6 | 0.0 | 1.43 |
| shape | pool_b1.jsonl | 1 | 46.3 | 22.1 | 0.0 | 1.00 |
| shape | pool_b1.jsonl | 2 | 53.7 | 27.2 | 0.0 | 1.43 |
| shape | pool_b1.jsonl | 3 | 61.0 | 29.4 | 0.0 | 1.77 |
| hybrid | train.jsonl | 1 | 64.7 | 69.1 | 0.0 | 1.00 |
| hybrid | train.jsonl | 2 | 77.9 | 77.9 | 0.0 | 2.00 |
| hybrid | train.jsonl | 3 | 80.9 | 79.4 | 0.0 | 3.00 |
| hybrid | pool_b1.jsonl | 1 | 73.5 | 41.9 | 0.0 | 1.00 |
| hybrid | pool_b1.jsonl | 2 | 86.8 | 70.6 | 0.0 | 2.00 |
| hybrid | pool_b1.jsonl | 3 | 88.2 | 86.0 | 0.0 | 3.00 |

## Twins and store notes (COMPUTED)
- Golden items: 214 total, 136 dev scored.
- train.jsonl: 5 of 136 dev items had a twin (difflib > 0.9 or same question); 12 rows dropped in total. Templates from golden removed: none.
- pool_b1.jsonl: 0 of 136 dev items had a twin.
- `ExampleStore` cannot load pool_b1.jsonl as is: it applies `split_of` to generator templates, and every pool_b1 row hashes to dev or test (1386 dev, 722 test), so it raises. The new selector API does not use `ExampleStore`, so it is not affected. Anyone who switches the baseline to pool_b1 must fix that check first.

## Reading the table (INTERPRETATION, not measured accuracy)
- `skel` is 0.0 everywhere: an exact skeleton match includes aliases and identifiers, so no stored example matches a gold query exactly. The metric is as specified; a looser skeleton (aliases and identifiers normalised) would be needed before it says anything.
- `tables` and `hybrid` give the highest table cover (`tables` 77% at K=1 on train; `hybrid` 81 to 88% at K=3). `tables` alone ignores question wording, so it has the lowest join match.
- `shape` is weaker than `lexical` on this proxy. Its keyword rules are a first guess and were not tuned, so no claim is made about it.
- `mmr` and `hybrid` raise pattern diversity at K=3 (about 2.9 to 3.0 distinct patterns), with no loss in cover.

## Not verified
- Model accuracy with any selector. Next step: run `run_baseline.py --examples 3` with a selector hooked in, on dev only, in a separate task.
- Whether the proxy predicts accuracy at all.
