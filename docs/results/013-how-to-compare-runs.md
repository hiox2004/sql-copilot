# 013 - How to compare two runs (noise floor, then the Round 4 variants)

Status: protocol only. No new model runs were made for this entry. Numbers below are placeholders
until the runs are done. Tool: `scripts/compare_runs.py`, statistics in `t2sql.core.paired_stats`.

## Why

A 2-4 point change on about 100 items is a handful of questions. Two runs of the same config can
differ too (server nondeterminism, prompt, retrieval). So every comparison is paired (same items in
both runs), reports the discordant counts, and gets an exact test and a bootstrap interval.

## Recipe (all on `--split dev`, temperature 0)

Temperature 0 is the default in `t2sql.generation.client.chat`; `run_baseline.py` has no temperature
flag, so do not add one. Use the same llama-server build and the same model file for every run.
Start the server first: `MODEL=models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf bash scripts/start_llama.sh`.

```bash
cd /c/Users/hiox2/Desktop/PROJECTS/SQL_generator && source .venv/Scripts/activate

# 1. Noise floor: the same v2 config twice.
python scripts/run_baseline.py --split dev --label r4_v2_dev_run1
python scripts/run_baseline.py --split dev --label r4_v2_dev_run2
python scripts/compare_runs.py eval/results/r4_v2_dev_run1.json eval/results/r4_v2_dev_run2.json --split dev

# 2. Retrieved examples (prompt v3).
python scripts/run_baseline.py --split dev --examples 3 --label r4_v3_ex3_dev
python scripts/compare_runs.py eval/results/r4_v2_dev_run1.json eval/results/r4_v3_ex3_dev.json --split dev

# 3. Value hints (A/B on top of v2).
python scripts/run_baseline.py --split dev --value-hints --label r4_v2_hints_dev
python scripts/compare_runs.py eval/results/r4_v2_dev_run1.json eval/results/r4_v2_hints_dev.json --split dev

# 4. Repair loop with prerepair (production setting).
python scripts/run_baseline.py --split dev --repair --prerepair --label r4_v2_repair_pre_dev
python scripts/compare_runs.py eval/results/r4_v2_dev_run1.json eval/results/r4_v2_repair_pre_dev.json --split dev
```

Each step compares against the v2 baseline (run 1), so each variant's effect is read alone. To test
a stack (examples + hints), run it as its own labelled config and compare it the same way.
Do not spend `--split test` until the dev decision is made.

## How to read the output

```
accuracy A: 63.5%   B: 67.7%   diff (B-A): +4.2 pts
discordant: b (A right, B wrong) = 0   c (A wrong, B right) = 4
net gain of B over A: +4 items
exact McNemar two-sided p = 0.1250
paired bootstrap 95% CI of diff (10k, seed fixed): [+1.0, +8.3] pts
VERDICT: noise
```

- `b` and `c` are the only items that changed outcome. Everything else cancels out.
- `net gain` = c - b. This is the number to think in: "B fixed 4 items and broke none".
- `p` is the exact two-sided McNemar test on b vs c (binomial, p=0.5). Under 0.05 is needed.
- The CI is the paired bootstrap of accuracy(B) - accuracy(A). The VERDICT is `noise` unless p < 0.05
  AND the CI excludes 0. A CI that excludes 0 with p above 0.05 is still `noise`: the two tests
  disagree, so trust the conservative one.
- `stages` counts where each item ended (json, guard, exec, wrong_rows, match) on the shared items.
  A drop in `json` with a rise in `wrong_rows` means the fix worked on format but not on logic.
- `prerepaired` counts items where the deterministic column rename changed the SQL before a retry.
- A `WARNING` about dropped items means the two files cover different items; only the
  intersection is compared. A warning that n < 100 means a few items decide the result.

The example above (v2 vs v2 + 1 repair retry, from the existing files
`v2_q3_4b_dev_norepair.json` vs `v2_q3_4b_dev_repair1.json`, n=96) is `noise`: 4 net items, p=0.125.

## Noise floor estimate (estimate, not measured)

The research note `docs/research/002-iteration2.md` (Q1) estimates that on dev with n=116, a net gain
under about 6 items is noise. This is the note's arithmetic, not a measured value. It is consistent
with the McNemar numbers: with 0 regressions, 4 net items gives p=0.125, and 6 net items (c=6, b=0) is the first
case with p under 0.05 (p=0.031; c=5 gives p=0.0625). Hand-computed, not run on real data. The dev size
in the research note (116) is larger than the 96 in the v2 files above; read the `n=` line of the
output for the real count.

## Results

To be filled in after the runs, one line per comparison (net items, p, verdict). Test split stays
unspent.
