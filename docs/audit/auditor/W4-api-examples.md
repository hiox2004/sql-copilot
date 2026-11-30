# W4: retrieved few-shot examples in the live API

Date: 2026-11-23. Status: wired and tested with fakes. **The API path is not measured yet.**
Measured numbers still come from `scripts/run_rag_eval.py` (dev 76-79% configuration).

## What changed

- `src/t2sql/core/config.py`: `Settings.examples_k` (`EXAMPLES_K`, default 3, range 0 to 3),
  `examples_store` (`EXAMPLES_STORE`, default `data/training/examples_b1.jsonl`, relative paths
  resolve from the repo root), `examples_selector` (`EXAMPLES_SELECTOR`, default `hybrid`, must be
  one of the five selectors). Unknown selector or out-of-range K fail at start-up.
- `src/t2sql/retrieval/example_service.py` (new): `load_example_service(...)` loads the store once.
  `ExampleService.select(question, tables)` returns up to K examples through
  `examples_v2.select_examples`.
- `src/t2sql/graph/pipeline.py`: one optional parameter, `example_selector`. When given, it is
  called after table retrieval with `(question, selected tables)` and its result replaces
  `examples`. Default `None` leaves behaviour unchanged.
- `api/main.py`: `Copilot` holds the service (built at start-up unless one is passed in);
  `create_app(..., examples=...)` accepts a test service; `answer()` passes
  `example_selector=` to `answer_question`.
- `.env.example`, `docs/setup.md` (status table, env table, new "Few-shot examples in the API"
  section, "Last updated").
- Tests: `tests/unit/test_example_service.py` (18 tests), new test in `tests/api/test_api.py`.
  `tests/unit/test_api_hardening.py`: its fake settings gained the three example fields, because
  `Copilot.__init__` now reads them (the failure was caused by this change; fixed).
- Not touched by this change, already failing before it: two tests in
  `tests/unit/test_run_rag_eval.py` (`test_custom_selector_*`) expect the selector name `mysel` to
  reach `examples_v2`, which now rejects unknown names. Owned by the eval workstream.

## Production filters (not the eval's)

- Full store, no eval leak filter, no SQL near-duplicate filter.
- Dropped: any example whose question equals a golden question (both splits), and any example
  whose question or SQL contains a PII column name from the dictionary (`pii: true`, word match,
  as `context.py` does). On the real store: 2398 rows, 2255 kept.
- Fail soft: missing or empty store, corrupt file, or unreadable/empty golden directory means
  no examples plus a warning. An empty golden set counts as unreadable, because
  `load_all_golden` returns an empty list for a missing directory instead of raising.

## How verified

- `pytest tests/unit tests/api -q`: see the result line in the report.
- Unit: missing, empty and corrupt store; K=0; K limit; every selector; golden question never
  shown; PII example dropped; real store has no PII names (skips if the gitignored file is absent);
  settings defaults and validation; constants equal `prompt.MAX_EXAMPLES` and `SELECTORS`;
  pipeline gives the selector the retrieved tables and the example reaches the prompt; no selector
  leaves the old prompt text.
- API: fake connection, one-table schema, fake verify and run, fake model. The example's SQL is
  found in the prompt sent to the model. No database or model server is needed.

## Caveats

1. **Table metadata is not used, in production or in the measured eval.** `load_training_jsonl`
   ignores each row's `meta.tables`, so every example has `tables=()`. The table-overlap term of
   `tables` and `hybrid` is therefore inert, in `run_rag_eval.py` as well. Using `meta.tables`
   would be a new, unmeasured configuration. Decide after a measurement.
2. The eval's `--mode all` shows every table and passes no tables to the selector. Production
   always retrieves, so its selector sees retrieved tables. The two configurations differ.
3. The store is gitignored (`data/training/`). A fresh checkout runs with no examples until the
   file is copied in. This is intended, but worth knowing for deployment.
4. PII filter is name-based, so it can also drop examples that use a PII column name on a table
   without PII (for example `email` on a non-user table). It fails closed, which is intended.
5. Examples are chosen per request, so the same examples can be shown across retries. Not a
   leak, only a repeat.
6. Not done: a study-guide entry (`docs/study-guide.html`) for this build step, which CLAUDE.md
   requires. Left for the next pass.
7. `src/t2sql/validation/definition_check.py` (untracked, not part of this change) has three E501
   lint errors, so `ruff check .` is red until its owner fixes them.
