# 023 - Pre-fine-tune baselines, both models (2026-11-07)

MEASURED with `scripts/run_model_matrix.py` on the frozen eval (eval/FROZEN.json, 214 golden items; dev n=136,
test n=78 NOT spent). Retrieved context, prompt v2, no repair, no examples, default temperature, ctx 4096, one
server at a time, git commit bf4faca (code files clean). Raw: eval/results/matrix_*.json, summary
eval/results/matrix_summary_20261107-100900.md.

| model | run | accuracy % | executes % | JSON failure % | p50 s | p95 s | peak VRAM MiB |
|---|---|---|---|---|---|---|---|
| Qwen3-4B-Instruct-2507 Q4_K_M | dev1 | 67.6 | 87.5 | 0.0 | 7.0 | 14.1 | 3411 |
| Qwen3-4B-Instruct-2507 Q4_K_M | dev2 | 69.1 | 88.2 | 0.0 | 5.4 | 8.2 | 3223 |
| Qwen2.5-Coder-1.5B-Instruct Q4_K_M | dev1 | 36.8 | 68.4 | 0.7 | 1.8 | 3.0 | 1307 |
| Qwen2.5-Coder-1.5B-Instruct Q4_K_M | dev2 | 36.8 | 68.4 | 0.7 | 1.6 | 2.8 | 1307 |

Noise floor: 4B run-to-run +1.5 pts (2 items, 0 vs 2 discordant, McNemar p=0.5, verdict noise); 1.5B identical
(0 flips). With 0 losses, 6 net wins are the first p<0.05 result on dev n=136.

4B vs 1.5B (dev2 vs dev2): 69.1% vs 36.8%, -32.4 pts, 48 items only the 4B gets right vs 4 only the 1.5B,
McNemar p<0.0001, bootstrap 95% CI [-41.2, -23.5] pts.

Failure classes (n=136, 4B dev2 / 1.5B): correct 94 / 50; wrong_rows 26 / 43; invented_column 8 / 36;
guard/EXPLAIN reject 8 / 6; JSON failure 0 / 1.

Reading
- This is the zero-shot, base-model gap. It says nothing about the tuned gap (see 022 runbook): the 1.5B has
  far more headroom (36 invented columns, the class a schema-specific fine-tune should fix most directly).
- The 4B p95 of 14.1 s in dev1 vs 8.2 s in dev2 is a latency spread between two identical runs (cause not
  investigated; the first run may include cold-cache effects). Judge latency on repeated runs, not one.
- Fine-tune success criteria, to be applied with scripts/compare_runs.py on identical code hashes: dev
  accuracy gain beyond the noise floor (about 6 net items), wrong_rows and invented_column down, JSON valid
  ~100%, p95 < 10 s, peak VRAM within budget, val_paraphrase gap small.
- The test split is untouched. Spend it once, for the chosen model and its base, at the end.
