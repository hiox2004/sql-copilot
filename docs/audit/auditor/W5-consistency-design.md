# W5: self-consistency as a wrong-answer detector (design note)

Status: code written and unit-tested. NOT run against the model (no GPU job yet). Dev split only.

## Question

Can the model's agreement with itself flag its wrong greedy answers? For each dev item, the greedy
answer is compared with N sampled answers from the same prompt. If the model is confident, the
answers agree. If it is guessing, they scatter. The check is: does agreement predict that the
greedy answer is correct?

## Method

Prompt: the same path as `scripts/run_rag_eval.py --mode retrieved --selector hybrid --examples 3`
with `data/training/examples_b1.jsonl`. The runner imports the helpers from `run_rag_eval`
(`select_examples_for`, `prepare_store`, `file_fingerprint`, `git_head`) rather than copying them.
It uses the same `select_tables_with_reason`, `render_context`, and
`t2sql.generation.prompt.build_messages`.

Model call: `t2sql.generation.client.chat(base_url, messages, max_tokens=..., temperature=...)`.
`chat` already takes a `temperature` keyword (default 0.0), so `client.py` was not touched. The
endpoint has no seed parameter, so samples are not reproducible across runs. The partial JSONL keeps
every sample, so the analysis is repeatable even though the generation is not.

Greedy answer: by default, read from `eval/results/rag_b1_hybrid_ex3.json` (the same prompt and
store; the runner refuses the file if its summary does not match: mode, selector, examples_k, store
hash, split). Its SQL is re-executed, and the match is recomputed. The `greedy_json_match` field
records the old flag, and the summary counts disagreements. `--regenerate-greedy` generates the
greedy answer again at temperature 0 (adds 136 calls).

Each answer (greedy and samples) goes through `guard_sql` then `run_guarded` (read-only role,
timeout, LIMIT). A failure at any stage (no JSON, Guard, timeout, execution error) gives an answer
with no rows.

## Scoring (pure logic: `src/t2sql/core/consistency.py`)

- Rows are compared with `t2sql.core.result_compare.results_match` (column order ignored, row order
  only when `order_matters`). Nothing else is used for matching.
- Agreement = hits / (N+1), where hits counts answers whose rows match the greedy rows. The greedy
  answer matches itself when it executes.
- Failed samples count as disagreeing. If the greedy answer failed, agreement is 0 (nothing can
  match it).
- `cluster_by_rows`: groups executed answers by result rows (failures are left out). Reported as
  `n_clusters`.
- `majority_answer`: the largest cluster. Ties go to the lowest index, so greedy wins a tie.
  `majority_correct` is that cluster's rows compared with the gold rows.
- Granularity: with N=3 the agreement values are 0, 0.25, 0.5, 0.75, 1.0. The threshold `>= 0.67`
  therefore means 3 of 4 answers agree, the same as `>= 0.75`.

## Analysis (`--analyze`, offline)

- AUC of agreement for predicting a correct greedy answer (rank method, ties count half), with a
  Hanley-McNeil standard error and 95% interval.
- Accuracy at coverage for `agreement == 1.0`, `>= 0.67`, `>= 0.5`. Each gives coverage, accuracy
  of the kept greedy answers, and a Wilson 95% interval.
- Greedy accuracy with Wilson interval, majority-vote accuracy, the discordant counts (greedy only
  vs majority only), and the exact two-sided McNemar p-value.

## Interface

    python scripts/run_consistency_eval.py --label s1
    python scripts/run_consistency_eval.py --label s1 --resume
    python scripts/run_consistency_eval.py --label s1 --cool-every 20 --cool-seconds 120
    python scripts/run_consistency_eval.py --analyze eval/results/consistency_s1.json

Options: `--split dev` (only choice; the test split is refused), `--n-samples` (default 3, range
1-10), `--temperature` (0.7), `--limit`, `--resume`, `--sleep-between-items`, `--cool-every` and
`--cool-seconds`, `--out` (default `eval/results/consistency_<label>.json`), `--greedy-from`,
`--regenerate-greedy`, `--store`, `--selector`, `--examples`, `--max-tokens`.

Files: `eval/results/consistency_<label>.partial.jsonl` (header line with the config, then one line
per item; `--resume` refuses a partial file whose config differs), and the final JSON with `summary`
(config, git head, analysis) and `items`.

## Cost and how to run

- Generation: 136 dev items x N samples x about 5 s per answer. N=3 gives 408 calls, about 34 min
  at the measured p50 of 5.2 s. Add about 11 min with `--regenerate-greedy`, plus DB time (small).
  Cooling pauses add wall-clock time.
- Run as one announced GPU job by the orchestrator. Model server up
  (`MODEL=... bash scripts/start_llama.sh`), DB up, then the command above. Then run `--analyze` and
  write the result into `docs/results/` (a new entry; old entries are not edited).
- Do not run on the test split. Thresholds chosen from this run are dev-tuned; any final claim
  needs a test-split run, spent once.

## Limits to read with the numbers

- Retrieved examples are fixed across the samples, so agreement measures sampling noise only, not
  the choice of examples.
- Temperature 0.7 is not the greedy setting. Agreement measures instability under sampling, which
  is a proxy for uncertainty, not a calibrated probability.
- n=136 with about 15-25% wrong answers gives roughly 20-35 wrong items. The AUC interval will be
  wide. Read it together with the Wilson intervals, not as a point estimate.
- Memorisation: the examples come from the training pool (leak-filtered against golden SQL), but
  the greedy and sampled answers can still copy example SQL. High agreement can come from copying,
  not from knowledge. Check the `samples[].sql` text for copying before trusting a high AUC.
- Only correct-vs-wrong by rows. An answer whose rows are right but whose SQL is wasteful still
  counts as correct, as in the eval.
