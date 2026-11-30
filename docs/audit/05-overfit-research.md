# H5: Overfitting and forgetting in small text-to-SQL LoRA fine-tuning (web research)

Scope: web research only, no code changes. Budget: about 20 minutes, standard search mode, plus a few targeted page fetches.

Legend for each claim:
- **VERIFIED** = read in the primary source (fetched page or abstract) during this task.
- **SUMMARY** = seen only in a search-result summary or secondary page; treat as unconfirmed.

Important caveat: the search tool and fetch tool only returned abstracts or partial text for several papers. Where a number is not in a source we read, it is marked as not found rather than filled in.

## 1. Techniques, ranked by expected benefit for our setup (cost in brackets)

| Rank | Technique | Claim | Source | Status |
|---|---|---|---|---|
| 1 | Lower LR and shorter training (1-2 epochs) | Forgetting grows with LR and training length. LoRA is "highly sensitive" to learning rate, target modules and scaling factor. [cost: free, one extra run] | https://arxiv.org/abs/2405.09673 (Biderman et al., "LoRA Learns Less and Forgets Less") | Sensitivity claim: SUMMARY (liner.com summary). Abstract read: VERIFIED that LoRA forgets less than full FT and that LoRA mitigates forgetting more than weight decay and dropout. The specific LR values are NOT FOUND in what we read. |
| 2 | Track forgetting directly: held-out general benchmark plus checkpoint eval | Evaluate checkpoints every N steps on (a) template-held-out SQL execution accuracy and (b) a small general-capability set (MMLU subset or instruction-following set). Stop at the best combined score, not the lowest training loss. [cost: GPU time for eval] | No single source found that prescribes this. Practitioner write-ups mention checking an MMLU subset after fine-tuning (SUMMARY, sabrresearch / readytensor blog posts). | SUMMARY only. Our own plan already implies this. |
| 3 | Early stopping on a template-HELD-OUT validation set or on execution accuracy | Early stopping on held-out execution accuracy, not on loss. Our current val shares templates with train, so val loss will look optimistic. [cost: low, but needs a template-held-out val split] | Standard practice; no verified paper located for SQL specifically. | NOT VERIFIED. Reasoning from our own setup. |
| 4 | Data diversity: dedupe, cap rows per template, more distinct SQL | Small template-generated data tends to be memorized. Cap per template and dedupe near-duplicates. [cost: data generation time] | OmniSQL (below) uses 2.5M synthetic examples; the scale gap is the point. No verified ablation found. | Principle: NOT VERIFIED as an ablation. |
| 5 | Rejection-sampling / self-distillation replay (train on the base model's own correct outputs, verified by execution) | Keeping the training targets close to the base model's own distribution reduces forgetting. SDFT (Yang et al., 2024) rewrites task responses with the seed model and filters for correctness, and reports reduced forgetting on Llama-2-chat with LoRA and full FT. | https://arxiv.org/abs/2402.13669 (SDFT) | SDFT claim: SUMMARY (themoonlight / liner summaries). Not fetched. Note: SDFT's filter keeps the original answer when the rewrite is wrong, which is not the same as rejection sampling. The "self-generated replay prevents forgetting" result (arXiv 2605.26097) is on a 2M-parameter toy model, so it does not transfer to a 4B model. |
| 6 | Adapter weight scaling / interpolation (0.3-0.7) | Scaling the LoRA update by gamma before merging (theta = theta_base + gamma * delta) trades task accuracy for retention. The WiSE-FT idea is well known. WikiBigEdit LoRA-merge found alpha 0.75 toward base was more stable than 0.5. | Concept: WiSE-FT (computer vision). MemSFT (https://arxiv.org/pdf/2607.25614) scales LoRA with gamma 0.2-0.4 and shows retention gains with a first-column drop. WikiBigEdit (https://arxiv.org/pdf/2503.05683) reports alpha 0.5 vs 0.75. | SUMMARY for both LLM results. The 0.3-0.7 range is our own guess, not a finding. Cheap to test at eval time (no retraining). |
| 7 | LoRA rank / alpha | Rank has a weak effect on forgetting relative to LR; full FT learns perturbations of rank 10-100x larger than typical LoRA. Keep r=16 unless it underfits. | https://arxiv.org/abs/2405.09673 | VERIFIED (abstract: 10-100x rank claim). Exact rank-vs-forgetting curve: NOT FOUND. |
| 8 | lora_dropout | Biderman et al. say LoRA mitigates forgetting more than dropout and weight decay, which means dropout is a weak lever here. Typical values 0.05-0.1. | https://arxiv.org/abs/2405.09673 | Comparative claim VERIFIED (abstract). Dropout value: NOT FOUND. |
| 9 | Target modules | Biderman et al. report sensitivity to target modules. OmniSQL uses q/k/v only for its LoRA (r=256, alpha=512). Our default probably covers all linear layers. Attention-only is cheaper and forgets less, but is untested for us. | https://arxiv.org/html/2503.02240v2 (OmniSQL, VERIFIED for the q/k/v choice) | Trade-off direction: SUMMARY. |
| 10 | Weight decay | OmniSQL uses 0.1 (VERIFIED). Biderman et al. say weight decay forgets more than LoRA alone. | https://arxiv.org/html/2503.02240v2 | Weight decay value: VERIFIED for OmniSQL only. Effect size on forgetting: NOT FOUND. |
| 11 | NEFTune noise | Adds noise to embeddings during training; reported big gains on AlpacaEval for chat-style instruction tuning (29.8 to 64.7 on LLaMA-2-7B with Alpaca). Alpha values tested reportedly 5, 10, 15. | https://arxiv.org/abs/2310.05914 (ICLR 2024) | Method and headline gains: VERIFIED from abstract. Alpha=5 result, formula, and whether it helps SQL (a narrow, exact-output task): NOT FOUND, NOT VERIFIED. Expect little or no benefit for exact-match SQL; low cost to test. |
| 12 | Loss only on the answer | Standard practice; we already do this. | Our CLAUDE.md. | Not a research claim. |

Ranking reasoning: the cheapest high-value levers are LR and epochs (rank 1), then checkpoint selection on a template-held-out, general-skill-aware score (ranks 2-3). Data diversity (4) is the largest structural fix but costs data-generation time. Replay (5) and interpolation (6) are the strongest anti-forgetting tools but need more work. NEFTune, dropout, weight decay and target modules are small or unverified effects for this task.

## 2. Published text-to-SQL recipes for small models

1. **OmniSQL** (arXiv 2503.02240, https://arxiv.org/html/2503.02240v2), VERIFIED from the paper HTML:
   - Base: Qwen2.5-Coder-7B/14B/32B-Instruct. Full fine-tuning for 7B and 14B, LoRA for 32B.
   - Peak LR: 2e-5 (7B), 4e-6 (14B), 2e-4 (32B). AdamW, beta (0.9, 0.95), warmup 5%, cosine decay to 10% of peak.
   - Batch 512, 2 epochs, context 8192, weight decay 0.1, grad clip 1.0.
   - LoRA (32B): r=256, alpha=512, on q/k/v projections.
   - Data: SynSQL-2.5M (2,544,390 samples) plus Spider and BIRD. The exact SFT count was NOT stated in the text we read.
   - Note: their LR is 2e-4 only for the 32B LoRA run with r=256. Our r=16 at 2e-4 is a different regime.

2. **SQL-R1** (NeurIPS 2025, arXiv 2504.08600, https://arxiv.org/abs/2504.08600): RL (not SFT) with execution-based rewards. Reported 88.6% Spider and 67.1% BIRD (v5). Hyperparameters and SFT data sizes: NOT FOUND (search summary only, not fetched). Relevance: its execution reward is the same signal we would use for rejection sampling.

3. **Arctic-Text2SQL-R1** (arXiv 2505.20315, https://arxiv.org/abs/2505.20315): Qwen2.5-Coder base models, GRPO RL with execution correctness plus syntax reward. Temperature 0.8, 16 rollouts, update batch 128, KL 0.001, clip 0.2 (SUMMARY, from search snippet). LR and epochs: NOT FOUND in what we read. Relevance: a published example of RL on execution reward, not SFT.

Also seen but not fetched (SUMMARY only, low confidence): a Qwen2.5-1.5B QLoRA blog that uses LR 2e-4, r=16, alpha=32, and a T5-small LoRA study using LR 5e-4 for 3 epochs. These are blog-level evidence, not validated optima.

## 3. Honest gaps

- No source we read gives a validated LR/epoch sweep for a small text-to-SQL model with template-generated data.
- No verified ablation of NEFTune, dropout or weight decay on forgetting of exact-output tasks.
- The only verified SFT recipe with LoRA numbers is OmniSQL-32B (r=256), which is far larger than ours.
- Our 3,066-row, template-generated, template-shared-val setup is not represented in any source we found. Its overfitting risk is likely higher than in the published recipes.

## 4. Ranked shortlist: 5 changes to try first for our setup

Our setup: LR 2e-4, r=16, 2 epochs, 3,066 rows, validation shares templates with train.

1. **Make validation template-held-out** and select the checkpoint on execution accuracy on that split. This is the cheapest fix and makes all later comparisons honest. (Cost: split change plus eval time.)
2. **Lower LR to 1e-4 and keep 1 epoch** as a paired run, and evaluate checkpoints every N steps (about every 1/4 epoch). If accuracy holds, the lower setting is safer. (Cost: 1-2 training runs.)
3. **Add a general-capability check** (small MMLU or instruction-following subset) to every checkpoint eval, so forgetting is measured, not assumed. (Cost: small eval time.)
4. **Test adapter scaling at merge time** (gamma 0.5 and 0.7, no retraining). Pick the value that keeps the best combined score. (Cost: minutes per value.)
5. **Cap rows per template and dedupe near-duplicates** before retraining, then consider execution-verified base-model outputs as a replay share (rejection sampling) if forgetting shows up in the general-capability check. (Cost: data-generation time; replay is the bigger change.)

NEFTune, lora_dropout changes and target-module changes are deferred: effects are unverified for this task, so test only after items 1-4.
