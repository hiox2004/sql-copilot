# RAG1 code map: where retrieval happens in SQL Copilot

Read-only trace from the code (no model, no DB run). Example question: **"How many open tickets are there?"**
Anything not confirmed from code is marked **UNVERIFIED**.

## The big picture (4 steps, in order)

Question -> **Retrieve** (pick tables + pick example SQL) -> **Generate** (build prompt, call model) -> **Verify** (Guard + EXPLAIN, repair loop) -> **Guard + run** (read-only execution).

Entry point: `src/t2sql/graph/pipeline.py` `answer_question()`. The API calls it through `api/main.py` `Copilot.answer()`.

## 1. Table retrieval (picks which tables the model sees)

Only used when the schema has more than 8 tables (`RETRIEVAL_MIN_TABLES` in `retrieve.py`). Our DB has 36, so it always runs.

| Piece | File, function | Plain words |
|---|---|---|
| Entry | `retrieval/retrieve.py` `select_tables_with_reason()` | Returns (table list, fallback flag). |
| Table "documents" | `retrieval/bm25.py` `build_table_docs()` | One bag of words per table: table name, dictionary description and synonyms, business terms that point at it, non-PII column names and descriptions. PII columns are skipped. |
| Scoring | `retrieval/bm25.py` `bm25_scores()`, `rank_tables()` | BM25: a table scores higher when it has the question's words, rare words count more, long docs are penalised a bit. Top k=3 with score > 0. |
| Word splitting | `retrieval/bm25.py` `tokenize()` | Lowercase, split on non-letters (`support_tickets` -> `support`, `tickets`), drop stopwords (`how`, `many`, `are`...), strip plural `s`. |
| Graph expansion | `retrieval/fk_walk.py` `expand_with_fk()` | Seeds first, then tables one foreign-key hop away (both directions), in name order, capped at 6 names. |
| Fallback | `retrieve.py` `fallback_tables()` | If nothing scores: prefix match (first 5 letters), then the 4 most-connected tables, with a names-only catalog. |

**Dense (embedding) search: not in this code.** "Hybrid" in this project means BM25 plus FK graph walk (and, for examples, MMR diversity). No vector store, no embedding model in `src/t2sql/retrieval/`. (UNVERIFIED that no embeddings exist elsewhere; I only checked this package.)

**Example for the question** (plausible, UNVERIFIED exact order):
- Tokens: `open`, `ticket`, `there` (`how`, `many`, `are` are stopwords).
- `support_tickets` matches both `ticket` (name, synonym "tickets") and `open` (its status column note "Open tickets means open and pending"). Expected top seed.
- `ticket_comments`, `csat_surveys`, `support_agents` match only `ticket` (in their descriptions).
- FK walk from the seeds adds neighbours such as `organizations`, `users`, `support_agents`, `ticket_comments`, `csat_surveys`, up to 6 names total.

## 2. Context text (what the table retrieval hands to the prompt)

File: `retrieval/context.py` `render_context()`. It builds this text (names of sections are exact):

- `## Business rules`: all global rules from `data/dictionaries/saas.yaml`. Always included.
- `## All tables (names only)`: only in fallback mode (`render_catalog`).
- `## Tables`: `render_tables()` for the selected tables only. Each line: `TABLE support_tickets(id integer, status varchar in {open, pending, ...}, ...) -- <description>`, then `FK` lines, then dictionary value meanings. PII columns are never printed.
- `## Business metrics (reference SQL)`: **all** metrics, always, not filtered by retrieval. For our question this includes the `open_tickets` metric SQL (`status IN ('open','pending')`). This is a strong hint the model sees even if the tables were wrong.

Dictionary role: the YAML (`retrieval/dictionary.py` `load_dictionary()`, validated into `core/dictionary_models.py`) supplies descriptions, synonyms, business terms (`ticket` -> `support_tickets`), allowed values and metric SQL. Without it the model would not know that "open" means `open` or `pending`.

## 3. Few-shot example retrieval (picks solved examples to show)

| Piece | File, function | Plain words |
|---|---|---|
| Store on disk | `data/training/examples_b1.jsonl` | 2398 chat rows (system + user + SQL answer), each with `meta` (tables, pattern, template). Default path in `core/config.py` `DEFAULT_EXAMPLES_STORE`. |
| Load for production | `retrieval/example_service.py` `load_example_service()` | Reads the store with `examples.py` `load_training_jsonl()`, drops questions equal to golden-set questions and examples naming PII words. Any error means "no examples" (never crashes). |
| Service | `retrieval/example_service.py` `ExampleService.select()` | Calls the chosen selector on the **retrieved** table list, returns up to K examples. |
| Selectors | `retrieval/examples_v2.py` `select_examples()` | `lexical` (BM25 on example questions), `tables` (table overlap), `mmr` (diverse), `shape` (SQL shape: group, top-N, ratio, anti-join, join), `hybrid` (default: MMR over table overlap + lexical). |
| Limits | `config.py` (`EXAMPLES_K=3`, `EXAMPLES_SELECTOR=hybrid`); `prompt.py` `MAX_EXAMPLES=3`, `EXAMPLE_TOKEN_BUDGET=400` | At most 3 examples, roughly 400 tokens. |
| Leak rule (eval) | `retrieval/examples.py` `examples_for_eval()`, `ExampleStore.__init__` | Eval drops any example equal to a golden item (question or SQL) and rejects golden-split templates. Production only drops golden questions. |

**Example for the question** (plausible, UNVERIFIED): the store has about 20 rows whose question mentions both "open" and "ticket", e.g. "Count customers with no tickets where status is open." and "Open tickets (status open or pending) per support agent id...". Lexical/MMR would likely pick 2-3 of these, diverse in shape.

**Finding (confirmed by reading code):** `load_training_jsonl()` builds `Example(question, sql)` only, so `tables` is always `()` in production. `ExampleService` therefore gets `tables=[]` for every example, and the table-overlap term in `tables` and `hybrid` is always zero. Production `hybrid` is effectively MMR over question words plus SQL shape. The eval scripts (`scripts/eval_example_selectors.py`, `load_store()`) do read `meta.tables`, so eval and production may not match. Size of the effect: UNVERIFIED (not run).

## 4. Prompt assembly

File: `generation/prompt.py` `build_messages(question, context, today, examples)`.

Two messages:
1. `system`: `SYSTEM_PROMPT` (rules: use only listed tables, today's date, no `NOW()`, money in cents, JSON with `sql` and `assumptions`). Date filled from the pinned clock.
2. `user`: `context` (from step 2) + optional `## Similar solved questions` (`render_examples()`: `Q: ...` / `SQL: ...` pairs) + `## Question` + the question.

Prompt version: v2 without examples, v3 with examples (`prompt_version()`).

Shrinking (`graph/pipeline.py` `_fit_prompt()`): if the estimated tokens exceed the context (`-c 4096`), it drops in order: value hints, then examples, then the lowest-ranked tables. Still too big: `PromptTooLarge` (HTTP 413).

## 5. Order inside `answer_question()` (`graph/pipeline.py`)

1. **Retrieve tables**: `select_tables_with_reason()` (step 1).
2. **Retrieve examples**: `example_selector(question, selected)` (step 3). Examples use the retrieved tables.
3. **Build prompt**: `_fit_prompt()` -> `build_messages()` (step 4), with `render_context()` (step 2).
4. **Generate + verify loop**: `graph/repair.py` `generate_with_repair()`. Calls the model (`ask`), parses JSON, then `verify_sql()` in `validation/verify.py`: Guard (`validation/guard.py` `guard_sql`, SELECT-only) then plain `EXPLAIN` (never `EXPLAIN ANALYZE`). On failure it may run `prerepair` (deterministic column fix) and retries up to `MAX_RETRIES` with `repair_hint()` (real schema facts). `widen_tables()` can add tables the error names.
5. **Guarded run**: `validation/executor.py` `run_guarded()` (read-only, own timeout, `SET LOCAL`). Result rows capped at 200 (`MAX_ANSWER_ROWS`).

Answer returned: `Answer` dataclass (`sql`, `rows`, `assumptions`, `tables_used`, `fallback`, `prerepaired`, `seconds`).

## Where to read next (for a beginner)

- `retrieval/bm25.py`, then `retrieve.py`; `generation/prompt.py` for the exact model text; `graph/pipeline.py` `answer_question()` for the order.

## UNVERIFIED list

- Exact top-3 seed tables and final 6-table set for the example question (needs running `select_tables` on the real schema snapshot).
- Exact example rows picked by `hybrid` (needs running `select_examples`).
- Size of the production table-overlap gap versus eval (needs a run).
- No embedding or vector search exists in `src/t2sql/retrieval/` (checked this package only).
