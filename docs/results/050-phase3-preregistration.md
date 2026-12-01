# 050 - Phase 3 pre-registration: trust rule fixed on dev, held-out runs frozen before they run

**Date:** 2026-12-01  **Commit:** 5ce283b + uncommitted (nothing committed)  **Raw results:** none yet. Dev numbers in `eval/results/consistency_v4_rows_mt512.json` (read-only).

No held-out item was read, scored or run for this entry. The only held-out contact is the golden loader, which parses every golden file in memory; the offline flag step keeps dev ids only (see Step 1).

## Why this entry exists
Phase 3 (roadmap step 15-17) spends the held-out sets once each. Every choice that could move the number has to be written down first: the trust rule, the serving setup, the sets, the metrics and the targets. Nothing here is tuned after a held-out result is seen.

## Step 1: trust rule, chosen once on dev

Procedure (fixed before running): candidates R1, R2, R3 only. Choose the highest coverage among candidates with confident-but-wrong / all <= 5.0% on dev. If none qualifies, choose the lowest confident-but-wrong at coverage >= 50%. Dev n=136, prompt v4, K=3 hybrid, 3 samples at T=0.7, `max_tokens` 512 (entry 041 run). Greedy correct 109/136 (80.1%).

| Rule | Coverage (n) | Confident-but-wrong / all | Selective acc. | Wilson low (selective) |
|---|---|---|---|---|
| R1: a3 = 1.0 | 83.8% (114) | 9.6% (13 wrong) | 88.6% | 81.5% |
| R2: R1 and no answer flags | 83.1% (113) | 9.6% | 88.5% | 81.3% |
| R3: R1 and SQL length <= 257 characters | **64.7% (88)** | **4.4% (6 wrong)** | 93.2% | 85.9% |

- **R2 flags.** The run file has no flags, so they were computed offline from the stored greedy SQL and the dev question: `check_units`, `check_definitions` and `detect_ambiguity` (`scripts/audit/eval_selective.py: flag_codes`). Dev questions only. Only 1 of 136 answers raised any flag, so R2 is R1 minus one item. R2 is not a real lever on this data. Row-based sanity checks (`check_result`) need the full result and were left out of R2 as specified.
- **R3 cut.** The cut is an integer chosen on dev: the most coverage with confident-but-wrong <= 5% among all-agree items, which is 257 characters of the greedy SQL as stored (`len(greedy_sql)`). It reproduces entry 041 (64.7% / 4.4%). It is a fitted number on the same data that reports it, so 4.4% is optimistic. Phase 3 is the test of it.
- **Choice:** R3 is the only candidate under 5%, so the rule picks R3 (highest coverage among those under the bar). **The dev target was met (4.4% at 64.7% coverage, both bars).**

**Frozen trust rule (applies to every Phase 3 set):** an answer is confident iff a3 = 1.0 (`agreement_hits / n_answers == 1.0`: the greedy result is ok and all three samples return the same full result, as `results_match` decides) AND `len(greedy_sql) <= 257` characters, as stored. Anything else is not confident. Refused and failed samples count as disagreement. This is `frozen_r3_metrics` in `scripts/audit/eval_selective.py`; no other cut is ever used on held-out data.

## Step 2: frozen configuration (applies to all sets)

| Item | Value |
|---|---|
| Prompt | v4, refusal contract on (`--refusal-contract`), placeholder guard on (`--placeholder-guard`) |
| Examples | K=3, selector `hybrid` (`examples_v2`), store `data/training/examples_b1.jsonl`, sha256 prefix `53fa5a7db16b`, 3192446 bytes (the production store, `DEFAULT_EXAMPLES_STORE`). Held-out items are removed from the store (exact and near-duplicate), as in `prepare_store` |
| Model | Qwen3-4B-Instruct-2507, Q4_K_M, `models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf`, non-thinking |
| Greedy | temperature 0.0, `max_tokens` 512, made inside the same run (`--regenerate-greedy`) |
| Samples | 3 at temperature 0.7, `max_tokens` 512 |
| Serving | sequential, one slot: `CTX=4096 LLAMA_EXTRA_ARGS="-np 1 -fa on -ctk q8_0 -ctv q8_0"`, `LLM_CONTEXT_TOKENS=4096`. Setup b (`-np 3`, 2816 per slot) ran out of CUDA memory at 512 tokens (entry 041) and is not used |
| Trust rule | R3 as above |
| Repair loop | off (`--repair` not passed). Phase 3 measures the trust layer, not repair |
| Cooling | `--cool-every 20 --cool-seconds 120` (pauses in the runner). GPU temperature is watched by hand with the rule from entry 041: pause at 80 C, stop at 85 C, wait for 65 C before a new stint. A stop is a resume (Step 5) |
| Code | `scripts/run_consistency_eval.py`, `scripts/run_rag_eval.py`, `src/t2sql/core/test_ledger.py`, `src/t2sql/retrieval/examples.py` as frozen in `eval/FROZEN.json` (re-frozen by this entry, see Step 4) |

Reference "today": each profile's `ref_now`. saas = 2026-11-05 12:00 UTC. Northwind = 1998-05-07 00:00 UTC (`data/profiles/northwind.yaml`). `REF_NOW` must be unset.

## Step 3: sets, each spent exactly once

| Set | Items | Store | Profile / database | Notes |
|---|---|---|---|---|
| Test split, all | 78 | K=3 hybrid | saas | `--split test` |
| Test split, never seen | 61 | K=3 hybrid | saas | the 78 minus the 17 ids in `eval/results/q3_4b_test_norepair.json` (entry 032). Reported from the same single run, filtered by id |
| Hard set | 57 | K=3 hybrid | saas | `data/eval/hard/` (hard_a, hard_b), every item, `--split hard` |
| Northwind, zero-shot | 50 | **none (`--examples 0`)** | northwind, `POSTGRES_DB=northwind`, `PROFILE_ID=northwind`, `--selector lexical` | `data/eval/northwind/nw_golden.yaml`. No Northwind example store exists, so this is the honest cold start |

**Each set is one spend, and the spend is the single `run_consistency_eval` run** (greedy and samples together). A greedy-only `run_rag_eval` spend of the same set would be a second spend and is refused by the ledger, so it is not used. The ledger (`eval/TEST_SPENDS.jsonl`) now refuses a second spend of a held-out set under any config (`HELD_OUT_TARGETS`: test, hard, northwind). Dev runs are not limited.

Targets per set: greedy execution accuracy with Wilson 95%; coverage; confident-but-wrong / all; selective accuracy with Wilson low; refusal count (greedy and samples); sample failure rate (informational).

## Step 4: metrics and pre-set targets
- Plan target (roadmap Phase 2 "done when", applied to held-out): **confident-but-wrong / all <= 5% at coverage >= 60%.** Reported per set, pass or fail, with Wilson lower bounds. Also report the 61 vs 78 test split.
- Northwind zero-shot has no example store, so a miss there is expected and is reported as such. It is not a reason to change anything.
- Refusal count is reported, not targeted. The v4 dev false-refusal rate (0/136) is the reference.
- No target is changed after a result is seen. A miss is written up as a miss.

## Step 5: ledger and crash rules
1. Start a set only through the commands below. The ledger row is written before the first model call. A refused start writes nothing.
2. A crash, a server stop or a GPU stop after the start is a **resume**: `--resume` continues only if the ledger has a row for the same config (`has_spend`). The resume and the crash are reported in the Phase 3 entry, with counts.
3. Nothing is re-run to get a better number. A second spend of a set needs `--force-respend` and an explicit instruction from the person, and the row is marked `forced`.
4. Dev runs stay free. Dev tuning after this entry is not allowed for the trust rule. Any change to R3 means a new entry and a new held-out spend, which the ledger will refuse.

## Commands (run only in Phase 3, one per set, GPU job, DB up)

```
# server (sequential, one slot)
MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf CTX=4096 \
  LLAMA_EXTRA_ARGS="-np 1 -fa on -ctk q8_0 -ctv q8_0" bash scripts/start_llama.sh

# 1. test split, all 78 and the 61 never seen (one spend; report both)
MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  .venv/Scripts/python scripts/run_consistency_eval.py --split test --allow-test \
  --regenerate-greedy --refusal-contract --placeholder-guard --label p3_test \
  --cool-every 20 --cool-seconds 120

# 2. hard set, 57 items
MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  .venv/Scripts/python scripts/run_consistency_eval.py --split hard --allow-test \
  --regenerate-greedy --refusal-contract --placeholder-guard --label p3_hard \
  --cool-every 20 --cool-seconds 120

# 3. Northwind, zero-shot (its own database and profile; the server is the same model)
MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf PROFILE_ID=northwind \
  POSTGRES_DB=northwind .venv/Scripts/python scripts/run_consistency_eval.py --split northwind \
  --allow-test --profile northwind --examples 0 --selector lexical --regenerate-greedy \
  --refusal-contract --placeholder-guard --label p3_northwind --cool-every 20 --cool-seconds 120

# resume after a crash (same command plus --resume; refused if the ledger has no row)
```

Scoring (after each spend, no re-choice): `.venv/Scripts/python scripts/audit/eval_selective.py --run eval/results/consistency_p3_test.json --frozen-cut 257` prints the frozen R3 with the pre-set target verdict. Run the same with `consistency_p3_hard.json` and `consistency_p3_northwind.json`. The 61 never-seen figure comes from the same file filtered to the ids not in `eval/results/q3_4b_test_norepair.json` (write that filter as a separate small script; do not edit the runner). Plain `eval_selective.py` without `--frozen-cut` re-chooses the cut on the data it reads and is dev-only.

Note on the code: `run_rag_eval.py --split hard|northwind|test --allow-test --refusal-contract --placeholder-guard` is also supported and is one spend of the same set. Do not use it in addition to the consistency run.

## Step 6: what this entry does not claim
- No held-out result exists yet. Every number above is dev, and the R3 cut is fitted on dev.
- The hard set and Northwind questions were drafted by models and reviewed by a model, not by people (entries 035).
- The placeholder guard was added to both runners in this entry (opt-in, off by default). Before it, runners executed stand-in SQL; the production pipeline did not (`graph/pipeline.py` checked it before the Guard with the contract on). Dev results from entries 036-041 were measured without the guard. Held-out runs use it.
- Serving measured in entry 041 on dev only: the sequential setup ran cleanly at 512 tokens but p95 is about 40 s per question. That is a latency cost, not an accuracy one, and it is reported as is.

## Step 7: code changes in this entry (all tested with fakes; no model, no DB, no held-out content)
- `scripts/audit/eval_selective.py`: candidate rules R1-R3, offline answer flags, `choose_rule`, integer length cut. Dev output unchanged for the existing signals.
- `src/t2sql/core/test_ledger.py`: held-out sets (test, hard, northwind) spent once per set under any config (`HELD_OUT_TARGETS`), `has_spend` for resume. Unit tests updated: a second config of the same set is now refused (the old test allowed it).
- `src/t2sql/retrieval/examples.py`: `examples_for_eval` accepts `hard` and `northwind` (dev and test unchanged).
- `scripts/run_rag_eval.py`: `--split hard|northwind`, `load_eval_items`, ledger target, profile `ref_now` (unless `REF_NOW` is set), `--placeholder-guard` (opt-in). Dev path unchanged.
- `scripts/run_consistency_eval.py`: `--split dev|test|hard|northwind`, `--allow-test`, `--force-respend`, `--profile`, `--placeholder-guard`, held-out guards (v4 required, `--regenerate-greedy`, explicit `--label`, zero-shot for northwind), ledger check before the first model call, resume only with a ledger row. Cooling flags and `--resume` unchanged.
- Tests: `tests/unit/test_heldout_runs.py` (new, 17 fake-based tests covering the guards, golden selection and the examples leak rule), `tests/unit/test_test_ledger.py` (updated: a second config of a held-out set is refused), `tests/unit/test_eval_selective.py` (rule tests, frozen cut), `tests/unit/test_run_rag_eval.py` (the held-out test-split case now requires v4).

## Step 8: re-freeze
`scripts/freeze_eval.py` was run after the code changes. Added to `CODE_FILES`: `scripts/run_consistency_eval.py`, `src/t2sql/core/test_ledger.py`, `src/t2sql/retrieval/examples.py` (run-shaping code that did not hash before). Reason: held-out runs now go through them, and the ledger is part of the spend. Golden files, held-out files, dictionaries, profiles and the split rule are unchanged (dev 136, test 78, hard 57, Northwind 50). `freeze_eval.py --check` prints OK after the re-freeze.
