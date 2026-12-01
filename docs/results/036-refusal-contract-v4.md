# 036 - Refusal contract (prompt v4): gate passed

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** `eval/results/rag_b1_hybrid_ex3_v4.json`, `eval/results/abstain_baseline_v4.json`

## Hypothesis
Entry 034 showed the pipeline never refuses (0/20). Letting the model answer "cannot answer: reason"
(the contract designed in entry 018) should fix abstention without hurting dev accuracy.
Gate set in advance: dev not worse (paired), false refusals on dev <= 3%, abstention improves.

## Change
`build_messages(..., refusal_contract=True)` -> prompt v4 (still the single prompt builder); the
client recognises a refusal reply; the pipeline stops before verify/repair and returns
`refused` + `reason`, executing nothing. Flag `--refusal-contract` on `run_rag_eval.py` and
`run_abstain_eval.py`. Eval re-frozen (code hashes; no golden change).

## Setup
Qwen3-4B Q4_K_M, K=3 hybrid examples (`examples_b1.jsonl`), dev n=136, no repair; abstention n=30
with API settings. One run each. Numbers re-checked by hand from the raw files.

## Results
| Metric | v3 | v4 |
|---|---|---|
| Dev execution accuracy | 79.4% (108/136) | 80.9% (110/136) |
| Paired: v3-only right / v4-only right | | 2 / 4, McNemar p=0.69, 95% CI [-2.2, +5.1] pts: noise |
| False refusals on dev | 0 | **0/136** |
| Must-refuse refused (n=20) | 0/20 | **20/20** |
| Abstention scorer pass (n=30) | 6/30 | 26/30 |
| Ambiguous items (clarifying question) | 6/10 | 6/10 |

## What failed
Nothing in the gate. Ambiguity handling is unchanged (4 of 10 ambiguous items still answered
directly); that is the clarifier's job, not the refusal contract's.

## Learned / next
The model knew all along that it could not answer; it lacked a way to say so. Giving it a structured
"no" cost nothing on dev. Gate passed, so v4 becomes the production default (API + UI). Previous
agreement numbers (entry 029, 033) were measured on v3 and must be re-measured on v4. Not shown:
false refusals on real users' questions; abstention n=30 is small.
