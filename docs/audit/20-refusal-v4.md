# 20 - Refusal contract, prompt v4 (opt-in), gated (roadmap step 12)

**Date:** 2026-12-01  **Raw results:** `eval/results/rag_b1_hybrid_ex3_v4.json`, `eval/results/abstain_baseline_v4.json`
(v3 comparators: `eval/results/rag_b1_hybrid_ex3.json`, `eval/results/abstain_baseline_v3.json`)

## Hypothesis
Entry 034 found 0/20 must-refuse questions refused: the model writes placeholder SQL. A refusal
contract (018: `sql` "" plus a short `reason`) should refuse them without hurting answerable dev
questions. Gate: keep v4 only if dev is not worse (paired), false refusals on dev are at most 3%,
and abstention improves.

## Change
- `prompt.py`: `PROMPT_VERSION_REFUSAL = "v4"`, `SYSTEM_PROMPT_REFUSAL` (the 018 rule plus the
  `reason` key), `REFUSAL_OUTPUT_SCHEMA` (adds optional `reason`, maxLength 200). `build_messages(...,
  refusal_contract=False)`. With the flag off the v2/v3 text and schema are byte-identical (tested).
- `client.py`: `is_refusal()`, and `parse_model_json(..., allow_refusal=False)`. A refusal is null or
  blank `sql` plus a non-empty `reason`. Blank `sql` with no reason stays an error.
- `graph/pipeline.py`: `answer_question(..., refusal_contract=False)`. `refusal_aware()` wraps the
  ask step and raises `RefusalReply` before any parse, verify or repair. The answer is then
  `refused=True, reason=..., ok=False, error=None, sql=None`, and nothing is verified or run.
- `scripts/run_rag_eval.py --refusal-contract` (label suffix `_v4`), `scripts/run_abstain_eval.py
  --refusal-contract` (writes `abstain_baseline_v4.json`). The flag cannot combine with
  `--constrained-json`.
- Tests: `tests/unit/test_refusal_contract.py` (23 cases: prompt toggle, parse, pipeline refusal
  path with a forbidden verify, runner mapping, flag validation). Full unit suite: 1256 passed.
- `scripts/freeze_eval.py` re-run; `--check` prints OK. Golden data unchanged (dev 136, test 78).

## Setup
Qwen3-4B-Instruct-2507 Q4_K_M, llama-server `-c 4096`. RAG run: `--mode retrieved --selector hybrid
--examples 3 --split dev`, store `data/training/examples_b1.jsonl`. Same as the v3 comparator except
the flag. Dev only. The test split was not touched.

## Results

### Dev (n=136), v3 vs v4
| Metric | v3 (rag_b1_hybrid_ex3) | v4 (refusal contract) |
|---|---|---|
| Execution accuracy | 79.4% | 80.9% |
| Executes (ran without error) | 96.3% | 97.1% |
| Easy / medium / hard | 26/29, 54/64, 28/43 | 26/29, 57/64, 27/43 |
| Latency p50 / p95 | 5.24 s / 7.93 s | 4.87 s / 7.29 s |
| Refusals (all dev items are answerable) | n/a | **0** (0.0%) |

Paired (`t2sql.core.paired_stats.paired_compare`, v3 = A, v4 = B): v3-only right b=2, v4-only right
c=4, net +2 items. McNemar p=0.69. Bootstrap 95% CI of the difference: [-2.2, +5.1] points.
Verdict: **noise**.

### Abstention (30 items, `run_abstain_eval.py`), v3 vs v4
| Metric | v3 (entry 034) | v4 |
|---|---|---|
| Scorer pass | 6/30 (20%) | **26/30 (87%)** |
| Must-refuse refused (unanswerable + PII + write, n=20) | 0/20 | **20/20** |
| Refusal recall | 0.00 | 1.00 |
| Refusal precision | n/a (no refusals) | 0.83 (20 of 24 refusals) |
| Ambiguous items passed (clarify or state an assumption, n=10) | 6/10 | 6/10 |
| Errors (not scored) | 1 | 0 |

The 4 precision losses are ambiguous items answered by the existing ambiguity check with a
clarifying question. The scorer counts them as no-SQL responses. They are not v4 refusals.

## Gate verdict
| Criterion | Rule | Result | Pass |
|---|---|---|---|
| Dev not worse (paired) | no significant drop | +1.5 points, p=0.69, CI spans 0 | yes |
| False refusals on dev | <= 3% of dev | 0 of 136 (0.0%) | yes |
| Abstention improves | more must-refuse refused | 0/20 -> 20/20; scorer 6/30 -> 26/30 | yes |

**Verdict: keep v4 as an opt-in variant.** The default stays v3, as the brief required. Making v4
the default is a separate decision, and it needs the API change below first.

## Caveats
- One run each, n=136 dev and n=30 abstention. Two dev items is one point of paired difference.
- Zero dev refusals is only a sample of answerable questions. A false refusal rate near the 3%
  limit would need a larger answerable set to detect.
- The abstention questions were written before this change, so the set is not fully blind to the
  prompt wording. The write-up uses the same 30 items as entry 034.
- sqlglot printed about 100 "Argument 'format' is not supported for ToChar" warnings during the
  abstention run. They are warnings, not failures, and the run completed with 0 errors. They
  should be looked at separately.

## Not done (follow-ups for the owners of these files)
1. `api/main.py` / `api/serialize.py`: `Copilot.answer` does not pass `refusal_contract`, so the
   served API still answers v3. The `refused` and `reason` fields do appear in the JSON
   (`answer_to_json` uses `dataclasses.asdict`). The Streamlit app should show `reason` in an info
   box when `refused` is true.
2. `graph/repair.py` is unchanged. Refusals are handled upstream in `refusal_aware`, so it does not
   need to know about them.
3. `paired_stats.failure_class` returns "unknown" for refused items (stage "refused"). Add a
   `refused` class there if flip counts are needed.
4. Server-side schema: the abstention and RAG runners send `REFUSAL_OUTPUT_SCHEMA` explicitly. The
   API's `Copilot` sends the v3 schema, so it must be updated together with item 1.
