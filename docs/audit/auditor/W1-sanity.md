# W1: result-sanity checks (findings)

## What was built
- `src/t2sql/validation/sanity.py`: `check_result(question, columns, rows) -> list[Flag]`, `Flag` is a frozen dataclass (`code`, `message`). Seven pure-Python flags, thresholds as module constants:
  - `empty_result` (0 rows)
  - `all_null` (every cell None)
  - `hit_row_cap` (>= 1000 rows, same value as `DEFAULT_MAX_ROWS` in the guard)
  - `single_cell_zero` (1x1 numeric 0)
  - `negative_amount` (negative number in a column named revenue/amount/mrr/total/price/cents)
  - `huge_scale` (1x1 number > 1e9; or a `*_cents`/amount column peaking above 1e8 when the question says dollars, labelled "possible cents vs dollars")
  - `duplicate_rows` (>= 5 surplus exact copies and >= 20% of rows, unless the question says each/every)
- `tests/unit/test_sanity.py`: 23 tests, positive and negative case per flag. All pass; ruff clean.
- `scripts/audit/eval_signal_sanity.py`: offline 2x2 evaluation on the dev split.

## Data limit found
`eval/results/rag_b1_hybrid_ex3.json` does not store result rows (per item: `sql`, `stage`, `match`, `exec_ok`, `first_error`, `template`, `id`). The script therefore re-runs each item's model SQL read-only (guard_sql, then run_guarded, the same path as `scripts/run_sql.py`) against the running database, and takes the question from the golden file by id. Items that never executed (5 wrong: 4 verify, 1 guard) cannot be flagged and count as "not flagged". `--no-db` prints run-side counts only.

## Measured result (rag_b1_hybrid_ex3, dev, n=136, Qwen3-4B, retrieval k=3)

| | correct (108) | wrong (28) |
|---|---|---|
| flagged (4) | 2 | 2 |
| not flagged (132) | 106 | 26 |

- Precision of "flag => wrong": 2/4 = 50.0%. Recall of wrong answers: 2/28 = 7.1%.
- Per flag: `hit_row_cap` fired 1 (wrong), `single_cell_zero` fired 1 (wrong), `negative_amount` fired 2 (both correct), `empty_result`, `all_null`, `huge_scale`, `duplicate_rows` fired 0.

## Caveats
- Dev only, n=136, 28 wrong. Four flagged items is far too few to estimate anything; the 95% interval on precision spans roughly 15% to 85%.
- Thresholds were set by hand, not tuned on dev. The dev run was only read at the level of the stage counts and the flagged items, so this is still a dev measurement, not a held-out one. Test split not touched.
- `negative_amount` is a false positive by design for legitimate negatives (net MRR change from downgrades was correct in both cases). It needs the question to say "change" or "net" as an exemption, or should be dropped.
- Recall is low: most wrong answers return plausible non-empty rows with no visible symptom. These checks are a cheap guard against obvious failures, not a substitute for the verifier or the golden set.
- Row-based flags depend on the database still matching the run; the pinned seed makes that expected, but the script does not compare results with the run.
