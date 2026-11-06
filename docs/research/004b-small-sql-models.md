# 004b - Small SQL models: SLM-SQL, deepseek-1.3B, pip-sql (research, 2026-11-07)

Legend: **VERIFIED** = primary page/paper read this session (via fetch tool, which summarises the page; the arXiv PDF was binary, the HTML version was read). **SECONDARY** = search snippet or aggregator. **NOT FOUND** = searched, no result. No numbers invented.

## 1. The three pasted claims

### 1a. SLM-SQL-1.5B (cycloneboy) - number real, framing misleading
- Id `cycloneboy/SLM-SQL-1.5B`; base Qwen2.5-Coder-1.5B-Instruct, SFT then GRPO (the "Base" variant stops after SFT). VERIFIED (GitHub README https://github.com/CycloneBoy/slm_sql).
- 67.08% BIRD **dev** EX (0.5B: 56.87%; BIRD private test 70.49% / 61.82%). VERIFIED (README, ACL Anthology https://aclanthology.org/2025.findings-ijcnlp.92/).
- **The 67.08 is NOT greedy.** Paper (https://arxiv.org/html/2507.22478): "each SQL generation experiment produces 64 samples, while the merge revision process generates 8 samples"; this is "corrective self-consistency" (vote + merge-revision). Appendix D.1: 16 samples gives 64.84, 64 samples gives 67.08. The "w/o corrective self-consistency" row is 61.95 for 1.5B (50.96 for 0.5B), and the paper does not define it precisely (voting without the revision step, apparently). No true single-sample greedy number found. pass@64 = 82.64 (upper bound). VERIFIED (HTML read via summariser).
- **It emits reasoning tokens**: prompt asks for `<think>...</think><answer>SQL</answer>`; SFT trains chain-of-thought first. VERIFIED. The prompt template has an `{EVIDENCE}` slot (BIRD hint), so the score likely uses evidence (paper does not state it explicitly).
- "Outperforming 7B/15B baselines" is not in the abstract; it is in Table 2 / Section 3.2 (example quoted: 0.6B 59.52% beats 7B DTS-SQL). Those comparisons are 64-sample vs mostly single-pass baselines. VERIFIED.
- License: HF page for SLM-SQL-1.5B shows apache-2.0 (HF card README is empty, so no card-level terms). Base Qwen2.5-Coder-1.5B is Apache 2.0 (from memory, NOT re-checked; note Qwen2.5-Coder 3B is under Qwen-Research license, 1.5B is Apache). Size: HF metadata shows ~2B params BF16 (tied/embedding counting; name says 1.5B). GGUF: HF lists "2 quantized models" but names not read; official GGUF NOT FOUND; ~1.0-1.2 GB at Q4_K_M expected for a 1.5B (estimate, not sourced; the pasted "~1.7 GB" is NOT verified). Prompt format: `<think>`/`<answer>` template from the paper; model card empty.

### 1b. "deepseek-coder-1.3b-instruct SQL SFT gets 62.19% BIRD dev" - mislabeled
- 62.19 is a Table 2 row of the SLM-SQL paper for **SLM-SQL-1.3B** (base deepseek-coder-1.3b-instruct, SFT + GRPO, 64-sample corrective self-consistency, `<think>` output), BIRD dev; test column blank. NOT an SFT-only plain-model figure. VERIFIED (arXiv HTML). The same paper's Spider table has this model at 72.86 (SFT, SC) up to 78.08 (SFT+RL, CSC, test): different benchmark.
- Id `cycloneboy/SLM-SQL-1.3B`: license **CC-BY-NC-4.0** (non-commercial), ~1B params BF16 per HF metadata, quantizations listed but unnamed. VERIFIED (HF page). Base deepseek-coder licence = DeepSeek Model License (commercial use allowed with use restrictions; from memory, NOT re-checked). Plain deepseek-coder-1.3b-instruct on BIRD: 24.1 in another paper's table, split unclear (SECONDARY, arXiv 2408.03256).

### 1c. pip-sql-1.3b (PipableAI) - Spider easy bucket only
- Id `PipableAI/pip-sql-1.3b`; license apache-2.0; base described only as "distilled model built on the deepseek base model" (tags also say llama); HF metadata shows ~1B F32. VERIFIED (https://huggingface.co/PipableAI/pip-sql-1.3b).
- Card reports Spider via the test-suite-SQL-eval framework (2,200 points): easy 78.5 / medium 57.5 / hard 42.1 / extra 28.3. VERIFIED. **78.5 is the easy bucket, not overall.** Earlier card revisions say 71.1/49.9/31.5/24.1, and a README commit shows 74.0/54.0/36.5/30.0 ("pip-sql-1b-Qstar") (SECONDARY): numbers moved between revisions, self-reported. Overall accuracy NOT FOUND; decoding method not stated.
- Prompt: `<schema>...</schema><question>...</question><sql>` and read until `</sql>`. VERIFIED. Community GGUFs exist (afrideva, QuantFactory Q2-Q8, mradermacher; SECONDARY). ~1.3B so about 0.8-0.9 GB at Q4 (estimate; the pasted "~1.2 GB" NOT verified). The model was trained on Spider/BIRD-style data (dataset PipableAI/pip-txt-to-sql-spider-bird-dataset) -> contamination risk.

## 2. Could any beat Qwen3-4B-Instruct-2507 on OUR task?
Plausibly none out of the box. Reasons:
- All three are 1-1.5B models; our 4B already gets 63.5% dev zero-shot. Their headline numbers are BIRD/Spider-trained and (SLM-SQL) 64-sample vote. On a 4 GB laptop with p95 < 10 s we cannot afford 64 samples or long `<think>` chains (our own repair retry already costs about 7 s on 4B).
- Benchmarks transfer poorly: BIRD/Spider are SQLite, BIRD gives a human "evidence" hint per question (we have a data dictionary instead, different style), the schemas are small/clean public ones the models were trained on (Spider/BIRD train sets, synthetic data built from them), so memorisation/contamination inflate scores, and EX is scored on a fixed DB. None test Postgres syntax (date_trunc, interval, FILTER, ::casts), business metrics (MRR, churn rules), our JSON `{sql, tables_used, assumptions}` contract or the Guard. These models were also fine-tuned to a rigid prompt format (`<think>/<answer>`, `<schema>/<sql>`), so they may drop or break our JSON contract; a fair test needs a format adapter, or better, our own QLoRA.
- Fair test on our harness: same GGUF Q4_K_M, same server build, our prompt v2 (or the model's native prompt as a second arm, labelled), temperature 0 / single sample, no repair, `run_baseline.py --split dev` (n=96), paired comparison with `scripts/compare_runs.py` vs `q3_4b`; record JSON-valid rate, p50/p95, VRAM, tokens out. Never use test split. Count reasoning tokens in latency.
- The more useful role for these papers: recipe evidence that small models + SFT + execution-reward RL gain a lot (SLM-SQL: average +31.4 points over base across 5 models, README). That supports our QLoRA plan more than swapping base.

## 3. Other small SQL-capable models (<= 4B), one line each
- **Think2SQL-4B** (`anonymous-2321/Think2SQL-4B`): 4B, Qwen/Qwen3-4B fine-tuned (thinking off, visible `<reasoning>` then `<answer>`), license apache-2.0 only seen in a README commit (SECONDARY; page states none), trained on BIRD, SQLite prompt; HF scores not on page (paper arXiv 2504.15077 compares with o3, numbers not read). Reasoning output = slow. Fine-tune of base-hybrid Qwen3-4B.
- **Reasoning-SQL** (arXiv 2503.23157): GRPO with partial rewards on Qwen2.5-Coder 3B/7B/14B; 14B headline only; 72.78 is BIRD **test** inside CHASE-SQL pipeline, not dev (SECONDARY). Public weights for the 3B: NOT FOUND.
- **Arctic-Text2SQL-R1**: HF shows 7B (68.9 dev / 68.5 test, Apache-2.0, base Qwen2.5-7B-based; VERIFIED snippet); 14B 70.1/70.0, 32B 70.5/71.8 (SECONDARY). No 1.5B/3B found (NOT FOUND). Does not fit 4 GB.
- **OmniSQL**: sizes 7B, 14B, 32B only; no 1.5B/3B (NOT FOUND, confirmed in HF listing). 7B too large.
- **Qwen3-Coder**: only 30B-A3B MoE and larger (480B, "Next") found; no small dense Coder (SECONDARY, NOT FOUND for 4B/8B). 30B-A3B does not fit 4 GB.
- **Qwen3.5-4B / 2B**: see 003; Apache 2.0 [secondary]; instruct-capable; no verified SQL score.
- **Qwen3-4B-Instruct-2507 fine-tunes**: community ones exist (e.g. Ellbendls/Qwen-3-4b-Text_to_SQL on Gretel synthetic data, with GGUF; ximosss/bird-text2sql-rl RLVR; kashastic SFT+GRPO) with no trustworthy BIRD scores seen (SECONDARY). Same base as ours; adds nothing over our own QLoRA.
- **Other SLM-SQL siblings**: `cycloneboy/SLM-SQL-0.6B` (Qwen3-0.6B, SFT+GRPO, 59.52 EX BIRD dev reported in text, 64-sample), `SLM-SQL-Base-1B` (Llama-3.2-1B) (VERIFIED list; licences unchecked).
- **Gemma 3 / 3n, Phi-4-mini, SmolLM3, Granite 4 micro, Llama 3.2 3B**: NO text-to-SQL benchmark found by search; all general instruct models, no SQL evidence. Licences from memory (NOT verified): Gemma custom terms, Phi-4-mini MIT, SmolLM3 Apache-2.0, Granite Apache-2.0, Llama community licence.
- **PARSQL-3B**: 56.98% BIRD (SECONDARY, snippet), weights not checked.

## 4. Verdict - shortlist for a time-boxed bake-off (half a day, zero-shot, single sample)
Keep Qwen3-4B-Instruct-2507 as the control and as the QLoRA base. Challengers, ranked by chance of helping:
1. **Qwen3.5-4B** Q4_K_M, non-thinking (already planned in 003). Apache 2.0. Only same-size rival.
2. **SLM-SQL-1.5B** (Apache-2.0 on HF) in its native `<think>/<answer>` prompt, greedy, with a token cap. Purpose: measure the true single-sample number and the latency cost; expected well below 63.5% on Postgres. Needs a GGUF conversion or an unverified community quant (check the file hash/source). Do not use SLM-SQL-1.3B (CC-BY-NC-4.0).
3. **Think2SQL-4B** (Qwen3-4B + BIRD reasoning SFT): only if the licence is confirmed Apache-2.0 from the repo; reasoning text will likely blow p95. SQLite-trained.
4. **pip-sql-1.3b** (Apache-2.0, community GGUF): cheap latency probe only; Spider-era model, hard buckets weak (42/28 on hard/extra), small chance on our harder metric questions.
Skip: OmniSQL / Arctic 7B+ (no 4 GB fit), Qwen3-Coder (no small dense), Gemma/Phi/Granite/SmolLM3/Llama 3B (no SQL evidence; run only if time remains).
Licence note: commercial use is clean for Qwen3 / Qwen3.5 (Apache 2.0), SLM-SQL-1.5B and pip-sql (Apache-2.0 on cards); avoid the CC-BY-NC SLM-SQL-1.3B; Gemma/Llama would add custom terms. Switch rule as in 003: paired gain >= +5 points, p95 < 10 s, 4 GB fit, working T4 training path. Expect fine-tuning of the current 4B to matter more than any swap.

## Sources
- https://github.com/CycloneBoy/slm_sql ; https://aclanthology.org/2025.findings-ijcnlp.92/ ; https://arxiv.org/html/2507.22478 ; https://huggingface.co/cycloneboy/SLM-SQL-1.5B ; https://huggingface.co/cycloneboy/SLM-SQL-1.3B
- https://huggingface.co/PipableAI/pip-sql-1.3b ; https://huggingface.co/afrideva/pip-sql-1.3b-GGUF ; https://huggingface.co/QuantFactory/pip-sql-1.3b-GGUF
- https://huggingface.co/anonymous-2321/Think2SQL-4B ; https://arxiv.org/abs/2503.23157 ; https://huggingface.co/Snowflake/Arctic-Text2SQL-R1-7B ; https://huggingface.co/seeklhy/OmniSQL-7B ; https://arxiv.org/pdf/2408.03256
