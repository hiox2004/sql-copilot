# 041 - Serving measurement (3 samples per answer) and agreement at max_tokens 512

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** `eval/results/serving_a_parallel.json`, `eval/results/serving_b.json`, `eval/results/serving_c.log` (partial, no JSON), `eval/results/consistency_v4_rows_mt512.json`

## Hypothesis
Entry 039 left two open questions: can "answer + 3 trust samples" meet the latency budget on this GPU (p95 first answer < 10 s, p95 trust done < 20 s, sample failure < 2%), and does agreement still work at 512 reply tokens (entry 039 cut 22% of samples at 200)?

## Change
- `scripts/bench_serving.py` (new, dev-only): seeded 30 dev questions, greedy + 3 samples, per-question timings, VRAM sampling. Added a GPU cool-down guard: before each question it waits (no requests) while the GPU is at or above 80 C, until 65 C.
- `scripts/run_consistency_eval.py`: no change. The 512 run was resumed several times; the partial file had duplicate item lines from the restarts, which were de-duplicated by item id (first occurrence kept, backup kept outside the repo).
- No production or config defaults changed.

## Setup
RTX 3050 4 GB, Qwen3-4B Q4_K_M, prompt v4 (refusal contract), K=3 hybrid examples, dev only. Server flags are in each table. Single runs, n=30 questions (90 samples) per full run.

## Results: serving (200-token replies, `scripts/bench_serving.py`)
| Setup | Server flags | Samples | First answer p50 / p95 | Trust done p50 / p95 | Sample failures | Peak VRAM | Status |
|---|---|---|---|---|---|---|---|
| a | `-c 4096` (4 slots share the pool), parallel 3 | 90 | 4.3 / 7.9 s | 6.1 / 9.6 s | **90/90 HTTP 500** ("context exceeded") | 3234 MiB | failed |
| b | `-c 8192 -fa on -ctk q8_0 -ctv q8_0 -np 3` (n_ctx_slot 2816), parallel 3 | 90 | 4.2 / 6.9 s | 11.0 / 18.7 s | 0 (0.0%) | 3288 MiB | **meets all three targets** |
| c | `-c 4096` server defaults, sequential 3 | 45 (15 questions, stopped) | mean 4.5, p95 6.6 s | p95 23.4 s (mean 15.5 s) | 0 in logged lines | not sampled | partial, misses the 20 s target |

Setup c was stopped at 15 of 30 questions when the GPU reached 87 C; its numbers are from the log lines only. Setup b in its first attempt was stopped at 12 of 30 (81 C) and rerun in full with a cool-down guard (6 pauses at 80 C); the table shows the full rerun.

## Results: agreement at max_tokens 512 (dev, n=136, prompt v4, 3 samples, greedy regenerated at 512)
| Signal | 039 (200 tokens) | 041 (512 tokens) |
|---|---|---|
| Greedy correct | 110/136 (80.9%) | 109/136 (80.1%) |
| AUROC a3 (3-sample row agreement) | 0.797 | 0.736 |
| AUROC a2 | 0.696 | 0.630 |
| a3 - a2 (paired bootstrap 95%) | +0.101 (0.030 to 0.176) | +0.107 (0.029 to 0.193) |
| a3 = 1.0 (all agree): coverage | 65.4% | 83.8% |
| a3 = 1.0: confident-but-wrong / all | 4.4% | **9.6%** |
| a3 = 1.0: selective accuracy / Wilson low | 93.3% / 86.1% | 88.6% / 81.5% |
| a3 + length tie-break (dev threshold): coverage / conf-wrong | 68.4% / 4.4% | 64.7% / 4.4% |
| Failed samples | not separated (22% cut at 200) | 12 of 408 (2.9%): exec 10, guard 2, refused 1; 0 truncated |
| Sampling seconds per question, mean | 12.8 s | 15.2 s |

Stored-row re-checks: 124 items, 7 mismatches (entry 039: 4 of 93). Unexplained, same kind as before.

## Interpretation
- At 512 tokens the dev-chosen rule "all three agree" no longer meets the pre-set target (<= 5% confident-but-wrong at >= 60% coverage): it is 9.6% at 84% coverage. The length tie-break still meets it (4.4% at 65%), but its threshold was chosen on this same dev run, so the number is optimistic.
- The 200-token result in 039 was partly an artifact of truncation. The 512 run is the fairer comparison and it is weaker.
- Latency at 512 tokens does not fit the budget in sequential mode: total per question (greedy + 3 samples) has p50 19.6 s and p95 40.2 s (max 47 s).

## What failed (be specific)
1. Setup a: 4 slots share one 4096-token KV pool; parallel samples overflowed (160 "context exceeded" lines in the server log). Not usable.
2. Setup b at 512 tokens: the server crashed with CUDA out of memory after about 90 items (served VRAM was 3288 MiB idle of 4096). At 200 tokens the same setup was fine. So setup b is not safe for 512-token replies on this card.
3. Thermal: setup c reached 87 C and was stopped; setup b reached 81 C in its first attempt; the 512 run reached 82 C in early stints. All were stopped or paused per the 80/85 C rule. The 512 run was stopped and resumed several times (GPU limits, the OOM crash, and one stop by the coordinator); it resumed from the partial file each time.
4. The llama-server log for setup a was reused as the log for c; c itself logged no context errors. Max prompt tokens seen in the logs: 2021 (c and a), 1752 (b, 200-token run); 512-token run max 1988.

## Recommendation (not applied; config defaults unchanged)
- For 200-token traffic only: setup b, `MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf CTX=8192 LLAMA_EXTRA_ARGS="-fa on -ctk q8_0 -ctv q8_0 -np 3" bash scripts/start_llama.sh`, with `LLM_CONTEXT_TOKENS=2816` (per-slot size, not the total). It meets the three targets (6.9 s / 18.7 s / 0%).
- For agreement at 512 tokens, which is what the trust layer needs: setup b crashes, and the sequential setup (`CTX=4096 LLAMA_EXTRA_ARGS="-fa on -ctk q8_0 -ctv q8_0 -np 1"`, LLM_CONTEXT_TOKENS=4096) ran the whole run cleanly but p95 40 s per question. Neither meets the target. The trust check as specified (3 samples at 512 on this GPU) is not shippable yet. Options to measure next: 2 samples, `-np 2` with a larger context, or a sampling budget only for flagged answers.
- Stop `llama-server` after measuring (done at the end of this run; GPU shows no llama process).

## Honest notes
- n is small: 30 questions per setup, one run each (except the b rerun). p95 over 30 items is near the maximum.
- The 512 agreement run was interrupted by GPU limits and a server crash and resumed. The final file is the union of all stints with duplicates removed (de-duplication by item id, first occurrence kept). Items redone after a stop may have new samples; greedy was regenerated at 512 each stint.
- Dev only. Test, `data/eval/hard` and northwind were not touched.
- The thresholds in the tie-break rows were chosen on the same dev data, so they are hypotheses.

## Maximum GPU temperature
87 C (setup c, stopped). Other peaks: 81 C (b first attempt), 80 C (b rerun, paused at 80), 82 C (512 run, stint stopped), 75 C (later 512 stints). Limit rule: pause at 80 C, stop at 85 C, wait for 65 C between stints.

## Docs to add
- `docs/setup.md`: the two server configs above (via `LLAMA_EXTRA_ARGS`), `LLM_CONTEXT_TOKENS` 2816 for setup b, the bench script and its `--setup`/`--mode` options, the 512 OOM caveat.
- `docs/study-guide.html`: per-slot context and KV-pool sharing (why parallel samples overflow), CUDA OOM at longer replies, the temperature guard.
- `docs/results/README.md`: scoreboard row for 041.
- Consider a trust-layer decision entry: 512-token sampling latency vs the 20 s budget.
