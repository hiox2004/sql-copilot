# 026 - First fine-tune (arm A1, Qwen3-4B, Q4_K_M) on the frozen dev split (2026-11-11)

MEASURED with `scripts/run_model_matrix.py --model "A1-q4km=models/A1_qwen3-4b_lr0.0002_r16_e2/model-Q4_K_M.gguf" --only "A1-q4km"`
(dev only, test NOT spent). `freeze_eval.py --check` printed OK before the run, so the code hashes match the
base baselines of entry 023. Same prompt v2, retrieved mode, no repair, same server settings for both models.

Training: arm A1, 3066 train rows, QLoRA r=16, lr 2e-4, 2 epochs, 384 steps. Val loss 0.0097 (epoch 1) -> 0.0049
(epoch 2); val_paraphrase loss 0.0111 (gap +0.0062). The run was resumed from checkpoint-300 after a Colab
disconnect (resume worked). Merged fp16 -> GGUF f16 -> Q4_K_M (2.4 GB) with llama.cpp b12175.

## Result (dev n=136)
| | Base Qwen3-4B (023) | A1 tuned Q4_K_M |
|---|---|---|
| pass 1 accuracy | 67.6% (92) | 51.5% (70) |
| pass 2 accuracy | 69.1% (94) | 51.5% (70) |
| wrong rows (pass 1) | 27 | 55 |
| invented column | 8 | 11 |
| guard reject | 9 | 0 |
| JSON valid | 100% | 100% |
| latency p50 / p95 | 7.0 / 14.1 s | 2.5 / 5.0 s |

Paired, pass 1: 38 items lost, 16 gained, net -22, exact McNemar p=0.0038, bootstrap 95% CI [-26.5, -5.9] pts.
Paired, pass 2: 40 lost, 16 gained, net -24, p=0.0018, CI [-27.9, -7.4]. Verdict both times: base better.
Losses are spread over difficulty (easy 2, medium 24, hard 12 in pass 1).

## What it means
- The fine-tune learned the output format (no guard rejects, shorter and faster answers) but is WORSE on held-out
  templates: wrong rows roughly doubled. The v1 target (>= 70%) is not met and the tuned model is below the base.
- Inspected 5 flipped items (anecdotal): the tuned model writes in the training generator's style (aliases n/p/c/g,
  ORDER BY n DESC, IS NOT NULL filters) and applies it where the question needs different semantics
  (COUNT(*) vs COUNT(DISTINCT org_id); a nonsense join organizations g ON p.id = g.id).
- HYPOTHESIS, NOT VERIFIED: overfit to training templates (dev templates are held out by design; val loss rows share
  templates with training).

## Not yet ruled out
1. Quantization loss: evaluate the Q8_0 GGUF (on Drive) on the same dev split.
2. Train/serve context shift (training: gold tables + distractors; serving: retrieval). Unmeasured.
3. Too many epochs / too high lr: checkpoints at step 50/100/150 and epoch 1 are on Drive.
4. Arm design: A2 and A3 are built but not trained.

Next: Q8_0 dev run, then decide between A2/A3 and an earlier checkpoint. Test split stays unspent.
Raw results: eval/results/matrix_A1-q4km_dev1.json, matrix_A1-q4km_dev2.json, matrix_summary_20261111-145825.md.

## Correction (2026-11-11, added after the config audit; MEASURED)
The statement above that validation rows share templates with training is WRONG for val.jsonl: it has 0 of 71 templates
and 0 of 357 SQL in common with train.jsonl (only val_paraphrase.jsonl shares templates). So the low val loss (0.0049)
was reached on unseen templates of OUR generator. The dev gap is therefore generator style versus the style and join
share of the hand-written golden items, not "unseen templates". See entry 027.
