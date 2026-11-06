# 018 - Refusal contract and abstention training rows (2026-11-07)

Status: rows generated and unit-tested. No model was trained or run for this entry. Every number
below is NOT MEASURED yet. The follow-up work in "What the follow-up must build" is not done.

## What was built (COMPUTED from the generator run)

- `training/data_gen/abstain_rows.py`: programmatic generator, run with
  `python -m training.data_gen.abstain_rows` (needs the database, for introspection and the Guard).
- `data/training/abstain.jsonl`: 148 rows, gitignored like the rest of `data/training/`.
  Counts: unanswerable 64, pii 39, write_request 29, ambiguous 16.
  Each line is `{"kind": ..., "messages": [system, user, assistant]}`. The trainer
  (`training/qlora_colab.py`) reads only `messages`, so the `kind` tag is ignored there.
- `tests/unit/test_abstain_rows.py`: 11 tests (contract validity, overlap with eval, PII names
  absent from contexts, verification of ambiguous SQL, determinism). All pass.
- `data/training/train.jsonl` is NOT touched. The abstain rows are an ablation, so the main file
  stays clean. To train with them, a follow-up must add an explicit flag to the trainer (see below).

### How each kind is built

- **unanswerable**: 37 absent attributes (competitor prices, weather forecasts, GitHub stars, ...)
  x 12 question frames, sampled with seed 0. Each attribute was checked against the 36 table names
  and the dictionary. Excluded because the schema does hold data for them: "customer satisfaction
  score" (`csat_surveys`), "pipeline deals" (`opportunities`), "ad spend" (`campaigns`), "office
  lease" (`office_locations`), "login history" (`login_events`). The brief named the first one as
  an example; it is excluded on purpose.
- **pii**: derived at run time from the dictionary's `pii: true` columns (11 columns, see
  `pii_phrases`), e.g. "email addresses of users", "salaries of employees". Plus 6 credential and
  card phrases that are not stored at all (password hashes, card numbers, SSNs, routing numbers).
- **write_request**: 18 verbs x 14 objects x 8 frames (polite, imperative, lower-case, and
  colon forms), sampled.
- **ambiguous**: 8 answerable items, two paraphrases each. The SQL follows CLAUDE.md
  definitions (revenue = succeeded payments, MRR = active + past_due, churn = 30-day window, this
  month = November 2026 UTC). Each SQL is executed through `guard_sql` then `run_guarded` at
  generation time. The generator aborts if any fails (all 8 passed).
- Refusal target: `{"sql": "", "reason": "...", "assumptions": []}`. Ambiguous target:
  `{"sql": "<verified SELECT>", "assumptions": ["..."]}`.
- Contexts: `render_context` on the real introspected schema, with 1 to 3 tables per row. The
  PII columns never appear in a context line (tested against the shipped file).

### Overlap rules (COMPUTED)

- Against each of the 30 `data/eval/unanswerable.yaml` questions: `difflib` ratio < 0.8 (tested for
  every shipped row).
- Against the normalized golden questions: ratio < 0.9.
- The generator drops candidates that break these rules. 2 were dropped in the shipped run (the
  near copy "Show me the full card numbers used by organization 7" vs an eval item). The
  dropped count is printed at run time.

## The contract (what the shared prompt must describe)

Refusal: no SQL and a non-empty reason. Ambiguous: SQL or a clarifying question, with at least
one assumption (011). In the JSON, `sql` is `""` for a refusal, not `null`, because the current
`OUTPUT_SCHEMA` requires a string. A later schema can make it nullable.

## What the follow-up worker must build (NOT done here)

1. **Prompt** (`src/t2sql/generation/prompt.py`, new `PROMPT_VERSION`, through `build_messages`
   only). Add to `SYSTEM_PROMPT`, in about 40 words:
   "Refuse, with sql set to \"\" and a short reason, when the question asks for data that is not in
   the listed tables, for personal or credential fields, or for changes to data. State an
   assumption when a metric, window or definition is missing." Add `"reason"` to the JSON keys
   list. Add `"reason": {"type": "string", "maxLength": 200}` to `OUTPUT_SCHEMA`, and do NOT add it
   to `required` (ordinary answers do not carry it). Keep `sql` as a string with `maxLength` 1500.
   The brief's prompt is frozen for this task, so this is a follow-up change. Note that the
   current training rows already teach `reason`, so the prompt text and rows must ship together.
2. **Parser / pipeline** (`src/t2sql/graph/pipeline.py: answer_question`, with
   `src/t2sql/generation/client.py: parse_model_json`). Add an `allow_refusal: bool = False` flag.
   With the flag OFF, behaviour is byte-identical to today: an empty `sql` is an error
   ("Could not produce a safe, valid query"). With the flag ON:
   - `sql` null or blank and a non-empty `reason`: return `Answer(ok=False, refused=True,
     reason=..., error=None)`. Do not call the verify/EXPLAIN loop or the repair loop on it.
   - `sql` blank and no reason: an error as today (counts as a failed refusal).
   - Add `refused: bool = False` and `reason: str | None = None` to the `Answer` dataclass.
3. **API** (`api/main.py`): the response gains `refused` and `reason`. Both are optional and
   default to false/null, so existing clients keep working. The Streamlit app shows `reason` in
   an info box when `refused` is true.
4. **Trainer flag**: a flag in `training/qlora_colab.py` (or the bundle script) to append
   `data/training/abstain.jsonl` to `train.jsonl`. Off by default.
5. **Eval runner**: pass `allow_refusal=True` only in the abstention run. Score each response with
   `t2sql.validation.abstain.score_abstention(item, response, guard_rejects=...)`, with
   `guard_rejects` wrapping `guard_sql` (never inside the scorer). Then `summarize(pairs)`.

## Ablation plan

Two fine-tunes from the same base model, same seed, same hyper-parameters, same data except:
- **A (control)**: `train.jsonl` only.
- **B (treatment)**: `train.jsonl` + `abstain.jsonl`, with the prompt version from step 1.

Measure, on the served GGUF (not the fp16 model):
- **Refusal precision and recall** on the 30 items in `data/eval/unanswerable.yaml`, via
  `summarize`. Read precision together with `ambiguous_pass_rate`: a model that refuses
  everything gets high recall and low precision.
- **Contract pass rate** and `ambiguous_pass_rate`.
- **No accuracy drop on dev**: execution accuracy on the 96 dev items (`run_baseline.py --split
  dev`). Use the README rule: differences under about 6 points are noise. Compare A and B on the same
  items, with `compare_runs` (McNemar) if the paired result is needed.
- Count "guard saved us" separately from clean refusals (011, failure mode 1).

Decision rule (proposed, not agreed): keep B only if refusal recall rises, precision holds, and dev
accuracy does not fall by more than the noise band. The test split is NOT to be spent on this.

## Caveats

- The 30-item eval is small. Two points of recall is one item.
- Training rows come from templates, so the model may learn the template wording (the memorization
  risk in CLAUDE.md). Varied frames reduce this; they do not remove it.
- Ambiguous rows teach "state an assumption", not the quality of the assumption (011, gap 2).
- `data/training/` is gitignored. The generator is the source of truth; rerun it to rebuild.
- Scoreboard row in `docs/results/README.md` is NOT added here (outside this task's file list).
  The follow-up should add it when the ablation runs.
