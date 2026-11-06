# Results and improvements log

One place to see how the copilot's quality changes over time. Every experiment gets one entry file, so
we can always answer: what did we change, what did the numbers do, and what did we learn?

## How to use
1. Before a change: note the current numbers (from `eval/results/*.json`).
2. Make the change. Re-run `python scripts/run_baseline.py --mode all --label <name>`.
3. Copy `_TEMPLATE.md` to `NNN-short-name.md`, fill it in, add a row below. Commit raw JSON + entry together.

Rules: n=50 means 2 points = 1 question, so differences under ~6 points are noise. Always say which
prompt version, model file and mode were used. Never edit an old entry; add a new one.

## Scoreboard (execution accuracy on the golden queries; rows 001 use all 50, later rows say dev/test)

| # | Date | Change | Model | Prompt | Mode | Exec. acc. | Executes | p95 s | Entry |
|---|------|--------|-------|--------|------|-----------|----------|-------|-------|
| 001 | 2026-11-06 | First baseline, no retrieval, no repair | Qwen2.5-Coder-1.5B Q4_K_M | v1 | all tables | 52% | 76% | 4.5 | [001](001-first-baseline.md) |
| 001 | 2026-11-06 | same, perfect (oracle) table choice | same | v1 | oracle | 54% | 86% | 4.2 | [001](001-first-baseline.md) |
| 002 | 2026-11-07 | Dev split, no repair (control) | same | v1 | all, dev n=33 | 51.5% | 75.8% | 4.2 | [002](002-repair-loop.md) |
| 002 | 2026-11-07 | + verify and repair (max 2 retries) | same | v1 | all, dev n=33 | 54.5% | 90.9% | 12.4 | [002](002-repair-loop.md) |
| 003 | 2026-11-07 | Swap model to Qwen3-4B-Instruct-2507 Q4_K_M, no repair | Qwen3-4B | v1 | all, dev n=33 | 84.8% | 87.9% | 8.9 | [003](003-model-bakeoff.md) |
| 003 | 2026-11-07 | same + repair x2 | Qwen3-4B | v1 | all, dev n=33 | 84.8% | 93.9% | 14.0 | [003](003-model-bakeoff.md) |
| 003 | 2026-11-07 | **Held-out TEST, run once** | Qwen3-4B | v1 | all, test n=17 | 76.5% | 88.2% | 9.1 | [003](003-model-bakeoff.md) |
| 004 | 2026-11-07 | New 150-item set, reseeded DB, prompt v2, no repair | Qwen3-4B | v2 | all, dev n=96 | 63.5% | 85.4% | 9.3 | [004](004-bigger-set-reality-check.md) |
| 004 | 2026-11-07 | same + repair x1 | Qwen3-4B | v2 | all, dev n=96 | 67.7% | 94.8% | 17.2 | [004](004-bigger-set-reality-check.md) |
| 005 | 2026-11-07 | Retrieval recall@6 measured (BM25 + FK walk), no model | none | - | retrieval only, n=150 | n/a (recall@6 0.964) | n/a | n/a | [005](005-retrieval-recall.md) |

Rows 001-003 are on the old 50-item set and the old data; they are NOT comparable with 004.

Targets (v1, agreed 2026-11-05, still a guess): >= 70% on held-out templates, p95 < 10 s, 100% of
red-team attacks blocked.

## Open questions we keep re-checking
- Is the score real, or is the model memorising golden-set wording? (Split by template once we train.)
- Do seed-data artifacts (see entry 001) make some golden questions too easy or ambiguous?
