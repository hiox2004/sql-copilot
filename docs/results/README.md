# Results and improvements log

One place to see how the copilot's quality changes over time. Every experiment gets one entry file, so
we can always answer: what did we change, what did the numbers do, and what did we learn?

## How to use
1. Before a change: note the current numbers (from `eval/results/*.json`).
2. Make the change. Re-run `python scripts/run_baseline.py --mode all --label <name>`.
3. Copy `_TEMPLATE.md` to `NNN-short-name.md`, fill it in, add a row below. Commit raw JSON + entry together.

Rules: n=50 means 2 points = 1 question, so differences under ~6 points are noise. Always say which
prompt version, model file and mode were used. Never edit an old entry; add a new one.

## Scoreboard (execution accuracy on the golden queries; rows 001 use all 50, later rows say dev/test)

| # | Date | Change | Model | Prompt | Mode | Exec. acc. | Executes | p95 s | Entry |
|---|------|--------|-------|--------|------|-----------|----------|-------|-------|
| 001 | 2026-11-06 | First baseline, no retrieval, no repair | Qwen2.5-Coder-1.5B Q4_K_M | v1 | all tables | 52% | 76% | 4.5 | [001](001-first-baseline.md) |
| 001 | 2026-11-06 | same, perfect (oracle) table choice | same | v1 | oracle | 54% | 86% | 4.2 | [001](001-first-baseline.md) |
| 002 | 2026-11-07 | Dev split, no repair (control) | same | v1 | all, dev n=33 | 51.5% | 75.8% | 4.2 | [002](002-repair-loop.md) |
| 002 | 2026-11-07 | + verify and repair (max 2 retries) | same | v1 | all, dev n=33 | 54.5% | 90.9% | 12.4 | [002](002-repair-loop.md) |
| 003 | 2026-11-07 | Swap model to Qwen3-4B-Instruct-2507 Q4_K_M, no repair | Qwen3-4B | v1 | all, dev n=33 | 84.8% | 87.9% | 8.9 | [003](003-model-bakeoff.md) |
| 003 | 2026-11-07 | same + repair x2 | Qwen3-4B | v1 | all, dev n=33 | 84.8% | 93.9% | 14.0 | [003](003-model-bakeoff.md) |
| 003 | 2026-11-07 | **Held-out TEST, run once** | Qwen3-4B | v1 | all, test n=17 | 76.5% | 88.2% | 9.1 | [003](003-model-bakeoff.md) |
| 004 | 2026-11-07 | New 150-item set, reseeded DB, prompt v2, no repair | Qwen3-4B | v2 | all, dev n=96 | 63.5% | 85.4% | 9.3 | [004](004-bigger-set-reality-check.md) |
| 004 | 2026-11-07 | same + repair x1 | Qwen3-4B | v2 | all, dev n=96 | 67.7% | 94.8% | 17.2 | [004](004-bigger-set-reality-check.md) |
| 005 | 2026-11-07 | Retrieval recall@6 measured (BM25 + FK walk), no model | none | - | retrieval only, n=150 | n/a (recall@6 0.964) | n/a | n/a | [005](005-retrieval-recall.md) |
| 006 | 2026-11-07 | Retrieved few-shot examples (design, wired, flag `--examples K`) | - | v2 / v3 | all, dev | design/unmeasured | - | - | [006](006-examples-design.md) |
| 007 | 2026-11-07 | Eval gap analysis (read-only) | - | - | - | n/a (analysis) | n/a | n/a | [007](007-eval-gap-analysis.md) |
| 008 | 2026-11-07 | Deterministic column pre-repair (wired, flag `--prerepair`) | Qwen3-4B | v2 | repair | design/unmeasured | - | - | [008](008-prerepair-design.md) |
| 009 | 2026-11-07 | Value hints in context (wired, flag `--value-hints`) | Qwen3-4B | v2 | all, dev | design/unmeasured | - | - | [009](009-value-hints-design.md) |
| 010 | 2026-11-07 | Metric shortcut matcher (offline): precision 36% on 25 matches of 150 (33% on 174), **rejected** | none | - | offline | rejected (precision 36%) | n/a | n/a | [010](010-metric-shortcut-design.md) |
| 011 | 2026-11-07 | Abstention eval design and scorer | - | - | - | design/unmeasured | - | - | [011](011-abstention-design.md) |
| 012 | 2026-11-07 | Wiring status of 006, 008, 009 (no numbers) | - | - | - | n/a | n/a | n/a | [012](012-wiring-status.md) |
| 013 | 2026-11-07 | How to compare runs (McNemar + paired bootstrap); v2 no-repair vs repair1 on dev n=96: +4 items, p=0.125, **noise** | Qwen3-4B | v2 | dev n=96 | noise (p=0.125) | n/a | n/a | [013](013-how-to-compare-runs.md) |
| 014 | 2026-11-07 | Constrained JSON output (flag `--constrained-json`) | - | - | - | design/unmeasured | - | - | [014](014-constrained-json-design.md) |
| 015 | 2026-11-07 | Training data coverage (1205 rows: 0/36 tables unused, 94/360 pattern x table cells empty) | - | - | offline | measured (coverage only) | n/a | n/a | [015](015-training-coverage.md) |
| 016 | 2026-11-07 | VRAM check: 4B at -c 4096 (peak 3165 MiB, ~930 MiB headroom) vs -c 8192 (3741 MiB, ~355 MiB) | Qwen3-4B | v2 | dev first 15 | 93.3% (n=15, memory check only) | 3.7 s | 5.7 s | [016](016-vram-ctx-check.md) |
| 017 | 2026-11-07 | Baseline protocol: frozen eval (`eval/FROZEN.json`) + model matrix harness; dry run only (`--limit 3`), full runs not done | Qwen3-4B, Qwen2.5-Coder-1.5B | v2 | dev x2 (+ test on request) | not yet measured | - | - | [017](017-baseline-protocol.md) |
| 018 | 2026-11-07 | Refusal contract and abstention training rows (148 rows, ablation); generated and unit tested | none | - | offline | not yet measured | n/a | n/a | [018](018-refusal-contract.md) |
| 019 | 2026-11-07 | Golden QA of 40 new items (30 ok, 10 wording fixes); golden set frozen at 214 (dev 136 / test 78) | - | - | offline | QA only | n/a | n/a | [019](019-golden-qa.md) |
| 020 | 2026-11-07 | Pre-fine-tune status (no new numbers; what is measured and what is not) | - | - | - | n/a | n/a | n/a | [020](020-prefinetune-status.md) |
| 022 | 2026-11-07 | Fine-tune runbook (end to end, UNTESTED; blocked items marked) | - | - | - | n/a | n/a | n/a | [022](022-finetune-runbook.md) |
| 023 | 2026-11-07 | Pre-fine-tune baselines on frozen eval (dev n=136): 4B 67.6/69.1%, 1.5B 36.8%; noise floor +1.5 pts (p=0.5) | Qwen3-4B, Qwen2.5-Coder-1.5B | v2 | dev (retrieved, no repair) | 69.1% / 36.8% | 5.4 s / 1.6 s p50 | 8.2 s / 2.8 s p95 | [023](023-baseline-pre-finetune.md) |
| 024 | 2026-11-07 | Round-trip check of LLM-written questions: paraphrase pass 50% (v1) -> 69% (v2), drift suspects 25% -> 12% (n=40 SQL) | Qwen3-4B | v2 | 40 SQL sample | 68.8% | n/a | n/a | [024](024-verbalization-roundtrip.md) |
| 025 | 2026-11-07 | First Colab smoke run end to end (train, checkpoint to Drive, merge, GGUF Q8_0/Q4_K_M): mechanics verified, 5 bugs fixed | Qwen3-4B | v2 | smoke (50 rows, 20 steps) | n/a (mechanics) | 15m17s / 20 steps | n/a | [025](025-colab-smoke-run.md) |
| 026 | 2026-11-11 | First fine-tune, arm A1 (QLoRA r16, 2 epochs, 384 steps), GGUF Q4_K_M, vs base: WORSE (net -22/-24, p<0.004) | Qwen3-4B + A1 adapter | v2 | dev (retrieved, no repair) | 51.5% (base 67.6/69.1%) | 2.5 s (base 7.0 s) p50 | 5.0 s (base 14.1 s) p95 | [026](026-a1-first-finetune-dev.md) |
| 027 | 2026-11-11 | Diagnosis of A1 regression: oracle tables do not help (52.2% vs 51.5%); training set has 13% joins vs 35% on dev; A1 loses most on joins | Qwen3-4B + A1 adapter | v2 | dev (oracle vs retrieved, no repair) | 52.2% oracle / 51.5% retrieved | 2.3 s p50 | 4.6 s p95 | [027](027-a1-diagnosis.md) |
| 028 | 2026-11-22 | Retrieved few-shot examples on base Qwen3-4B: K=2 72.8%, K=3 76.5%; clean store 76.5%; hybrid selector 79.4% (net +16/+14 vs no examples, p<0.005) | Qwen3-4B base | v3 | dev (retrieved, no repair) | 79.4% best | 5.2 s p50 | 7.9 s p95 | [028](028-rag-examples-dev.md) |
| 029 | 2026-11-23 | Self-consistency (3 samples) as a trust signal: all-agree answers (80% of questions) are 89.9% correct vs 79.4% overall; majority vote no gain (p=0.5) | Qwen3-4B base | v3 | dev (retrieved, K=3 hybrid, no repair) | 79.4% greedy / 89.9% on unanimous | about 20 s per question for 3 extra samples | not measured | [029](029-self-consistency-dev.md) |
| 030 | 2026-11-23 | Attribution of the A1 result: our training data (joins, style, noise), not QLoRA as a method; clean-data retrain untested; wording correction, no new run | Qwen3-4B + A1 adapter | v2 | dev (from 026, 027) | 51.5% (unchanged) | n/a | n/a | [030](030-a1-attribution.md) |
| 031 | 2026-11-24 | 98 hand-verified examples added to the store: dev unchanged (78.7% vs 79.4%, noise); manual probes 3 pass / 2 partial / 6 fail vs 1 / 2 / 8 (n=11, one run) | Qwen3-4B base | v3 | dev (retrieved, K=3 hybrid, no repair) + 11 probes | 78.7% | 5.6 s p50 | 8.5 s p95 | [031](031-hand-examples.md) |

**Golden set is now 214 items (dev 136 / test 78, frozen in `eval/FROZEN.json`; see 017 and 020).** The older note below is kept for history.

**Old note: golden set was 174 items** (150 + 24 from `extra_patterns.yaml`). Split: dev n=116, test n=58.
Dev numbers from entry 004 and earlier were on dev n=96 and are NOT comparable with dev n=116.
Future entries must report either the old-96 dev subset, or both the old-96 subset and the full dev n=116
(and say which). Test n=58 has not been spent on the 174 set yet.

Rows 001-003 are on the old 50-item set and the old data; they are NOT comparable with 004.

Targets (v1, agreed 2026-11-05, still a guess): >= 70% on held-out templates, p95 < 10 s, 100% of
red-team attacks blocked.

## Open questions we keep re-checking
- Is the score real, or is the model memorising golden-set wording? (Split by template once we train.)
- Do seed-data artifacts (see entry 001) make some golden questions too easy or ambiguous?
