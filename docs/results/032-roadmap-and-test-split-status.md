# 032 - Roadmap reset, doc drift fixed, test-split status

**Date:** 2026-11-30  **Commit:** 73b9ac6 + this change  **Raw results:** `eval/results/q3_4b_test_norepair.json` (read only, no new run)

## Hypothesis
None. This is a bookkeeping entry: it records the 2026-11-30 roadmap, corrects claims in the docs
that the code does not support, and finds out whether the frozen test split is still clean.

## Change
- Roadmap (Opus-verified): north star "never confidently wrong", measured as confident-but-wrong
  as a share of all questions plus coverage, proven once on the test split, a fresh hard set and a
  second database. Plan file kept outside the repo; phases summarised in `docs/PROJECT_CONTEXT.md` later.
- CLAUDE.md pipeline line: no LangGraph (the repair loop is plain Python), no dense retrieval
  (BM25 + FK walk + K=3 retrieved examples).
- README: same pipeline fixes, `tables_used` removed from the JSON (prompt v2), numbers section
  rewritten on the 214-item set (entries 023, 026, 028, 029, 031).
- Correction to entry 006's header, which still says "not yet wired": examples are wired and on in
  the API (`EXAMPLES_K=3`, hybrid selector, `api/main.py`).

## Setup
Read-only comparison of the 17 item ids in `q3_4b_test_norepair.json` (2026-11-06, prompt v1,
mode all, no repair) against the current test split (`split_of`, 78 items).

## Results
| Question | Answer |
|---|---|
| Old test items still in the current test split | 17 of 17 (same templates) |
| Share of current test split seen once | 17 / 78 = 22% |
| Failure modes of those items discussed later | 4 (entry 003: commerce_06, sales_hr_01, subscriptions_06, usage_04) |
| Test items edited by golden QA (entry 019, `docs/audit/04-golden.md`) | wording / tie-rule fixes to the answer key, not model-driven |
| Training-arm shape twins on test items (`docs/audit/03-leak-dupe.md`) | subscriptions_04, usage_03, usage_04 (different constants) |

## What failed
Nothing ran. The earlier statement "test split not spent" was imprecise: 22% of it was scored once,
before the current prompt, retrieval and example store existed.

## Learned / next
The test split is lightly touched, not burned: one look, on an old prompt, and its result fed the
model bake-off. Remedy: when the test split is spent (roadmap Phase 3), report accuracy on all 78
items AND on the 61 never-scored items; if the two differ by more than the noise band, say so.
Next: test-spend ledger so every future look is logged and repeats are refused.
