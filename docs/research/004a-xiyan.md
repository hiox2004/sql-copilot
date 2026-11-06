# 004a - XiYanSQL-QwenCoder-3B as a bake-off candidate (research, 2026-11-07)

Legend: **VERIFIED** = primary page fetched this session (HF card / GitHub / arXiv abstract); **SECONDARY** = search snippet or mirror; **NOT FOUND**.

## 1. Checkpoints and benchmarks
VERIFIED (https://huggingface.co/XGenerationLab/XiYanSQL-QwenCoder-3B-2504 and ...-3B-2502): two 3B checkpoints, **2502** and **2504** (2504 fine-tuned from 2502 per model tree; card says 2504 adds GRPO, no thinking). Family also has 7B, 14B, 32B (2412/2502/2504). **No 1.5B exists.** BF16 safetensors, "3B"; the 3B-2502 repo is 6.81 GB. Exact param count (3.09B) is the Qwen2.5-3B number and was NOT read on the XiYan card.
Self-reported execution accuracy (EX), from the cards (no voting/ensemble stated, decoding temp 0.1 top_p 0.8 in examples; whether greedy was used for the table is NOT FOUND):

| ckpt | BIRD dev M-Schema / DDL | Spider TEST M-Schema / DDL | "DW" PostgreSQL / MySQL (M-Schema) |
|---|---|---|---|
| 3B-2502 | 54.11 / 53.19 (3B card) ; 53.52 / 52.54 (3B-2504 card table) | 82.69 / 78.85 (3B card) ; 83.34 / 79.10 (2504 table) | 34.75 / 35.62 |
| 3B-2504 | 55.08 / 52.09 | 84.10 / 80.57 | 36.65 / 37.63 |
| 7B-2504 | 62.13 / 57.43 | 85.97 / 82.48 | 42.08 / 44.67 |
| 14B-2504 | 65.32 / 60.17 | 86.82 / 83.75 | 40.52 / 44.60 |

(The 2502 numbers differ between the 2502 card and the 2504 comparison table; cause NOT FOUND.)
**The claim "82.7% Spider / 65.3% BIRD" is a mix-up:** 82.69 is 3B-2502 Spider TEST (M-Schema); 65.32 is 14B-2504 BIRD dev. The 3B-2504 BIRD dev is 55.1 (52.1 with DDL). Spider is test, not dev. "Multi-dialect" is only a card statement (SQLite/PostgreSQL/MySQL). "Best-in-class join reasoning" is NOT FOUND in any source.

## 2. License
- XiYan 3B-2504 card, 3B-2502 card, mradermacher GGUF: label **apache-2.0** (VERIFIED as label; 3B-2502 repo contains a LICENSE file, text not read).
- Base: Qwen2.5-Coder-3B-Instruct is labelled **qwen-research** on HF (VERIFIED, https://huggingface.co/Qwen/Qwen2.5-Coder-3B-Instruct); the Qwen2.5-3B LICENSE (https://huggingface.co/Qwen/Qwen2.5-3B/blob/main/LICENSE) is the Qwen RESEARCH license: use limited to "research or evaluation purposes only", commercial needs a separate license from Alibaba, "Built with Qwen" attribution on derived models, termination on breach (VERIFIED).
- Exact base of XiYan-3B is not named on the cards I read (NOT VERIFIED; name and arch qwen2 imply Qwen2.5-Coder-3B(-Instruct), whose 3B license is the research one). So the Apache label is legally doubtful: a derivative of research-licensed weights probably cannot be relicensed more freely. Consequence: fine for learning/portfolio evaluation; **risky for any later commercial use** without Alibaba's permission or a lawyer's read.
- Compare (VERIFIED labels): Qwen2.5-Coder-1.5B-Instruct apache-2.0 (1.54B); Qwen2.5-Coder-7B-Instruct apache-2.0 (7.61B). XiYan-7B/14B/32B licenses not read (likely Apache, bases are Apache; unverified). Qwen3-4B-2507 (current) is Apache 2.0 per 003.

## 3. Prompt format
VERIFIED: official template is Chinese text with `{dialect}`, `{question}`, `{db_schema}`, `{evidence}`, ending with an open ```sql fence; output expected is a SQL block. Cards "recommend M-Schema" for schema; DDL "acceptable but may affect performance". Measured cost of that deviation (same cards): about -1 to -5 points BIRD dev and -3 to -5 Spider test (3B-2504: 55.1 -> 52.1; 84.1 -> 80.6). Free-form/JSON-out, tables_used, assumptions: NOT FOUND (authors say nothing; no discussions exist on the 2504 repo). M-Schema exact layout could not be read as text (README shows only an image; look at m_schema.py in https://github.com/XGenerationLab/M-Schema). Implication: our JSON contract and v2 prompt would be off-distribution; a bare-SQL variant (`{evidence}` slot = our metric/date hints) in the trained template would be the fair zero-shot test, then QLoRA teaches our JSON. Our builder would need an M-Schema renderer plus a second template version (shared with training, per CLAUDE.md).

## 4. GGUF / llama.cpp
VERIFIED: community static quants https://huggingface.co/mradermacher/XiYanSQL-QwenCoder-3B-2504-GGUF (Apache label): **Q4_K_M 1.93 GB file** (table says 2.0), Q4_K_S 1.83, Q5_K_M 2.22, Q6_K 2.54, Q8_0 3.29, f16 6.18. No official GGUF (GitHub lists HF/ModelScope only). So "~2.5 GB at Q4_K_M" is wrong for the file; 2.0 GB + KV cache is plausible. Qwen2 architecture, so llama.cpp support is expected; loading not tested by me. Smaller than Qwen3-4B Q4 (~2.5 GB), so faster and more VRAM headroom.

## 5. PostgreSQL evidence
Only the card's "DW PostgreSQL" column (3B-2504: 36.65%; GPT-4.1 54.29% on the same column). "DW" benchmark is not defined on the cards (probably an internal/data-warehouse set; NOT VERIFIED). Low absolute number, vs 55 BIRD, suggests PG is harder or the set is harder; not comparable to our 63.5%. Nothing on date functions, pinned dates or enums: NOT FOUND.

## 6. Fine-tuning
Authors state the models can be "a stronger starting point for fine-tuning" (GitHub, VERIFIED) but give no recipe; no LoRA hyperparameters or forgetting analysis found. Engineering inference (not sourced): 3B in 4-bit QLoRA fits a T4 easily; qwen2 arch has no kernel issues (unlike Qwen3.5). 1.2k rows with our own template will mostly overwrite the output format (desired); forgetting risk is lowest if training uses the XiYan template + M-Schema, higher if switched to JSON. Test empirically.

## 7. Verdict
Credible as a **cheap, optional, time-boxed** challenger, not a likely winner: the 3B-2504 self-reports BIRD dev 55.1 vs the 7B 62.1; no evidence it beats a 4B generalist on our schema, and the benchmark claim in the write-up is wrong. Main blockers: (a) licence ambiguity inherited from the research-licensed 3B base, (b) off-distribution prompt/JSON contract, (c) Chinese-template, M-Schema plumbing cost. Positives: 1.93 GB Q4_K_M, fast, clean qwen2 training path. If run: 2 passes on dev n=96, (i) XiYan template + M-Schema + bare SQL, (ii) our v2 prompt; compare with scripts/compare_runs.py. Switch only if the 003 criteria hold AND licence is acceptable. The 7B-2504 (62.1 BIRD, Apache base) is stronger but ~4.4 GB Q4 does not fit 4 GB VRAM.

## Sources
- https://huggingface.co/XGenerationLab/XiYanSQL-QwenCoder-3B-2504
- https://huggingface.co/XGenerationLab/XiYanSQL-QwenCoder-3B-2502
- https://github.com/XGenerationLab/XiYanSQL-QwenCoder
- https://github.com/XGenerationLab/M-Schema
- https://arxiv.org/abs/2411.08599 (XiYan-SQL ensemble framework; abstract only, no single-model numbers)
- https://huggingface.co/mradermacher/XiYanSQL-QwenCoder-3B-2504-GGUF
- https://huggingface.co/Qwen/Qwen2.5-Coder-3B-Instruct, .../Qwen2.5-3B/blob/main/LICENSE, .../Qwen2.5-Coder-1.5B-Instruct, .../Qwen2.5-Coder-7B-Instruct
