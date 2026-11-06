# 006 - Retrieved few-shot examples: design (not yet wired, not yet measured)

Date 2026-11-07. Code: `src/t2sql/retrieval/examples.py`, tests `tests/unit/test_examples.py`.

## What exists
- `ExampleStore(records)` indexes example questions with the table retriever's BM25 and `tokenize`.
  `top_examples(question, k=3)` returns up to k examples with score > 0, ties by (question, sql).
- Source today: `load_training_jsonl("data/training/train.jsonl")` (327 rows).
- Leakage: `split_of` only yields dev/test, both used for scoring, so NO golden item may be an
  example. Records with a golden-split `template` raise; `examples_for_eval(split, base, golden)`
  also drops any example whose normalised question or SQL equals a golden item.
- Smoke: on the real file nothing is removed (327 -> 327); for "open support tickets" it returns
  simple count questions only, so the training questions are probably too plain to help hard items.

## Wiring into `prompt.build_messages` (later step, do not do it here)
1. New keyword parameter `examples: Sequence[Example] = ()` (default empty = identical output).
2. Render in the user message after the metrics block and before `## Question`, as
   `## Similar solved questions` with `Q: ...` / `SQL: ...` pairs, SQL on one line.
3. Bump `PROMPT_VERSION` v2 -> v3 (also when examples are empty? No: keep v2 text when empty, v3
   only when examples are passed; record it in the results entry).
4. Training rows must be rebuilt with the same builder (and examples drawn excluding the row's own
   question), otherwise train and serve prompts differ.
5. Callers: `run_baseline.py --examples K` builds the store via `examples_for_eval(split, ...)`;
   `pipeline.answer_question` uses the full store.

## Token budget (4 GB VRAM, small ctx)
Current prompt is already large (rules + tables + 8 metrics). Rough sizes: one example is about
60-120 tokens (hard-question SQL up to 250). k=3 adds 200-400 tokens; cap k at 3 and cap rendered
examples at 400 tokens total, dropping the lowest-ranked first. Check `llama-server` `-c` first;
at 4096 ctx keep prompt + examples + 400 output tokens under ~3700. Longer prompts also slow
prompt processing (latency p95 is already over target with repair), so measure.

## Open risks
- Need examples nearer to the golden style (hard questions); the template-generated rows are easy.
- Evaluate on dev first; spend test once. Log result as entry 007.
