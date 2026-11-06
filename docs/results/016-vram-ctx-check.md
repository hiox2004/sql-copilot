# 016 - VRAM check: Qwen3-4B-Instruct-2507 Q4_K_M at -c 4096 vs -c 8192 (2026-11-07)

Setup: RTX 3050 Laptop, 4096 MiB total (34 MiB used with no server), llama.cpp b12175, `-ngl 99`, one
server at a time. Peak VRAM sampled with nvidia-smi every 0.5 s during the run. 15 first dev items
(`run_baseline.py --split dev --limit 15`, prompt v2, no repair, no retries). MEASURED.

| ctx | mode | avg prompt tokens | idle MiB | peak MiB | headroom MiB | exec acc (n=15) | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| 4096 | all 36 tables | 3487 | 3156 | 3162 | ~934 | 93.3% | 3.70 | 5.69 |
| 4096 | retrieved | 1337 | 3156 | 3165 | ~931 | 93.3% | 4.21 | 6.42 |
| 8192 | all 36 tables | 3487 | 3735 | 3741 | ~355 | 93.3% | 3.69 | 5.83 |

Findings
- The change from 8192 to 4096 frees about 580 MiB. The largest prompt we build (all 36 tables, ~3.5k tokens)
  plus the answer fits in 4096 with no truncation or error.
- Headroom: ~930 MiB at 4096 vs ~355 MiB at 8192. 8192 works but is tight; 4096 is the default now
  (`CTX=8192 bash scripts/start_llama.sh` restores the old value).
- Accuracy and latency are the same at both context sizes on these 15 items (same prompts).
- Retrieved mode was NOT faster here (p50 4.21 s vs 3.70 s). Hypothesis (unverified): llama.cpp reuses the
  cached prompt prefix when every request has the same long all-tables context, but retrieval changes the
  context per question so each prompt is processed in full. Worth testing before assuming retrieval saves time.

Caveats
- n=15 easy-leaning items: this is a memory/latency check, not an accuracy estimate (dev accuracy is ~63%).
- Longer outputs (repair retries, examples, value hints add ~200+ tokens) were not stress-tested at 4096.
- A first attempt at the 8192 comparison was discarded: `pkill` does not exist in this shell, so two servers
  were bound to port 8080 at once and the numbers were meaningless. Stop servers with
  `taskkill //IM llama-server.exe //F`.
