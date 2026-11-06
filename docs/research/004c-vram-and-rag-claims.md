# 004c - Checking the VRAM / RAG / GBNF claims against our laptop and repo

Date: 2026-11-07. Labels: MEASURED (run here), COMPUTED (formula shown), SECONDARY (source), NOT VERIFIED.

## 1. This laptop (MEASURED, nvidia-smi)
RTX 3050 laptop GPU, driver 580.97, CUDA 13.0, WDDM. Memory: 0 MiB used / 4096 MiB total (idle; brave and FxSound listed as C+G processes but with no dedicated memory counted). So claim (b)'s "3.4 GB usable" is not what we see now: all 4096 MiB are free when nothing else runs. Earlier doc 003 measured 3.77 of 4.1 GB in use with Qwen3-4B Q4_K_M, `-c 8192`, f16 KV, server up (MEASURED then, ~300 MB headroom). llama-server was not running (curl to :8080 returned nothing), so no /props.

## 2. KV cache (COMPUTED)
Formula: bytes = 2 * layers * kv_heads * head_dim * ctx * bytes_per_elem. f16 = 2 B/elem; q8_0 = 34/32 B/elem (x0.53125 of f16). MB = 10^6 bytes.
Architecture (SECONDARY, HF config.json fetched today; head_dim = hidden/heads = 128 where not listed):

| Model | layers | KV heads | head_dim | f16 bytes/token |
|---|---|---|---|---|
| Qwen2.5-Coder-3B | 36 | 2 | 128 | 36,864 |
| Qwen2.5-Coder-1.5B | 28 | 2 | 128 | 28,672 |
| Qwen3-4B-Instruct-2507 | 36 | 8 | 128 | 147,456 |

| Model, KV type | ctx 1,500 | ctx 4,000 | ctx 8,000 |
|---|---|---|---|
| 3B f16 | 55 MB | 147 MB | 295 MB |
| 3B q8_0 | 29 MB | 78 MB | 157 MB |
| 1.5B f16 | 43 MB | 115 MB | 229 MB |
| 1.5B q8_0 | 23 MB | 61 MB | 122 MB |
| 4B f16 | 221 MB | 590 MB | 1,180 MB |
| 4B q8_0 | 117 MB | 313 MB | 627 MB |

Claim (a) is wrong in magnitude for a 3B. 1.0-1.5k tokens is 37-55 MB (f16), not 300-400 MB (about 7x too high). The "3-5k swells by 1.2 GB" is also wrong: 3B at 3-5k tokens is 110-184 MB. 1.2 GB only appears for our 4B at 8k ctx (1.18 GB), which matches the 3.77 GB total measured in 003 (2.5 GB weights + 1.2 GB KV). Cause: GQA (2 KV heads on the 3B vs 16 query heads). The real lever on our 4B is `-c`, not RAG: KV depends on the context size you allocate (`-c 8192`), not on the prompt actually used.
Caveat: q8_0 KV in llama.cpp needs flash attention enabled (SECONDARY, from memory of llama.cpp docs; NOT VERIFIED for build b12175).

## 3. Our actual prompt size
Built with the repo's `render_context` + `build_messages` (prompt v2), 174 golden questions, scratch script outside repo.
- All 36 tables: 14,343 chars. MEASURED server token count from earlier runs: ~3,490-3,499 prompt tokens (eval/results v1/v2 files), so ~4.1 chars/token.
- Retrieved (select_tables, BM25 k=3 + FK walk, limit 6): mean 5,046 chars (min 3,861, max 6,278), mean 5.6 tables. Token count COMPUTED at 4.1 chars/token: ~1,230 (range ~940-1,530). No tokenizer is installed in .venv (no transformers/tokenizers/tiktoken), so this is an estimate. Oracle-tables run measured 1,040 tokens (v1, eval/results/baseline_oracle_v1.json).
What the pasted write-up gets wrong about our state: we already do retrieval (BM25 + FK walk, recall@6 0.964, doc 005); it is wired for schemas > 8 tables. The ~1,000-1,500 token figure is about right for retrieved mode, but the baseline numbers in docs/results (3.5k prompt, p95 9.3 s) were measured with all tables. "Without RAG 3-5k tokens" is also correct only for those runs. Business rules and metrics are in every prompt, so the floor is ~900 tokens even with perfect retrieval. Claim (e) is rhetoric: retrieval raised nothing measurable alone (doc 001: oracle tables 54% vs 52% all; weak model). The model still needs the business rules, joins and date logic.

## 4. Embedding model on GPU (claim c)
grep of src/ and scripts/ for embed / sentence_transformers / cuda: no hits. Retrieval is pure-Python BM25 (`retrieval/bm25.py`), so (c) does not apply today. If dense retrieval is added: run bge-small-en-v1.5 on CPU. COMPUTED: ~33M params = ~66 MB f16 / ~130 MB f32 if on GPU (small, but it adds a CUDA context of a second process, a few hundred MB, NOT VERIFIED, which is what matters with 300 MB headroom). Embedding 36 table docs once plus one short question per request is trivial on CPU (tens of ms, NOT MEASURED). So CPU, keep VRAM for the generator.

## 5. Grammar / constrained decoding speed (claim d)
- SECONDARY: DOMINO paper (arXiv 2403.06988) measured llama.cpp grammar decoding at ~0.79-0.86x of unconstrained throughput (Mistral 7B, Llama 13B, 2024 build). llguidance backend (optional, needs a Rust build) claims ~50 us mask time per token on a 128k vocab (project docs, not benchmarked here).
- SECONDARY: no measured Qwen3-4B Q4_K_M on RTX 3050 laptop found. Estimated pages (willitrunai: ~14-15 tok/s for 1B models on 3050 Ti) are model-based, not measured, and look too pessimistic. GigaGPU: 9.7 tok/s for a 7B 4-bit on a 3050.
- Claim (d) "60+ tok/s with a GBNF mask on 4 GB" is NOT VERIFIED and likely wrong for a 4B (a grammar only slows decoding, never speeds it up). A ~1.5B Q4 might reach 60+ tok/s unconstrained on a 3050 (NOT VERIFIED).
- What our baseline implies (MEASURED, docs 003/004): Qwen3-4B, ~3.5k prompt, JSON answer of maybe 60-150 tokens: p50 6.6-6.9 s, p95 8.9-9.3 s. 1.5B: p50 3.2 s, p95 4.2 s. Per-token speed cannot be separated from prompt processing without server timings (the result files do not keep them). Doc 003 says a single repair retry costs ~7 s, i.e. prefill of 3.5k tokens plus decode dominate. If prompt eval is ~600-1000 tok/s, retrieval (3.5k -> 1.2k tokens) should cut a couple of seconds (COMPUTED guess, NOT MEASURED). Real measurement: `llama-bench` on the GGUF, or the `--constrained-json` on/off comparison described in doc 014 (not yet run).

## 6. Recommended 4 GB memory budget (weights MEASURED from file sizes; others COMPUTED/ESTIMATED)
Compute buffer and CUDA context are NOT MEASURED; the 003 total (3.77) minus weights (2.50 GB file) minus KV (1.18-1.21) leaves only ~0.1 GB, so units in that note are inconsistent (GB vs GiB) or buffers are small. Treat ~0.3-0.5 GB for compute buffer + CUDA context as a conservative planning figure (ESTIMATE).

| Model (Q4_K_M) | Weights | KV q8_0 @ ctx 4096 | KV f16 @ ctx 8192 | Compute buf + CUDA ctx (est.) | Total, ctx 4096 q8_0 | Headroom of 4096 MiB |
|---|---|---|---|---|---|---|
| Qwen3-4B-2507 | 2.50 GB (MEASURED file) | 0.32 GB | 1.21 GB | ~0.4 | ~3.2 GB (~3.05 GiB) | ~1.0 GiB |
| 3B (Qwen2.5-Coder-3B, ~2.0 GB file, SECONDARY) | ~2.0 | 0.08 | 0.30 | ~0.4 | ~2.5 | ~1.6 GiB |
| 1.5B (MEASURED file) | 1.12 | 0.06 | 0.23 | ~0.3 | ~1.5 | ~2.6 GiB |

Current setting (4B, `-c 8192`, f16 KV) is ~3.7 GB + buffers, headroom ~300 MB (MEASURED in 003). Recommendation: with retrieval the prompt is ~1.2k tokens (plus examples budget and ~300 output), so `-c 4096` is enough and halves KV (f16 4B 0.59 GB); keep `-c 8192` only for all-tables mode. Test q8_0 KV for accuracy before adopting; it saves another ~0.28 GB at 4096 ctx.

## Verdict by claim
(a) Wrong in magnitude (GQA). (b) Plausible shape but the 3.4 GB usable and 2.6 GB total are not our numbers; we are on a 4B at ~3.7 GB. (c) Not applicable; use CPU if added. (d) NOT VERIFIED; grammars cost ~15-20% throughput in the one benchmark found. (e) Overstated; we already retrieve and the gain is in prompt size/latency, not reasoning.
