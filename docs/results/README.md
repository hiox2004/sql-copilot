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
| 032 | 2026-11-30 | Roadmap reset, doc drift fixed; test split check: 17/78 items (22%) were scored once on 2026-11-06 (prompt v1), so report test on all 78 and on the 61 never-seen | - | - | read-only | n/a (bookkeeping) | n/a | n/a | [032](032-roadmap-and-test-split-status.md) |
| 033 | 2026-11-30 | Test-spend ledger + re-freeze (adds run_rag_eval, examples_v2 to code hashes); dev failure breakdown (shape 10, filter 9, linking 6, fan-out 2/0 agreed: lint dropped); offline selective: agreement AUROC 0.774, + length 0.821, 4.4% confident-wrong at 60% coverage (dev-picked) | Qwen3-4B base | v3 | dev offline | n/a (analysis) | n/a | n/a | [033](033-ledger-failures-selective.md) |
| 034 | 2026-11-30 | Abstention baseline on unanswerable.yaml (n=30): must-refuse refused 0/20; 9 placeholder answers (SELECT NULL); ambiguous 6/10; no write or PII read | Qwen3-4B base | v3 | API settings | 20% scorer pass | 5.7 s p50 | 8.2 s p95 | [034](034-abstention-baseline.md) |
| 035 | 2026-12-01 | Held-out sets frozen: hard set 57 (blind, 0 near-dups, Opus-reviewed, 1 wrong gold fixed) + Northwind second DB 50 (blind, Opus-reviewed); FROZEN.json hashes them | - | - | offline | n/a (data) | n/a | n/a | [035](035-heldout-sets-frozen.md) |
| 036 | 2026-12-01 | Refusal contract, prompt v4 (gate passed): must-refuse refused 0/20 -> 20/20, false refusals on dev 0/136, dev 79.4% -> 80.9% (noise, p=0.69) | Qwen3-4B base | v4 | dev (retrieved, K=3 hybrid, no repair) + abstention n=30 | 80.9% | - | - | [036](036-refusal-contract-v4.md) |
| 037 | 2026-12-01 | Refusal + placeholder detector live in API/UI (REFUSAL_CONTRACT on); saas business rules moved into dictionary `checks:` (behaviour byte-identical); 1421 tests pass | - | v4 | engineering | n/a | n/a | n/a | [037](037-refusal-live-rules-in-dictionary.md) |
| 038 | 2026-12-01 | Reference date per database profile (`ref_now`; Northwind 1998-05-07); saas prompt byte-identical; smoke test counts base tables only | - | v4 | engineering | n/a | n/a | n/a | [038](038-profile-ref-now.md) |
| 039 | 2026-12-01 | Agreement on v4 with stored rows: 3 samples AUROC 0.797 vs 2 samples 0.696 (keep 3); all-agree = 65.4% coverage, 4.4% confident-but-wrong (dev target met, dev-chosen); 22% samples truncated at 200 tokens | Qwen3-4B base | v4 | dev, 3 samples T=0.7 | 80.9% greedy | +12.75 s per question (3 samples) | - | [039](039-agreement-v4-rows.md) |
| 040 | 2026-12-01 | Status check: Phases 0-1 done, Phase 2 mostly done (refusal live, rules/dates per profile); agreement check still off in production; nothing held-out spent; next = serving measurement, /trust flow, Northwind store, then Phase 3 | - | v4 | status | n/a | n/a | n/a | [040](040-status-2026-12-01.md) |
| 041 | 2026-12-01 | Serving measurement, dev n=30 per setup: setup b (`-np 3`, 2816 tokens per slot) meets the 200-token targets (p95 6.9 s / 18.7 s, 0% failures) but runs out of CUDA memory at 512; at 512 tokens all-agree (a3) gives 83.8% coverage and 9.6% confident-but-wrong (4.4% at 200: truncation was a hidden filter) | Qwen3-4B base | v4 | dev, greedy + 3 samples (200 and 512 tokens) | 80.1% greedy (512) | p95 6.9 s first answer (200 tok); p95 40 s per question (512, sequential) | - | [041](041-serving-measurement.md) |
| 042 | 2026-12-01 | Trust as a second API step: `/ask` returns the greedy answer with `answer_id`, `POST /trust/{answer_id}` runs the samples (fakes only, no model run) | - | v4 | engineering | n/a | n/a | n/a | [042](042-trust-api-flow.md) |
| 043 | 2026-12-01 | Reference date and profile in the training scripts (`--profile`, per-profile `ref_now`); saas outputs byte-identical to before | - | - | engineering | n/a | n/a | n/a | [043](043-ref-now-everywhere.md) |
| 044 | 2026-12-01 | SQL explainer from the AST, no model call: 0 of 214 golden items fall back to a placeholder line (38 unit tests) | - | - | offline | n/a (explainer, not accuracy) | n/a | n/a | [044](044-sql-explainer.md) |
| 045 | 2026-12-01 | One-command dev launcher `scripts/dev_up.sh` / `dev_down.sh` (health waits, PIDs in `.run/`); dry-run tested, real start not yet run | - | - | engineering | n/a | n/a | n/a | [045](045-dev-launcher.md) |
| 046 | 2026-12-01 | Red-team set 55 to 78 attacks; 3 Guard gaps fixed (CTE shadowing a real table, CTE shadowing a non-dictionary table, `JOIN ... USING` on a PII column); golden set passes unchanged | - | - | offline (Guard) | n/a (blocked: guard_parser 16/16, guard_pii 6/6 of new) | n/a | n/a | [046](046-redteam-expansion.md) |
| 047 | 2026-12-01 | Explainer shown in `/ask` (`explanation` field) and the UI; `placeholder` added as a red-team layer; red-team set now 80 items | - | v4 | engineering | n/a | n/a | n/a | [047](047-explainer-wired.md) |
| 048 | 2026-12-01 | Review fixes: H1 constant-only output over a table now a placeholder, M1 reused PII alias fails closed, M2 trust samples use the repair-turn prompt; L1-L6 noted, not fixed | - | v4 | engineering | n/a | n/a | n/a | [048](048-review-fixes.md) |
| 049 | 2026-12-01 | Feedback records carry `profile_id`; `promote_feedback` groups by profile and uses each profile's `ref_now` (review M3) | - | - | engineering | n/a | n/a | n/a | [049](049-feedback-per-profile.md) |
| 050 | 2026-12-01 | Phase 3 pre-registration: trust rule R3 (all three samples agree and SQL <= 257 characters) chosen once on dev (4.4% confident-but-wrong at 64.7% coverage, dev-fitted); held-out sets frozen, spent once each through the ledger; no held-out run yet | Qwen3-4B base | v4 + placeholder guard | dev only (read-only), held-out not run | n/a | n/a | - | [050](050-phase3-preregistration.md) |
| 051 | 2026-12-02 | **Phase 3 held-out, spent once each (frozen R3 cut 257, targets conf-wrong <= 5% at cov >= 60%): all four FAIL.** Test 78: acc 78.2% [67.8, 85.9], cov 57.7%, conf-wrong 5.1%. Test never-seen 61: acc 78.7%, cov 55.7%, conf-wrong 4.9%. Hard 57: acc 42.1%, cov 21.1%, conf-wrong 7.0%. Northwind zero-shot 50: acc 72.0%, cov 56.0%, conf-wrong 10.0%. Test, hard and Northwind now spent | Qwen3-4B base | v4 + guard | held-out, 1 spend each (ledger) | test 78.2% / hard 42.1% / Northwind 72.0% | 15.6 / 27.7 s test; 22.7 / 34.5 hard; 14.3 / 21.6 Northwind (greedy + 3 samples) | - | [051](051-phase3-results.md) |
| 052 | 2026-12-01 | Guard over-blocks fixed: L1a reused alias in sibling scopes, L1b bare `*` only over its own FROM tables; REF_NOW override warning (L2) | - | v4 | engineering | n/a | n/a | n/a | [052](052-guard-l1-l2.md) |
| 053 | 2026-12-01 | API busy wait: `/ask` waits `ASK_WAIT_S` (30 s) for the lock (L3); error text scanned for PII names, emails and long digit runs (L5) | - | v4 | engineering (fakes) | n/a | n/a | n/a | [053](053-api-l3-l5.md) |
| 054 | 2026-12-01 | Feedback promotion checks each profile against its own held-out gold (`HELD_OUT_GOLD_DIRS`); saas now also checked against `data/eval/hard` (leak guard only) | - | v4 | engineering | n/a | n/a | n/a | [054](054-feedback-heldout-dedupe.md) |
| 055 | 2026-12-01 | Honest trust badge: "Samples agree" with a caution on confident answers; footer on every page (UI wording only) | - | v4 | engineering | n/a | n/a | n/a | [055](055-honest-badge.md) |
| 056 | 2026-12-01 | Launcher run end to end (`dev_up.sh`, 4 questions, `dev_down.sh`): 24 s start, answers in 3.6 to 4.9 s; Q4 exposed an empty-SQL path (fixed in 057) | Qwen3-4B | v4 | API, 4 manual questions | n/a | n/a | n/a | [056](056-launcher-e2e.md) |
| 057 | 2026-12-01 | Empty SQL reply is a refusal (reason shown, no retry, nothing run) | - | v4 | engineering (fakes) | n/a | n/a | n/a | [057](057-empty-sql-refusal.md) |
| 058 | 2026-12-01 | Column-alias bypass of the Guard and API filter fixed (alias lists refused on base and PII-reaching derived tables; XML and JSON dump attacks); red-team set 80 to 93 items | - | v4 | engineering | n/a | n/a | n/a | [058](058-column-alias-bypass.md) |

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
