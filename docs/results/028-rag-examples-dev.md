# 028 - Retrieved few-shot examples on the base Qwen3-4B (dev, 2026-11-22)

MEASURED, dev n=136, base Qwen3-4B-Instruct-2507 Q4_K_M, retrieved tables, no repair, same server flags as entry 023.
Prompt v3 when examples are shown (builder caps examples at 3, so K<=3). Runs through scripts/run_baseline.py
(first four rows) or the new scripts/run_rag_eval.py (validated against run_baseline: 77.2% vs 76.5%, 135/136 items identical).
Dev only; test split NOT spent. No frozen file was changed (freeze_eval.py --check printed OK before these runs).

| Run | Store / selector | K | Accuracy | Net vs no-examples base (pass 1 / pass 2) |
|---|---|---|---|---|
| base, no examples (023) | - | 0 | 67.6% / 69.1% | - |
| base_ex2_dev | train.jsonl / lexical | 2 | 72.8% | +7 (p=0.21) / +5 (p=0.38), noise |
| base_ex3_dev | train.jsonl / lexical | 3 | 76.5% | +12 (p=0.029) / +10 (p=0.064); excluding the 7 dev items with golden twins +13 / +11 (p=0.015 / 0.035) |
| rag_validate_ex3 | train.jsonl / lexical (new runner) | 3 | 77.2% | runner check, not an experiment |
| rag_b1_lexical_ex3 | examples_b1.jsonl / lexical | 3 | 76.5% | +12 (p=0.012) / +10 (p=0.031) |
| rag_b1_hybrid_ex3 | examples_b1.jsonl / hybrid | 3 | 79.4% | +16 (p=0.0015) / +14 (p=0.0043) |

Store comparison (same lexical selector, K=3): clean join-richer store 76.5% vs old store 76.5%, net 0 (9 fixed, 7 broken).
Selector comparison (same new store, K=3): hybrid vs lexical +4 items (5 gained, 1 lost), p=0.22, bootstrap CI [0.0, +6.6]: noise.
By joins in the golden SQL (dev, pass 1): no join 89 items: base 72%, old store 76%, hybrid 84%; 1 join 33: 64% / 82% / 70%;
2+ joins 14: 50% / 64% / 71% (small n, do not over-read).
K-curve: 0 -> 2 -> 3 examples = 68 -> 72.8 -> 76.5%.

## Conclusions
- Retrieved examples are a real, repeatable gain over the base without examples (+10 to +16 net items, significant in both passes
  for the new-store runs). This already meets the 70% v1 target on dev.
- Cleaning the store did not change accuracy by itself; the selector change (hybrid) gave +4 items but is not significant alone.
- Selecting hybrid after seeing dev is a (small) selection effect on dev; confirm on the test split once.
- Failure analysis of the remaining errors: docs/audit/13-rag-failures.md (about 30 of 32 are real model errors; 2 golden defects).

## Not verified
Test-split performance; effect of repair, value hints, a prompt output contract (needs a prompt.py change = re-freeze);
run-to-run noise of the new-store runs (single pass each); K above 3.
