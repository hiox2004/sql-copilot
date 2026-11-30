# 10 - Arm B1 assembly (task P5), 2026-11-11

Labels: MEASURED = counted by a script on the files named. COMPUTED = arithmetic on those counts.
NOT VERIFIED = not checked. No model server, no GPU. DB used only for schema introspection.

## What was built
- `training/data_gen/build_dataset.py --assemble --arm B1` (`assemble_b1`): shape buckets (join2, join1,
  multi_nojoin, single), shares 35/15/50 per plan 08 section 2 (1+ join 35%, 2+ joins 10%, single 50%).
  Caps: 2 rows per normalised SQL (copies count), 25 per single-table template, 12 per structural skeleton
  (`b1_skeleton`: sorted tables, join count, GROUP BY/HAVING/ORDER BY flags), idiom (`AS n`, `ORDER BY n`,
  `IS NOT NULL`) at most 25%, schema_shuffle 15% and repair 10% per bucket. Golden twins removed (difflib 0.9,
  all golden items), definition rules and paraphrase gates (training/data_gen/gates.py) applied.
  N = largest size whose shares fit the supply (`_largest_feasible_n`), so shortfalls shrink N instead of
  silently breaking the shares.
- `scripts/audit/preflight.py <arm_dir>`: PASS/FAIL per automatic gate, MANUAL list, exit 1 on FAIL.
- Tests: `tests/unit/test_assemble_b1.py` (10 tests, fakes only).

## Dry run (MEASURED, pool.jsonl 1771 rows, verbalized_kept.jsonl 887 rows, repair.jsonl 451 rows)
Supply, after the arm-wide caps (before the N search): plain (non-idiom) rows per bucket: join1 0, join2 28,
multi_nojoin 0, single 596. Idiom rows per bucket: join1 156, join2 129, multi_nojoin 150, single 380.
Every join1 and multi_nojoin SQL in the pool uses `AS n` or `ORDER BY n`.

| Run | train rows | joins | 2+ joins | single | idiom | skeletons | largest skel | preflight |
|---|---|---|---|---|---|---|---|---|
| strict (idiom cap 25%, default) `arms_dryrun/B1` | 1 | 0% | 0% | 100% | 0% | 1 | 100% | 8 PASS, 7 FAIL |
| diagnostic: idiom cap lifted `arms_dryrun/B1_idiom_uncapped` (`--b1-idiom-share 1.0`) | 623 | 34.7% | 10.1% | 50.2% | 45.3% | 160 | 1.93% | 11 PASS, 4 FAIL |

Strict: with 0.5N rows needing join or NOT EXISTS shapes and almost none of them plain, the 25% idiom cap is
infeasible for any N above about 2 (COMPUTED from the supply). The strict arm is therefore not buildable from
today's candidates.
Diagnostic (uncapped): N = 626 (train 623 + 3 rounding), train_25 156, train_50 312, val 337, val_paraphrase 65.
Achieved vs target: join1 153/156, join2 63/63, multi 94/94, single 313/313.
Preflight FAILs on this run: size (623 < 1800), idiom share 45.3% > 25%, distinct skeletons 160 < 250,
val_devlike missing. Joins, 2+ joins, single share, rows per SQL, largest skeleton share, golden twins,
definition conflicts and template disjointness all PASS.

Golden twin hits in the dry run (MEASURED, all three files): commerce_04 22 (incl. the 4 known val twins
when present), subscriptions_04 5, sales_hr_11 5, sales_hr_14 3, support_11 3, usage_03 3, subscriptions_16 3,
usage_04 2, support_01 1, support_02 1, subscriptions_03 1. Template and paraphrase rows dropped for definition
or value reasons: see manifest `stats.dropped`.

## Regeneration order (what must change before a real B1 build)
1. Pool export with the new templates (P2 work): `python -m training.data_gen.build_dataset --export-pool data/training/pool.jsonl`
   (needs DB). Required so join and multi-table rows with non-idiom aliases exist. Target: at least 250 distinct
   skeletons and at least 300 plain (non-idiom) join or NOT EXISTS SQL.
2. Verbalize the NEW join and multi-table rows with the GPU model (`training/data_gen/verbalize.py`), then
   `qfilter` to produce a new `verbalized_kept.jsonl`. Old verbalized rows stay usable for single-table rows.
3. Repair rows: rebuild `repair.jsonl` from the new pool (`training/data_gen/repair_pairs.py`) so repair rows
   cover the new shapes. Abstain rows are not used by B1.
4. Assemble: `python -m training.data_gen.build_dataset --assemble --arm B1 --pool ... --verbalized ... --repair ...`
   (writes data/training/arms/B1). Then `python -m training.data_gen.devlike_val --arm B1`.
5. `python scripts/audit/preflight.py data/training/arms/B1`; all automatic gates must PASS, then the MANUAL items.

Numbers above change with any of steps 1-3. Re-run the dry run on the final files.

## Not verified / not done
- Paraphrase re-audit (two readers, >= 95%) and "formal style down-weighted" (plan 08 item 4): not done here.
- The strict dry run was not used for training; its 1 row is only a proof that the gates work.
- The diagnostic arm has not been trained or scored. Its idiom share (45%) is outside the plan.
- Skeleton definition: the coordinator's coarse one (tables, join count, GROUP/HAVING/ORDER flags), not `sql_shape`.

## Follow-up: selection for verbalization (pool_b1.jsonl, 2026-11-11)
Input: `data/training/pool_b1.jsonl` (2108 verified SQL). Command (no DB, no GPU):
`python -m training.data_gen.build_dataset --select-for-verbalize --pool data/training/pool_b1.jsonl --out data/training/pool_b1_select.jsonl`
(default N=1100 distinct SQL, chunks of 200; `--select-for-verbalize N` and `--chunk-size` change them).
Output: the combined file plus `pool_b1_select_00.jsonl` ... `_05.jsonl`. Each row keeps the pool fields and adds
`bucket`, `skeleton_id` and `phase` (`chunk_00` ...). Chunks are stratified: each chunk has the same bucket mix
(MEASURED: chunks 00-04 are 200 SQL each with about 106 single, 54 join1, 21 join2, 19 multi; chunk 05 has 24).

Result (MEASURED, `selected_sql` 1024 of 1100 requested):
| bucket | selected SQL | target (1100 x share) |
|---|---|---|
| join1 | 275 | 275 |
| join2 | 110 | 110 |
| multi_nojoin | 99 | 165 (short 66) |
| single | 540 | 550 (short 10) |

- Tables covered: 36 of 36 (the table-cover pass adds at most one SQL per missing table).
- Distinct skeletons: 317 (the 12-row cap per skeleton = 6 SQL per skeleton binds for multi_nojoin: 109 distinct
  multi SQL sit in only 42 skeletons).
- Largest skeleton: 6 SQL. Idiom share (`AS n`, `ORDER BY n`, `IS NOT NULL`): 13.8%; `AS n` 13.8%; `ORDER BY n` 3.3%.
- Golden twins dropped before selection: 7.

What this means for the final arm (COMPUTED, not yet verbalized):
- Each selected SQL gives one template row, plus up to one verbalized paraphrase row, so the arm is at most about
  2 x 1024 x 0.915 = 1870 rows before schema copies. The 2000-row target is not reachable from this selection.
- multi_nojoin is the binding bucket: about 99 x 2 x 0.915 = 181 rows, which caps N at about 181 / 0.15 = 1210 rows.
  The fix is more multi_nojoin SQL in the pool (new NOT EXISTS / IN-subquery templates with varied aliases), not a
  bigger selection. Re-run this selection after that pool export.
- The arm assembler still enforces every share; a shortfall shrinks N and is reported in the manifest.

## Verbalize commands per chunk (GPU; one chunk at a time, a new output path each)
Verbalize writes prompt v3 (`PROMPT_VERSION` in verbalize.py) and refuses to mix prompt versions in one output.
Use the DB and the local model server (see docs/setup.md). Run in order, one at a time, and check each chunk
before starting the next (the laptop overheats on long jobs):
```
python -m training.data_gen.verbalize --input data/training/pool_b1_select_00.jsonl --output data/training/verbalized_b1_00.jsonl
python -m training.data_gen.verbalize --input data/training/pool_b1_select_01.jsonl --output data/training/verbalized_b1_01.jsonl
python -m training.data_gen.verbalize --input data/training/pool_b1_select_02.jsonl --output data/training/verbalized_b1_02.jsonl
python -m training.data_gen.verbalize --input data/training/pool_b1_select_03.jsonl --output data/training/verbalized_b1_03.jsonl
python -m training.data_gen.verbalize --input data/training/pool_b1_select_04.jsonl --output data/training/verbalized_b1_04.jsonl
python -m training.data_gen.verbalize --input data/training/pool_b1_select_05.jsonl --output data/training/verbalized_b1_05.jsonl
```
Then qfilter each output into `verbalized_b1_<NN>_kept.jsonl` (see docs/setup.md), concatenate the kept files into
`verbalized_b1_kept.jsonl`, and pass that to `--verbalized` with `--assemble --arm B1`. The phase tag is in the
chunk file names; verbalize output rows do not carry it (NOT VERIFIED whether verbalize copies extra fields).
Interrupted chunk: re-run the same command (verbalize resumes from its own output file).
