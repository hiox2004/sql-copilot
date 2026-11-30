# R-A: How execution-accuracy evaluation misleads (Text-to-SQL)

Scope: literature pitfalls of result-based (execution accuracy, EX) scoring, mapped to our setup:
row-comparison scorer (`t2sql.core.result_compare.results_match`), numbers rounded to 2 decimals,
column order ignored, golden set of 214 items on one 36-table PostgreSQL SaaS database.
Items marked UNVERIFIED were not confirmed from a source I could read.

## A. False positives (wrong SQL scored correct)

- **Empty-result coincidence.** Two different queries both return zero rows, so EX passes.
  Source: Fundamental Challenges paper, Sec 6.1 ("two very different queries can both yield empty results"), https://arxiv.org/html/2501.18197v1 ; 25 empty-result Spider queries (about 1%), 21 with wrong labels (Sec 5.1.2), same URL.
  Detect here: count goldens whose gold result has 0 rows (and 1-row results with NULL). Any such item is a weak test; add data-distinguishing rows in a scratch copy (`saas_scratch`) or require non-empty gold. Add a check in `99_checks.sql`-style validation that gold returns >= 1 row.

- **Coincidental filter on a small table.** An extra predicate (e.g., `age < 19`) matches gold only because no row violates it.
  Source: FLEX paper, https://arxiv.org/html/2409.19014v2 ; ESM+/ETM paper (dog-weight MAX vs ORDER BY LIMIT 1 example), https://arxiv.org/html/2407.07313v3
  Detect here: for each golden, run the gold with a predicate removed or flipped on the scratch DB; if results don't change, the item cannot separate the two. Our seed sizes should be checked per table (UNVERIFIED for our numbers).

- **MAX vs ORDER BY ... LIMIT 1 equivalence by luck.** Different queries, same single row.
  Source: ETM paper (above). Detect here: tests where gold is a single scalar or 1-row result.

- **Single-database false positives in general.** EXE/ESM false positive and negative rates reported as 11.3%/13.9% (ESM+ paper) and up to 23.0%/28.9% in another study; test-suite metric reduces them to 0.1%-0.3% FP.
  Source: ESM+/ETM papers, https://arxiv.org/html/2407.07313v3 and https://arxiv.org/html/2409.19014v2 . Numbers are from different datasets and models; not comparable.
  Detect here: we have one DB, so the same risk applies. A cheap audit: run each model-correct item against 2-3 perturbed copies of the DB (see section C).

- **Too-permissive row comparison.** Ignoring duplicates, column order and column affiliation (BIRD's set comparison) raises FP rate. Source: Zhong et al. / ESM+ survey of evaluation choices, https://arxiv.org/html/2407.07313v3 ("applying any relaxation can increase the FP rate"); Fundamental Challenges Sec 6.2 (https://arxiv.org/html/2501.18197v1).
  Detect here: our scorer ignores column order. Check that it also rejects different column COUNTS and that it compares row multisets (duplicates count), not sets. Add unit tests: `SELECT a,b` vs `SELECT a,b,b` must fail; `SELECT DISTINCT` vs plain must fail when duplicates exist.

- **Rounding to 2 decimals as a false positive source.** Two different aggregates (e.g., a sum off by under half a cent per row, or a ratio computed on a different denominator) can round to the same value.
  Source: none found (UNVERIFIED as a measured rate). Detect here: for each numeric golden, compare the unrounded values too; flag items where |gold - pred| < 0.01 but the SQL differs in aggregate function. Also check MRR and revenue items where cents / 100.0 is involved.

- **Scores over-credit when the output is a single guessed column.** When the question has one answer and the model returns a superset of rows that happens to contain it, a set-based check may pass.
  Source: Spider 2.0 evaluation notes (lenient on redundant columns by design), https://arxiv.org/abs/2411.07763 and https://spider2-sql.github.io/ . Detect here: decide explicitly whether extra columns are allowed. Our scorer should reject them unless the golden says so (UNVERIFIED which our scorer does; check `result_compare.py`).

## B. False negatives (correct SQL scored wrong)

- **Column order.** Our scorer ignores this, which is the right call for most items, but BIRD's rules differ and some tasks (ORDER BY with multiple keys) care about order (see next bullet).
  Source: BIRD set comparison description in the ties/order paper, https://arxiv.org/pdf/2310.18538 (UNVERIFIED on exact wording of BIRD's rule; cited via the search summary).

- **Row order when ORDER BY is present but no LIMIT.** Ignoring order is only safe when the query has no ORDER BY. In Spider about 24 samples (~1% of test) use ORDER BY without LIMIT, where a wrong order is wrongly counted correct (FP).
  Source: Fundamental Challenges Sec 6.2 item 1, https://arxiv.org/html/2501.18197v1 .
  Detect here: list goldens with ORDER BY and no LIMIT. If our scorer ignores order for them, these are false positives; if it respects order, that is a false negative risk for ties. Make the scorer compare order only when the gold has ORDER BY.

- **Ties under LIMIT.** A top-k query with a tie at the boundary can legitimately return one or all tied rows. A correct prediction is scored wrong if the gold picks the other tied row. Estimated ~20-23% of dev queries in several benchmarks have this issue (secondary summary, UNVERIFIED primary figure).
  Source: search summary of ties/LIMIT literature, https://arxiv.org/html/2407.07313v3 ; Fundamental Challenges Sec 5.3.2 (335 top-k samples, ~15% of Spider test, https://arxiv.org/html/2501.18197v1).
  Detect here: for every golden with LIMIT, run the gold with LIMIT+1 and LIMIT-1 on the DB. If the boundary value has ties, mark the item tie-sensitive and either remove the LIMIT in the golden (the question should state the tie rule) or compare a tie-tolerant result.

- **Rounding asymmetry.** Gold rounded to 2 dp and prediction at 3 dp (or vice versa) can differ on the last digit, but our scorer rounds both, so the risk is at .005 boundaries and in percent values.
  Detect here: test `ROUND(x,2)` vs `x` on golden numerics; add a unit test for values like 0.125 and 2.675 (Python round-half-even vs SQL round).

- **NULL handling.** NULL = NULL is false in SQL but must match in result comparison; `= 'null'` vs `IS NULL` confusion appears in gold labels. Not addressed by the sources I read for ordering of NULLs in ORDER BY (UNVERIFIED on rates).
  Source: Fundamental Challenges Sec 5.1 (examples of `= 'null'` in gold), https://arxiv.org/html/2501.18197v1 .
  Detect here: unit test that two NULLs in the same column compare equal, and that NULLs in ORDER BY use PostgreSQL default (NULLS LAST for ASC) in both sides.

- **Aliases and expression text.** Pure text-based matching fails; result comparison avoids this but can fail if the column type changes (int vs numeric, date vs timestamptz). PostgreSQL returns `numeric` for SUM over int, which our rounding must treat as a number.
  Detect here: check that result_compare normalises Decimal, int and float before comparing (UNVERIFIED that it does; check code and a unit test).

- **Non-deterministic gold.** A question whose answer depends on sort ties, `random()` or `NOW()` gives different gold results across runs. Source: Fundamental Challenges Sec 6.1 ("comparing against a single candidate result can increase the FN rate"), https://arxiv.org/html/2501.18197v1 . In our repo the rule is no `NOW()` and a pinned date, which removes most of this; check any golden with `random()` or non-deterministic ordering.

## C. Test-suite accuracy (semantic, multi-DB)

- **Method.** Zhong, Yu, Klein (EMNLP 2020), "Semantic Evaluation for Text-to-SQL with Distilled Test Suites": generate many random DBs, distill a small suite that gives high code coverage for the gold query, then compare denotations on all DBs. Abstract: "a tight upper-bound for semantic accuracy efficiently." Source: https://arxiv.org/abs/2010.02840 ; ACL Anthology https://aclanthology.org/2020.emnlp-main.29/
- **Measured error of the Spider metric.** "2.5% false negative rate on average and 8.1% in the worst case" across 21 leaderboard models; 100 disagreements checked manually, method correct in all of them. Source: https://arxiv.org/abs/2010.02840 (abstract).
- **Cost.** Test suites are slower and need DB generation; the ETM/ESM+ work notes this is not scalable for big DBs. Source: https://arxiv.org/html/2407.07313v3 .
- **Detect here / applicability.** Our 36-table DB is a good fit for a 3-5 DB perturbed suite (copies with shuffled IDs, extra rows in key tables, changed boundary values) in `saas_scratch`. Check: for each golden, the gold result must be stable across suite DBs (determinism), and each model-correct answer must agree on all suite DBs. Budget: check run time against the p95 target only for serving, not for eval.

## D. Annotation (gold label) error rates

- **BIRD Mini-Dev:** 52.8% of examples contain annotation errors (263 of 498). Four categories E1 (query vs question logic), E2 (query vs data/schema), E3 (domain knowledge), E4 (ambiguity). Source: Jin et al., "Pervasive Annotation Errors Break Text-to-SQL Benchmarks and Leaderboards," https://arxiv.org/html/2601.08778v3 . Earlier reported rate 32.3% (same source). Correcting 100 random BIRD Dev items changed the leaderboard ranking (rank correlation r_s = 0.32 on corrected set, p = 0.23), same source.
- **Spider 2.0-Snow:** 62.8% of 121 items with public gold SQL (CIDR 2026 version reports 66.1%, same authors). Source: https://arxiv.org/html/2601.08778v3 ; https://vldb.org/cidrdb/2026/text-to-sql-benchmarks-are-broken-an-in-depth-analysis-of-annotation-errors.html
- **Spider 1.0:** Fundamental Challenges reports label errors that drive false negatives; the 25 empty-result queries had 21 wrong labels (see A). Source: https://arxiv.org/html/2501.18197v1 . No overall Spider label-error rate found (UNVERIFIED).
- **Spider 2.0:** 632 problems; best agentic result 21.3% in the abstract (5.7% in body text, a discrepancy to note). Lite and Snow sets 547 examples each. Gold SQL released for prompt design only; maintainers advise against fine-tuning on it. Source: https://arxiv.org/abs/2411.07763 ; https://spider2-sql.github.io/ . The leaderboard notes the metric was revised (2024 fix). Treat leaderboard snapshots as moving targets.
- **Detect here:** our gold is written by hand and verified by execution, which catches crashes and empty results but not E1 (wrong logic) or E4 (ambiguous question). Mitigation: a second-reviewer pass on every golden against the business definitions in `CLAUDE.md`; for each item list the question's ambiguous phrases ("this month", "active", "churned", "big account") and confirm the golden follows the agreed definition. Re-check any golden the model disagrees with on the test split only after reading the gold, never by changing gold to match the model.

## E. Other pitfalls relevant to our eval

- **Dev-set tuning leak.** Tuning on test inflates scores. Our split is by template (frozen hash, `split_of`); keep test untouched until the final run. Source: general practice; no external rate (UNVERIFIED). Detect: `eval/FROZEN.json` check, and count how many times test was run (log it).
- **Memorisation.** Schema-specific training (strategy A) inflates scores on our held-out templates if paraphrases share phrasing. Detect: compare dev score on paraphrases vs. novel phrasings; compare with the schema-agnostic arm later.
- **Small n.** Golden test n=78 means one item is about 1.3 points; a 5-point gain is about 4 items. Report a confidence interval (Wilson or bootstrap), not only the point estimate (general statistics; UNVERIFIED that the literature uses a specific rule here).

## F. Checklist to run against our code (no edits made here)

1. Empty-result goldens: count and flag (A, B).
2. ORDER BY without LIMIT: decide and test order comparison (B).
3. LIMIT ties: LIMIT+1 / LIMIT-1 probe on the scratch DB (B).
4. Duplicates: multiset vs set unit test (A).
5. Column count strictness: unit test (A).
6. Numeric normalisation (Decimal, int, float, numeric) and round-half cases (B).
7. NULL equality unit test (B).
8. Perturbed-DB stability check on a subset (C).
9. Second-review pass for E1/E4 on the 214 goldens (D).

## Sources

- https://arxiv.org/abs/2010.02840 (Zhong et al. 2020; abstract figures)
- https://aclanthology.org/2020.emnlp-main.29/
- https://arxiv.org/html/2501.18197v1 (Fundamental Challenges in Evaluating Text2SQL)
- https://arxiv.org/html/2407.07313v3 (ESM+/ETM)
- https://arxiv.org/html/2409.19014v2 (FLEX)
- https://arxiv.org/pdf/2310.18538 (Evaluating Cross-Domain Text-to-SQL Models and Benchmarks)
- https://arxiv.org/html/2601.08778v3 (Pervasive annotation errors)
- https://vldb.org/cidrdb/2026/text-to-sql-benchmarks-are-broken-an-in-depth-analysis-of-annotation-errors.html
- https://arxiv.org/abs/2411.07763 (Spider 2.0)
- https://spider2-sql.github.io/
