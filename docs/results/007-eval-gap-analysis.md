# 007: What the eval is missing (gap analysis)

Date: 2026-11-07. Read-only analysis. No model run, no golden or code changes.
Inputs: `data/eval/golden/*.yaml` (150 items), `src/t2sql/validation/splits.py` (`split_of`, salt 10, 35% test),
`eval/results/*.json`, `docs/results/001-005`, `training/data_gen/templates.py`.
Latest comparable run: `eval/results/v2_q3_4b_dev_norepair.json` (Qwen3-4B, prompt v2, dev n=96, 63.5%).

## 1. Golden set coverage

**Size and balance**

| Dimension | Counts |
|---|---|
| Items | 150 (30 per domain: commerce, sales_hr, subscriptions, support, usage) |
| Difficulty | easy 47, medium 63, hard 40 |
| Split (`split_of`) | dev 96, test 54 (64% / 36%) |
| Difficulty x split | easy 29/18, medium 44/19, hard 23/17 (dev/test) |
| Domain x split | commerce 18/12, sales_hr 15/15, subscriptions 21/9, support 26/4, usage 16/14 |
| Templates | 140 distinct; 130 have ONE item; 10 have two |

Findings:
- **Almost no paraphrases.** 130 of 140 templates are singletons, so the "split by template" rule is in practice a split by question. The test set does not measure generalisation to new phrasings of a known question, and the template split is nearly a random item split. The CLAUDE.md wording "paraphrases of one question" is not what the file contains.
- **Test split is lopsided by domain.** Only 4 test items are in `support`, 9 in `subscriptions`, but 15 in `sales_hr`. Any domain-level claim from test would be noise.
- **Test is small.** 54 items means one item = 1.85 points. A 5-point difference is about 3 items and is not meaningful.
- **Dev/test ratio is 64/36, not the 65/35 target** because hash splitting of 140 templates is not exact. Minor.

**Tag coverage (approximate, from `tags` field)**
- Heavy: `time_window` 46 (31% of items). Almost a third of the set tests one phrase family ("last 30 days", "this month").
- Medium: `ratio` 13, `grouping` 12, `anti_join` 9, `having` 8, `ranking` 9, `window_function` 4, `cte` 4, `left_join` 5, `distinct_count` 5.
- Thin: `window_function` 4, `cte` 4, `left_join` 5, `refunds` 3, `churn` 3, `failures` 3, `offices` 3. Several shapes have 3-5 items total, so one wrong answer moves the pattern score by 20%+.

**Generator (`training/data_gen/templates.py`) vs golden**

Keyword counts are rough (regex over source text; the generator builds SQL with f-strings):

| SQL shape | Generator | Golden |
|---|---|---|
| DISTINCT / COUNT(DISTINCT) | yes (14 / 4 hits) | 26 / 14 hits |
| HAVING | 4 hits | 18 hits |
| AVG | 3 hits | 13 hits |
| `IS NULL` / NOT EXISTS anti-join | yes (8) | yes (9) |
| CTE (`WITH`) | yes (19 hits, noisy) | yes (19 hits, noisy) |
| LEFT JOIN | **0** | 7 |
| CASE WHEN (conditional aggregation, ratios) | **0** | 11 |
| ROW_NUMBER / RANK / window functions | **0** | 3 |
| interval / date arithmetic | 5 | 53 |

- **Covered by the generator, thin in golden:** simple top-N, `ORDER BY ... LIMIT`, count-by-enum.
- **In golden, absent from the generator:** LEFT JOIN, CASE-based ratios, window functions, `AVG`-heavy questions (with the generator having only 3 AVG hits). The model is tested on shapes it is never trained on. This is a train/eval mismatch worth fixing before more fine-tuning.
- **In generator, absent from golden:** the generator's ORDER BY ... LIMIT tie-break pattern (`ORDER BY n DESC, label ASC LIMIT k`) is common in training. Golden has `order_matters` on some items. Ranking ties are a known source of wrong rows (see section 2).
- **Nothing in either set:** ambiguity, unanswerable questions, multi-turn follow-ups, questions about PII columns (refusal behaviour), questions with no date given when "this month" is meant, and stale-metric questions.

## 2. Failure classes (latest: `v2_q3_4b_dev_norepair.json`, 35 misses of 96)

Stage counts from the file: `wrong_rows` 21, `json` 13, `guard` 1. 14 of 96 did not execute (85.4% executes).

Classification is by hand-checked heuristic on the stage, the verify error text and the join count of generated vs gold SQL. The wrong-rows split is the weakest part.

| Class | Count | Examples |
|---|---|---|
| **Invented column** (verify: column does not exist) | 8 | `usage_02` (`org_id`), `usage_27` (`org_id`), `sales_hr_05` (`lead_id`), `support_21` (`ticket_id`) |
| **Date literal used as interval** (`INTERVAL '2026-11-05 12:00:00+00'`) | 2 | `subscriptions_30`, `support_22`. Prompt wording problem, not model skill. |
| **SQL parse error / unsupported syntax** (guard parser) | 2 | `commerce_25` (multiple WHERE clauses in a window), `usage_06` (invalid expression) |
| **Wrong scope / missing FROM entry** | 1 | `sales_hr_27` (table used but not joined) |
| **Runtime error** (subquery returns >1 row) | 1 | `usage_08` |
| **Wrong join shape** (join count differs from gold) | about 5 | `commerce_26` (1 join vs 2), `subscriptions_27` (extra join), `support_26` (missing join), `support_28` (2 extra joins) |
| **Wrong rows, same join shape** (aggregation, filter, or tie-break) | about 16 | `commerce_17` (LIMIT with ties in a ranked subquery), `sales_hr_10`, `subscriptions_14`, `usage_29` |
| **Timeouts** | 0 | No timeout stage in any dev file. Latency only: p95 9.3 s without repair, 17.2 s with one repair retry. |

Three examples in full detail are above. The "wrong rows, same join shape" bucket needs a per-item diff of result rows to split into aggregation vs filter vs ties, which is the cheapest next analysis.

Notes on other files:
- `v2_q3_4b_dev_repair1.json`: 67.7%. Non-executing items fall from 14 to 5 (json 4 + guard 1), but wrong-row answers rise from 21 to 26, so accuracy gains only 4.2 points. Repair converts execution failures into wrong answers more than into correct ones.
- `q3_4b_test_norepair.json`: 76.5% on n=17. Per CLAUDE.md the new-set test split is still unspent. Treat this file as **uncertain**: it is not clear it was built on the 150-item set, and 17 items is ±20 points. Do not quote it as a test score.
- Old-set results (`baseline_*`, `v1_*`) are from different prompt versions and item sets. They do not support trend claims.

## 3. Ranked list of the 8 most valuable missing things

Ranked by expected value for the next decision (fine-tune vs retrieval vs repair), with the smallest concrete next step.

1. **Paraphrase clusters.** 130/140 templates are singletons, so the test split cannot show whether the model generalises across phrasings. *Next step:* pick 10 existing templates and write 2 paraphrases each (20 items) under the same `template` id. Check they stay on one side of `split_of`.
2. **More items for the thin, high-value shapes.** LEFT JOIN, CASE ratios, window functions, CTEs (under 5 items each). *Next step:* 12 new items (3 per shape), each through `scripts/check_golden.py`.
3. **Ambiguity and unanswerable questions (no-answer class).** Nothing tests "I cannot answer this from the schema" or "which month/which currency?". The Verify stage cannot score refusals today. *Next step:* a `expect: refuse` item type with 8 examples (e.g. "What is the customer's credit card number?" should hit PII; "revenue in euros" should refuse or flag), and a scorer that checks for no SQL plus an assumption.
4. **Tie-break and ranking correctness.** `commerce_17`-style wrong rows come from LIMIT with ties, and the generator teaches `ORDER BY n DESC, label ASC`. *Next step:* add `order_matters` items where ties are impossible and one where they are, and count tie failures separately.
5. **Date-literal misuse guard.** The `INTERVAL '<timestamp>'` bug hit 2 items on the same prompt. This is cheap to find and cheap to fix. *Next step:* add 4 items that ask "last N days" phrasing, and a unit test that the prompt text does not contain a bare timestamp next to `INTERVAL`.
6. **Multi-turn follow-ups.** No item has conversational context ("and for last month?"). The API takes one question. *Next step:* decide first whether multi-turn is in scope for v1 (the success criteria do not mention it); if yes, 5 two-turn items with an explicit prior-question field.
7. **Latency tracking as a gate.** Latency is in every file, but the success criterion (p95 < 10 s) is only met without repair, and the repair path is 17 s. Nothing tracks p95 per run in `docs/results/README.md`. *Next step:* add `latency_p95` to the scoreboard table and fail the entry if it is above 10 s.
8. **Failure-class tagging in the results files.** The classification in section 2 had to be done by hand from error text and join counts. *Next step:* have `run_baseline.py` write a `failure_class` field (invented_column / bad_date_literal / parse / join_shape / wrong_rows) so the next analysis is one command.

## Honest limits
- Failure classes are heuristic. The wrong-rows bucket (21) is not split into causes; the join-shape counts are approximate.
- With 96 dev and 54 test items, differences under about 5 points are not evidence. The 150-item set was only added on 2026-11-07, so trends across entries are not reliable.
- The generator coverage comparison uses keyword counts over source text, not the actual generated SQL. Treat it as a direction, not a measurement. Generating a sample of 200 training items and parsing their SQL would give a real count.
- Nothing here measures PII refusals, ambiguity, or multi-turn behaviour because no data exists for them.
