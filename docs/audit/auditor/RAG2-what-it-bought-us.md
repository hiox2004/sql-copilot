# RAG2: what retrieval bought us (from our own measured results)

Read-only summary. Every number is copied from the file named beside it. Dev split (n=136) unless the row says otherwise.
MEASURED = counted or run and written in a file. ESTIMATE = a guess written in a file.

## 1. What each setup scored

| Setup | Dev accuracy | n | What changed | Label | Source |
|---|---|---|---|---|---|
| Table retrieval recall@6 (BM25 + FK walk), no model | recall@6 0.964; 139/150 have all tables in top 6 | 150 | Measured the table selector only; 11 misses not yet classified | MEASURED | docs/results/005-retrieval-recall.md |
| Base Qwen3-4B, retrieved tables, no examples (control) | 67.6% / 69.1% (two passes) | 136 | Reference point for every RAG row | MEASURED | docs/results/028-rag-examples-dev.md (row "base, no examples (023)") |
| Qwen2.5-Coder-1.5B v1, all tables vs oracle tables | 52% vs 54% | 50 | Perfect table choice added 2 points (= 1 question) | MEASURED | CLAUDE.md, "First baseline" |
| A1 fine-tune, oracle vs retrieved tables | 52.2% vs 51.5% | 136 | Perfect tables did not help the tuned model | MEASURED | docs/results/027-a1-diagnosis.md |
| Base + 2 examples (lexical, train.jsonl) | 72.8% | 136 | net +7 (p=0.21) / +5 (p=0.38): noise | MEASURED | docs/results/028-rag-examples-dev.md |
| Base + 3 examples (lexical, train.jsonl) | 76.5% | 136 | net +12 (p=0.029) / +10 (p=0.064) | MEASURED | docs/results/028-rag-examples-dev.md |
| Base + 3 examples, cleaned store (lexical) | 76.5% | 136 | net 0 vs old store (9 fixed, 7 broken) | MEASURED | docs/results/028-rag-examples-dev.md |
| Base + 3 examples, cleaned store, hybrid selector | 79.4% | 136 | net +16 (p=0.0015) / +14 (p=0.0043) vs no examples; +4 vs lexical, p=0.22 | MEASURED | docs/results/028-rag-examples-dev.md |
| Same hybrid run + 3 extra samples (self-consistency) | 79.4% greedy; 89.9% on the 109 unanimous answers (80.2% of items) | 136 | A trust flag, not an accuracy gain; majority vote 110 vs 108, p=0.5 | MEASURED | docs/results/029-self-consistency-dev.md |
| Selector proxy, offline (table cover at K=3) | lexical 65.4%, hybrid 80.9% (train.jsonl) | 136 | Proxy only, not model accuracy | MEASURED (offline proxy) | docs/audit/12-example-selectors.md |
| Manual probes, live API, 3 examples | 1 pass, 2 partial, 8 fail of 11 | 11 | Deliberately harder than dev; one run; reference SQL written by the builder | MEASURED | docs/audit/manual/001-manual-cases.md |
| Clean-store gain after fixing the 7 breaks | "net gain grows from +12 toward about +19" | 136 | Expected, not run | ESTIMATE (GUESS) | docs/audit/13-rag-failures.md, section 5 |

## 2. K curve for examples (dev, base Qwen3-4B, lexical store train.jsonl, no repair)

| K | Accuracy | Net vs K=0 (pass 1 / pass 2) | Source |
|---|---|---|---|
| 0 | 67.6% / 69.1% | - | docs/results/028-rag-examples-dev.md |
| 2 | 72.8% | +7 (p=0.21) / +5 (p=0.38) | docs/results/028-rag-examples-dev.md |
| 3 | 76.5% | +12 (p=0.029) / +10 (p=0.064) | docs/results/028-rag-examples-dev.md |

The file rounds K=0 to "68". K above 3 was not tested (the prompt builder caps examples at 3).

## 3. What retrieval could not fix

- Failure classes, 32 failing items of base_ex3_dev (READING labels, one reader): wrong_aggregate 7, output_shape 5, wrong_time_window 4, wrong_filter_value 4, invented_column 4, wrong_join 3, definition_missed 2, golden_defect 2, tie_order_limit 1. Source: docs/audit/13-rag-failures.md, section 1.
- 25 of the 32 also fail with no examples. Examples broke 7 items; 4 of those were misleading examples. Source: docs/audit/13-rag-failures.md, section 2.
- Revenue definition: the model used invoices only (C1, C7). Cents vs dollars: C3 showed 3,000,000 where 30,000 was expected, 100 times too big. Wrong aggregate: C9 averaged per subscription, not per customer. Active vs paying: C8, C9, C11 dropped past_due. Shape: C4, C5, C11. Parse failure: C2. Source: docs/audit/manual/001-manual-cases.md.
- Cents vs dollars also appears in the failure file: xp_window_running_revenue_a/_b return 325300.00 where golden gives 3253.00. Source: docs/audit/13-rag-failures.md, section 4.

## 4. Fine-tune vs retrieval (one paragraph)

The one fine-tune we measured, A1 (QLoRA r16), scored 51.5% on dev against 67.6% / 69.1% for the same base with the same retrieved tables, a net loss of -22 / -24 items with p<0.004 (docs/results/README.md, row 026). Diagnosis points at training data that is mostly single-table, while dev has 35% joins (docs/results/027-a1-diagnosis.md). Retrieval needed no training: three retrieved examples on the untuned base gave 76.5%, and the hybrid selector gave 79.4% (docs/results/028-rag-examples-dev.md). Its weakness is the store: 31 of 47 subscription-MRR training rows lack a status filter, and some retrieved examples teach the exact mistake the model then makes (docs/audit/13-rag-failures.md, section 2). The A1 model does pass 13 of the 32 current RAG failures, but that is one run (same file, section 2).

## 5. Honest caveats

1. Dev only (n=136, one item = 0.7 points). The 79.4% has a 95% interval of 71.9 to 85.4 (docs/results/029-self-consistency-dev.md). The test split (78 items) is unspent (docs/results/028-rag-examples-dev.md, "Not verified").
2. Selection effect: the hybrid selector was chosen after seeing dev results (docs/results/028-rag-examples-dev.md, Conclusions). Seven dev items have golden twins in the store; excluding them still gives +13 / +11 (same file, table).
3. Hybrid vs lexical is not significant: +4 items, p=0.22, bootstrap CI [0.0, +6.6] (docs/results/028-rag-examples-dev.md).
4. Single pass per run, and self-consistency samples are not seeded, so they are not reproducible (docs/results/029-self-consistency-dev.md). Run-to-run noise of the new-store runs was not measured (docs/results/028-rag-examples-dev.md).
5. Retrieval recall (0.964) shows the tables are present, not that the model uses them (docs/results/005-retrieval-recall.md). The 11 misses are not yet classified.
6. Manual probes are n=11, one run, with reference SQL written by the builder, so they are probe cases, not an audit (docs/audit/manual/001-manual-cases.md). The live API path with its own example selection was not measured in the self-consistency run (docs/results/029-self-consistency-dev.md).
