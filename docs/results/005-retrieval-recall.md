# 005 - Retrieval recall of the table selector (BM25 + FK walk)

**Date:** 2026-11-07  **Commit:** d3cb36d  **Raw results:** none saved (measured in-session, not written to `eval/results/`)

## Hypothesis
Retrieval should put every table a golden query needs into the prompt's top 6, so that the model rarely has to guess a missing table. This entry measures how often that holds before anything else changes.

## Change
No code change. Measured the existing retriever: BM25 over per-table documents (PII columns excluded), then the FK walk to add linked tables. Metric: recall@6 per golden question, meaning the share of the tables its gold SQL uses that appear in the top 6.

## Setup
Golden set: 150 items (dev and test together). Retriever: `t2sql.retrieval.bm25` plus `t2sql.retrieval.fk_walk`. No model involved, so model, prompt version and repair do not apply.

## Results
| Metric | Value |
|--------|-------|
| Mean recall@6 | **0.964** |
| Questions with every needed table in the top 6 | **139 / 150** |
| Execution accuracy, Qwen3-4B | not measured here (see entry 004) |

## What failed (top groups)
The 11 uncovered questions were not classified in this entry. Checking them is the next step, because a missing table in the prompt would look like a model error in the scoreboard.

## Learned / next
Retrieval is mostly working: 139 of 150 questions have all their tables in the top 6. But recall@6 is a proxy. It shows the tables are present, not that the model uses them or writes correct SQL. It does not prove retrieval is not part of the gap either, since the 11 misses could be the hard questions. Next: list the 11 uncovered questions, and rerun the dev split with retrieval on to check whether accuracy moves.
