# 010 Metric shortcut: design and offline evaluation

Status: offline only, no model and no pipeline change. Code: `src/t2sql/retrieval/metric_match.py`.
Tests: `tests/unit/test_metric_match.py` (6 pass).

## What it does

`match_metric(question, dictionary)` scores the question against the 8 metrics (name, synonyms in
the module, description) with the shared `bm25_scores`/`tokenize`. It returns a `MetricMatch`
(metric id, rendered SQL via `render_metric_sql`, score, margin, stated overrides) or None.

Gates, in order: breakdown words (`by`, `per`, `top`, `compare`, ...), extra-constraint words
(`which`, `who`, `not`, `average`, `percent`, ...), best score >= 1.0, margin over runner-up >= 30%
of best, time phrases only where the metric implements them (`this month` for revenue_this_month,
`N days` for churned_customers and active_users). A window is bound only when the question states it.

## Offline numbers (150 golden items, `data/eval/golden/*.yaml`, extra_patterns excluded)

Ground truth: golden SQL and rendered metric SQL both run through `guard_sql` then `run_guarded`,
compared with `results_match`.

| Config | Coverage | Matched | Correct | Precision |
|---|---|---|---|---|
| Shipped (name + synonyms + description) | 16.7% (25/150) | 25 | 9 | 36% |
| Name + synonyms only (`NAME_ONLY=True`) | 16.0% (24/150) | 24 | 10 | 42% |

Run on the 174-item set including `extra_patterns.yaml`: precision 33%.

## Verdict

Not usable as a short-circuit. Precision is about 40%, and a false positive is worse than a miss.
Most false positives are the same failure: a metric word (`open`, `orders`, `revenue`) in a
question that asks for a different filter, such as "invoices still open" or "orders in October
2026". Lexical matching cannot see the missing filter, and the extra-constraint list only fixes
a few cases. Tuning the threshold does not fix it because the top score is already clear.

## How the pipeline would use it (recommendation)

1. Do not short-circuit `graph/pipeline.py` on this matcher.
2. At most, offer the matched metric SQL as a prompt example (`generation/prompt.py`, the same
   builder as training and eval), so the model still writes the final SQL and the Guard still runs.
   Measure it on the dev split before adopting it.
3. A better gate would need a filter-aware check (does the golden/candidate SQL have the same
   WHERE clauses as the metric) or the trained model's own answer, not more word rules.

## Not verified

- Not run through the model. Only the offline golden comparison above.
- Thresholds (1.0 and 30%) were chosen by hand, not swept. Ruled out by the numbers above.
- Test split (17 items) not separated out; all 150 were used, which is fine because nothing is trained here.
