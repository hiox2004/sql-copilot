# W7: literal escape sequences in the model's sql string

Date: 2026-11-24. Scope: one parser fix and its tests. No model server, no GPU, no database writes,
no commit.

## Failure

Some replies put SQL line breaks in the JSON `sql` string as two literal characters (backslash then
n) instead of a real newline. sqlglot then fails with "cannot parse the SQL: Invalid expression /
Unexpected token. Line 1, Col: 8", and the user gets no answer (probe C2 failed the same way twice).

## Fix

- `src/t2sql/generation/client.py`: new pure function `normalise_sql_escapes(sql)`. A backslash
  followed by n, r or t, outside single or double quotes, becomes one space. Quoted text is never
  touched (a doubled quote keeps the quote state right). SQL with no backslash is returned as the
  same object, so clean SQL stays byte-identical.
- Applied inside `parse_model_json`, the one extraction point that production
  (`graph/pipeline.py`), repair (`graph/repair.py: generate_with_repair`, used by
  `scripts/run_baseline.py` and `scripts/run_rag_eval.py`) and the consistency script all call. So
  eval and production behave the same. Guard and verify then see the fixed SQL.
- Not touched: the frozen files (`generation/prompt.py`, `retrieval/context.py`, `retrieve.py`,
  `bm25.py`, `core/result_compare.py`, `validation/splits.py`, `scripts/run_baseline.py`).
  `client.py` is not in the freeze's code hash list.

## Why it is safe

- Outside quotes, a backslash in SQL is never valid syntax in PostgreSQL, so replacing
  backslash-n, -r or -t with a space cannot change the meaning of a query that already parsed.
- Inside quotes (string literals and double-quoted identifiers) nothing changes, so data values
  such as a literal backslash-n in a string are preserved.
- A reply with no backslash is returned unchanged.

## Effect on eval numbers

The change alters behaviour only for replies whose SQL contained a backslash outside quotes. Those
replies previously failed to parse. Earlier eval numbers stay comparable, except that a few items
that were scored invalid before may now execute and be scored on their rows. Such items are expected
to be rare; a count was not measured here.

## Tests

`tests/unit/test_sql_escapes.py` (13 tests): escapes outside quotes become spaces; the exact failing
shape passes the real Guard (`guard_sql` with the saas dictionary and the postgres dialect), also
through `parse_model_json`; escapes inside single or double quotes are untouched; clean SQL, real
newlines and tabs are unchanged byte for byte; other backslash sequences are left alone. Inputs are
built with chr(92), so the file has no backslash-b pair.
