# 003 - Model choice: why not the Qwen3.5 series? (research, 2026-11-07)

Status legend: **[verified]** = seen in a search result or in our repo this session; **[secondary]** = only a blog/aggregator/community card; **[not verified]** = could not be confirmed.

## 1. Plain answer to "why Qwen2.5 and not 3.5?"
We are no longer on Qwen2.5. Qwen2.5-Coder-1.5B-Instruct was only the first baseline (2026-11-06, chosen because it fits 4 GB with room to spare). The 2026-11-07 bake-off (`docs/results/003-model-bakeoff.md`) replaced it with Qwen3-4B-Instruct-2507 Q4_K_M. [verified, repo] On the old 50-item dev split the 4B scored 84.8% vs 51.5% for the 1.5B, with 12 questions fixed and 1 broken. On the later 150-item set the honest number is 63.5% dev (no repair). The "3.5 series" question is therefore Qwen3.5-4B vs Qwen3-4B-2507, not vs Qwen2.5.

## 2. Qwen3.5 claims re-checked
| Claim | Finding | Status |
|---|---|---|
| Sizes | Small series 0.8B, 2B, 4B, 9B, Apache 2.0, released about March 2026. | [secondary] (blogs: apidog, besthub, kdnuggets; no official card read) |
| llama.cpp support in our pin (b12175) | Gated DeltaNet is supported in llama.cpp: a Vulkan GATED_DELTA_NET kernel (PR #20334) was reported merged March 2026, and release b10660 reuses "Qwen3-Next and Qwen3.5" recurrent-memory code. b12175 is a later build than b10660, so support is very likely present. We did not run it. | [secondary] for the PRs; the b12175 conclusion is an inference, [not verified] by execution |
| Q4 sizes | 0.8B 0.53 GB, 2B 1.28 GB, 4B 2.71 GB, 9B 5.56 GB (Q4 files). 4B at 2.71 GB is similar to our 2.5 GB Qwen3-4B file, so it should fit 4 GB like the current model; 9B does not fit fully. | [secondary] |
| Speed | One CPU-only run: 4B 8.5 tok/s, 9B 6.5 tok/s, 2B 18.4, 0.8B 23.0. No RTX 3050 / 4 GB numbers found. | [secondary] CPU only; GPU speed [not verified] |
| Thinking | Small models ship with thinking disabled by default; it can be turned on through a llama-server argument. So non-thinking is the default, good for latency. | [secondary] |
| QLoRA on T4 | Unsloth's guide advises against 4-bit QLoRA for Qwen3.5 (higher than normal quantization error); bf16 LoRA needs about 0.8B 3 GB, 2B 5 GB, 4B 10 GB, 9B 22 GB. T4 has no bf16 (fp16 only), so the recommended path is awkward. 4B at 10 GB might fit in 16 GB with fp16, but the guide's recipe is bf16. | Unsloth guide [verified via search result of unsloth.ai/docs/models/qwen3.5/fine-tune]; fp16 viability [not verified] |
| DeltaNet kernels | Without flash-linear-attention (Triton) and causal-conv1d (CUDA, ~8 min compile), transformers falls back to Python loops, about 10x slower (ms-swift guide / skills page). A T4-specific report was not found. Whether the kernels work on Turing is [not verified]. | [secondary] |
| Text-to-SQL evidence | No official BIRD/Spider number and no head-to-head with Qwen3-4B-Instruct-2507 found. A community card (EuricoGVP/Qwen3.5-4b_text2sql) reports base 46.2% -> 54.8% BIRD and 77.1% -> 81.8% Spider dev after fine-tuning (self-reported, own notebook). No score at all was found for Qwen3-4B-Instruct-2507. | [secondary], self-reported, not comparable |

Conclusion: the "parked" reasons are mostly still valid for TRAINING (kernels, no-4bit advice, bf16). For SERVING it is probably fine. There is no evidence that Qwen3.5-4B beats Qwen3-4B-2507 on our task.

## 3. Other small candidates (as found; most not benchmarked by us)
- **Qwen3-4B-Instruct-2507** (current): 4B, Apache 2.0, our measured 63.5% dev / 4 GB OK. [verified, repo]
- **Qwen3.5-4B**: see above; 4B, Apache 2.0 [secondary]; fits 4 GB by size; training awkward.
- **Qwen3.5-2B / 0.8B**: Apache 2.0 [secondary]; 1.3 / 0.5 GB Q4, much faster; likely weaker on hard questions (not tested).
- **OmniSQL-7B**: 7B (also 14B, 32B; no 3B found), SQL-specialised on Qwen2.5-Coder-7B; +8.4 points average over its base under greedy decoding [secondary, paper abstract]; third-party lists 63.9 BIRD dev (decoding unspecified) [secondary]. Q4_K_M is about 4.5 GB, so it does NOT fit 4 GB fully (partial offload, slower, p95 risk). License conflict: paper is CC BY-NC-ND, a host lists weights as Apache 2.0; official card [not verified].
- **Arctic-Text2SQL-R1-7B**: 7.6B, 68.9 BIRD dev / 68.5 test (paper table, matches host) [secondary]; built from OmniSQL checkpoints; same 4 GB problem; license not checked.
- **XiYan-32B**: 67.0 dev / 69.0 test [secondary]; far too large. Smaller XiYan variants: [not verified].
- **sqlcoder**: nothing found this session [not verified].
- **Gemma 3 4B, Phi-4-mini (3.8B), Llama small, SmolLM3**: no text-to-SQL benchmark found; Gemma license is custom terms, Phi MIT, SmolLM3 Apache 2.0 (from memory, [not verified]). No evidence they beat Qwen3-4B on SQL.
- **Qwen3-Coder small variants**: no small dense Coder checkpoint confirmed this session [not verified].

## 4. Recommendation
Keep Qwen3-4B-Instruct-2507 as primary. Nothing found beats it on evidence, within 4 GB, with a clean free-Colab training path. Run only a small time-boxed bake-off (half a day) with two challengers, because the user asked and the cost is low:
1. **Qwen3.5-4B Q4_K_M** (non-thinking, the default) as the only realistic same-size rival.
2. **Qwen3.5-2B Q4_K_M** as a latency probe (is a much faster model "good enough"?).
Skip OmniSQL/Arctic 7B unless we accept partial offload; if curious, run one pass only to measure the ceiling a SQL specialist gives.

Fair protocol: same GGUF source (unsloth Q4_K_M, pinned hash via a copy of `scripts/setup_challenger.sh`), same build b12175 (first check it loads and the server reports the right architecture; if not, bump the pin separately and re-run the Qwen3-4B baseline on the new build), same prompt v2, temperature 0, same context size, no repair, `python scripts/run_baseline.py --split dev` only (test untouched), n=96 dev items. Record p50/p95 and VRAM. Compare with `scripts/compare_runs.py` (paired stats) against `q3_4b` dev run; check that Qwen3.5 thinking is actually off (no reasoning tokens in output).

Switch only if ALL hold: (a) paired accuracy gain of at least +5 points with the paired test not consistent with zero; (b) p95 under 10 s and fits 4 GB VRAM; (c) a working QLoRA/LoRA path on T4 (fast kernels confirmed, a 50-step smoke run finishes in reasonable time and memory). Otherwise stay. A 2B counts as a win only if within about 3 points of the 4B and clearly faster. Because fine-tuning is the next big lever, the training path (c) matters more than the zero-shot score.

## Sources
- https://www.kdnuggets.com/best-small-language-models-on-hugging-face-right-now
- https://apidog.com/blog/use-qwen-3-5-small-models/
- https://besthub.dev/articles/how-to-deploy-and-fine-tune-qwen3-5-small-models-0-8b-9b-locally-476e9d1e67b8
- https://unsloth.ai/docs/models/qwen3.5/fine-tune
- https://huggingface.co/EuricoGVP/Qwen3.5-4b_text2sql
- https://newreleases.io/project/github/ggml-org/llama.cpp/release/b10660
- https://swift.readthedocs.io/zh-cn/latest/_sources/BestPractices/Qwen3_5-Best-Practice.md.txt
- https://arxiv.org/pdf/2503.02240 (OmniSQL), https://huggingface.co/seeklhy/OmniSQL-7B
- https://arxiv.org/pdf/2505.20315 (Arctic-Text2SQL-R1)
