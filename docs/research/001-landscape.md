# 001 - Landscape of schema-grounded text-to-SQL (2026-11-07)

Method: about 17 web searches (standard mode). Only search-result snippets were read; I did not open full papers. Anything marked **[unverified]** came from a secondary source or a figure I could not tie to a primary table. Gains from other benchmarks (Spider, BIRD) are flagged: our database is a single 36-table SaaS schema, so absolute numbers do not transfer. Treat them as direction, not forecast.

Our state (from CLAUDE.md): Qwen3-4B Q4, prompt v2, dev n=96: 63.5% no repair, 67.7% with 1 retry (p95 17 s); hard questions 35%; ~25% of failures were invented columns (older 1.5B baseline); retrieval recall@6 0.964; 1200 synthetic train rows; QLoRA planned; p95 target < 10 s.

## 1. Techniques

**T1. Retrieved question-SQL examples (Vanna style, DAIL-SQL example selection)**
- Source: Vanna ([PyPI](https://pypi.org/project/vanna/), [Vanna blog](https://medium.com/vanna-ai/how-vanna-works-how-to-train-it-data-security-8d8f2008042)); DAIL-SQL ([arXiv 2308.15363](https://arxiv.org/pdf/2308.15363v3)).
- What: Vanna embeds DDL, documentation and verified question-SQL pairs, retrieves the top ~10 items into the prompt (a secondary source says 10). DAIL-SQL picks few-shot examples by question and SQL-skeleton similarity and strips cross-domain noise; about 1600 tokens per question on Spider dev.
- Gain: DAIL-SQL (GPT-4) 83.1 dev / 86.2 test EX on Spider, 86.6 with self-consistency (README/paper). The paper's own ablation of example selection alone: not found. Different benchmark and a much bigger model.
- 4 GB cost: low. Embedding lookup is cheap; the cost is prompt tokens (prefill time on a 4B model). Cap at 2-3 examples.
- Fit: HIGH. CLAUDE.md already lists "retrieved examples" as the next lever. The 150 golden items are the natural pool, but they are also the eval set: examples must come from train-split templates only (or the synthetic 1200 rows), never from the dev/test templates, or the score is leakage.

**T2. Semantic layer / verified queries / metric definitions (Snowflake Cortex Analyst, Databricks Genie)**
- Source: Snowflake [engineering blog](https://www.snowflake.com/en/blog/engineering/snowflake-cortex-analyst-behind-the-scenes/) and [verified query docs](https://docs.snowflake.com/en/user-guide/views-semantic/verified-query-repository); Databricks [Genie tuning docs](https://learn.microsoft.com/en-us/azure/databricks/genie/tune-quality).
- What: a human-curated semantic model (logical tables, metrics, synonyms) plus a repository of verified question-SQL pairs; Genie adds parameterized "trusted" example queries and a benchmark mode that scores answers by comparing result sets with a reference SQL.
- Gain: Snowflake claims >90% on real use cases and ~2x over single-shot GPT-4o (vendor claim, methodology not shown). A GitLab write-up (ZenML, third party) reports 60% proof of concept to 85-95% simple / 75% complex, crediting the verified-query feedback loop **[single secondary account]**.
- 4 GB cost: none at runtime if done as lookup.
- Fit: HIGH and mostly done. Our `data/dictionaries/saas.yaml` (8 metrics with SQL) is this idea. Missing piece: a metric/verified-query short-circuit (match question to a metric, fill parameters, skip the model) and using the metric SQL as retrieved examples. Genie's benchmark-compare-results practice matches our `results_match` scoring.

**T3. Schema linking by column-level retrieval plus pruning, with a full-schema fallback**
- Source: CHESS ([arXiv 2405.16755](https://arxiv.org/abs/2405.16755)), RSL-SQL ([arXiv 2411.00073](https://arxiv.org/html/2411.00073v1)), Feather-SQL ([arXiv 2503.17811](https://arxiv.org/pdf/2503.17811)), RESDSQL ([AAAI 2023](https://ojs.aaai.org/index.php/AAAI/article/view/26535)).
- What: CHESS prunes columns, then tables, then a final column set (usually under ten columns). RSL-SQL generates from both the full and the pruned schema and picks between them, citing that pruning can drop needed items (reports 94% strict recall with 83% fewer columns). Feather-SQL (aimed at small models): linking was the largest contributor, pruning next (it says schema pruning collectively accounts for over 25%; I read this from a summary). RESDSQL ranks schema items for the encoder.
- Gain: BIRD, different benchmark; exact deltas not verified.
- 4 GB cost: low if linking is embedding/BM25 (ours); high if it needs extra LLM calls (CHESS, Feather-SQL use several).
- Fit: MEDIUM. Table-level recall@6 is already 0.964 and our own baseline showed perfect retrieval barely helped (52% vs 54%). The remaining miss is columns: ~25% invented columns suggests column-level hints (show only the columns of retrieved tables with types, mark the relevant ones) rather than more table retrieval.

**T4. Value / cell-content retrieval**
- Source: CodeS ([arXiv 2402.16347](https://arxiv.org/pdf/2402.16347)): BM25 index (Lucene) over database values, then longest-common-substring match on the top hits only. CHESS: LSH + vector retrieval, reported about +5% in its ablation (BIRD). E-SQL ([arXiv 2409.16751](https://arxiv.org/pdf/2409.16751)): BM25-ranked values, 10 per column. Alpha-SQL: LSH values with edit and semantic thresholds.
- Gain: CHESS ~+5% on BIRD (the module also covers context retrieval, not only values).
- 4 GB cost: low (CPU index).
- Fit: MEDIUM-HIGH for low-cardinality enumerated columns (status, plan, channel, country). The wrong-literal error ('Enterprise' vs 'enterprise') is likely a real share of our hard-question failures. CONSTRAINT: CLAUDE.md says never index row data or personal data. So index only distinct values of columns explicitly whitelisted as categorical and `pii: false` (enum-like, small cardinality), or better, put the enum values into the dictionary. I did not find a source that gives a safe policy for value exposure (LangChain's sample-rows tool shows raw rows by default, which we should not copy).

**T5. Execution-guided candidate selection (self-consistency by result, MBR)**
- Source: Query and Conquer ([arXiv 2503.24364](https://arxiv.org/pdf/2503.24364)), CSC-SQL ([arXiv 2505.13271](https://arxiv.org/html/2505.13271v2)), SLM-SQL ([arXiv 2507.22478](https://arxiv.org/html/2507.22478v1)), XiYan-SQL ([arXiv 2507.04701](https://arxiv.org/abs/2507.04701)).
- What: sample N SQLs, execute, group by result table, pick the biggest group (voting) or a similarity-weighted pick (MBR with a cell-recall measure). CSC-SQL then merges the top two groups with a revision step. XiYan adds a fine-tuned selector; a 2025 paper reports 10-20 points between random and oracle selection on BIRD dev, so selection is the bottleneck **[summary only]**.
- Gain: CSC-SQL +0.72 to +5.54 over plain self-consistency on BIRD dev; Query and Conquer says small models (Qwen2.5-Coder-7B, 10-20 samples) can match much larger ones. SLM-SQL: 1.5B model 67.08 BIRD dev with SFT + RL + corrective self-consistency. All BIRD, not ours.
- 4 GB cost: HIGH for our latency budget. N samples multiplies generation time; our single call is already several seconds and p95 is 17 s with one retry. Possible only with llama-server parallel slots and short outputs, and VRAM for extra KV caches is tight on 4 GB.
- Fit: LOW-MEDIUM now. Candidate: N=3 with temperature, only triggered when the first answer fails EXPLAIN or returns 0 rows / errors (use as the repair path instead of a sequential retry). Evaluate cost before adopting.

**T6. Error-repair loops (DIN-SQL self-correction, execution-guided refinement)**
- Source: DIN-SQL ([arXiv 2304.11015](https://arxiv.org/pdf/2304.11015.pdf)): decomposition, schema linking, complexity-adaptive prompting, self-correction; reports 85.3 Spider test, 55.9 BIRD test with GPT-4 (self-correction ablation not read). A 2024 ACL Findings paper reports +12.41% average EX from question rewriting plus execution-guided refinement on DAIL-SQL using GPT-3.5 across four benchmarks.
- Gain: ours is measured: +4.2 points for 1 retry (63.5 to 67.7), about 7 s per retry.
- 4 GB cost: high latency per retry.
- Fit: already built. Improvement is to make it cheaper: fix common errors deterministically before calling the model (see Spec 3).

**T7. Fine-tuning on synthetic, execution-verified data (OmniSQL, SLM-SQL, SQLCoder)**
- Source: OmniSQL ([arXiv 2503.02240](https://arxiv.org/pdf/2503.02240), [HF 7B](https://huggingface.co/seeklhy/OmniSQL-7B)): SynSQL-2.5M dataset, 7B/14B/32B models. Defog SQLCoder ([HF](https://huggingface.co/defog/sqlcoder-7b-2)): CodeLlama-7B fine-tune, evaluated on their PostgreSQL SQL-Eval.
- Gain: OmniSQL-7B averages 61.2% vs 52.8% for its Qwen2.5-Coder-7B-Instruct base across benchmarks (+8.4, greedy). OmniSQL-32B 67.0% BIRD dev with majority voting. The 7B BIRD dev number I could not tie to a primary table **[unverified]**. SQLCoder training recipe for the 7B-2 model was not found; for SQLCoder2 15B, 20,000+ human-curated questions over 10 schemas.
- 4 GB cost: training on Colab (fine), serving the same Q4 GGUF.
- Fit: HIGH, this is our plan. Lessons: execution-verify every training row (we do for golden; do it for the 1200 synthetic rows too), diversity of templates matters more than count, keep train/test split by template (already), and evaluate the quantized GGUF actually served. Note OmniSQL is a 7B model; running it on 4 GB would need Q4 and CPU offload, probably too slow. I did not test.

**T8. Unanswerable / ambiguous question handling (abstention)**
- Source: TrustSQL ([paperswithcode](https://www.paperswithcode.com/paper/trustsql-a-reliability-benchmark-for-text-to), arXiv 2403.15879), PRACTIQ ([arXiv 2410.11076](https://arxiv.org/pdf/2410.11076v1)), TriageSQL, Query Carefully ([arXiv 2512.21345](https://arxiv.org/pdf/2512.21345)).
- What: benchmarks that score the model for saying "cannot answer" and penalize confident wrong SQL. Query Carefully: best setup 0.8 detection accuracy on 80 no-answer questions, near-perfect on structural categories, weak on missing-value ones.
- Gain: not an accuracy gain; a reliability one.
- 4 GB cost: low (extra output field or a classifier-less heuristic).
- Fit: MEDIUM. Our JSON output already has `assumptions`. Add `answerable` + `reason` and about 20 unanswerable golden-style questions (asks for columns we do not have, PII requests). Overlaps with the red-team set.

**T9. Evaluation practice: execution accuracy plus test-suite accuracy**
- Source: Zhong, Yu, Klein ([arXiv 2010.02840](https://arxiv.org/pdf/2010.02840)); LLM equivalence ([arXiv 2506.09359](https://arxiv.org/pdf/2506.09359)); Genie benchmarks (above).
- What: single-database execution can credit a wrong query that coincidentally matches the gold result (false positive). Test suites run on several databases built for coverage. Exact match under-counts (2.5% false negatives on average, 8.1% worst case). Single-DB execution still correlates 97.9% (Kendall tau) with test-suite accuracy for model ranking.
- 4 GB cost: none (CPU/Postgres).
- Fit: MEDIUM. We already score result rows, which is right. Cheap upgrade: run each golden gold/pred pair also against `saas_scratch` re-seeded with a different random seed or perturbed values (infra/scripts/restore_db.sh exists) and require both to match. Matters most for small-answer questions (counts, single numbers, empty results).

**T10. Multi-stage agents (LlamaIndex / LangChain SQL agents, Spider 2.0 agents)**
- Source: LangChain [SQL agent docs](https://docs.langchain.com/oss/javascript/langchain/sql-agent/index.html) and third-party guidance ([hoop.dev](https://hoop.dev/blog/langchain-sql-agent-on-postgresql-limiting-what-it-can-execute)); Spider 2.0 ([arXiv 2411.07763](https://www.alphaxiv.org/abs/2411.07763v2)). I did not search LlamaIndex specifically and found nothing on it; treat as unverified.
- What: tool-using loops (list tables, get schema + sample rows, run query, fix). Spider 2.0: best o1-preview agent solved ~17% (v1) / 21.36% (v2) of 632 enterprise workflow tasks, vs 91.2% reported on Spider 1.0. Third-party advice: read-only role is what actually enforces safety, but read-only does not stop reading sensitive columns or calling functions (Postgres function EXECUTE defaults to PUBLIC), and LIMIT should be enforced in code, not only the prompt.
- Fit: LOW for the agent loop (many sequential LLM calls = latency). The safety advice is already covered by our Guard; one new item to check: revoke EXECUTE on dangerous functions from PUBLIC for the read-only role, and column-level GRANTs excluding `pii` columns (see Spec 6).

## 2. Ranked "do next" (sized for a cheap worker agent)

**Rank 1. Retrieved few-shot examples from train-split templates.**
Build `src/t2sql/retrieval/examples.py`: embed the `question` of every train-split golden item (use `t2sql.validation.splits.split_of`, exclude dev and test) plus the verified synthetic rows, reusing the existing embedding model and index code. At query time return the top 3 by cosine similarity, deduplicated by template, and render them as question/SQL pairs inside the existing context text (`render_context`, bump `PROMPT_VERSION` to v3; update the single prompt builder only). Add a hard assertion in a unit test that no returned example's template is in dev/test. Evaluate with `run_baseline.py --split dev` with and without examples, no repair, and log it as a new `docs/results/` entry. Stop condition: if dev improves less than 2 points or p95 grows by more than 2 s, report and do not enable by default.

**Rank 2. QLoRA run on execution-verified data, evaluated on the served GGUF.**
Before training, run every one of the 1200 synthetic rows through `guard_sql` and `run_guarded` against the DB, drop rows that error, return 0 rows (unless intended), or exceed 100 rows, and report the kept count by template. Train/test split by template only. Train the Qwen3-4B adapter on Colab with the same `build_messages` prompt format, merge, quantize to Q4_K_M, serve with `start_llama.sh`, and score dev with `run_baseline.py --split dev`. Report accuracy by difficulty and the invented-column rate. Do not touch the test split until dev shows a gain. (OmniSQL's gain comes from large verified data; our 1200 rows are small, so expect memorization risk per CLAUDE.md.)

**Rank 3. Deterministic pre-repair: column and literal fixer before the model retry.**
In `validation/verify.py` / `graph/repair.py`, when EXPLAIN fails with "column X does not exist", use sqlglot to find the offending identifier, then fuzzy-match it (edit distance and token overlap, plus the dictionary's column descriptions) against columns of the tables the query already uses. If exactly one candidate scores above a threshold, rewrite it and re-run EXPLAIN without calling the model. Only fall back to the model retry if the rewrite fails. Measure: share of failures auto-fixed, accuracy on dev, and p95. Goal: capture most of the +4 points of repair at near zero latency. Keep the retry cap at 2 and the Guard order unchanged.

**Rank 4. Categorical value hints from the dictionary.**
Extend `data/dictionaries/saas.yaml` generation (scripts/draft_dictionary.py) to add `values:` for columns that are enum-like (distinct count <= 20) and not `pii: true`, e.g. status, plan, channel. Add the field to the strict models in `core/dictionary_models`, and show values for retrieved columns only in `render_context`. No free-text or personal columns, no row sampling. Add a unit test that any column with `pii: true` never carries values, and a dictionary-vs-DB integration check that every listed value exists. Evaluate on dev, looking at errors involving wrong literals.

**Rank 5. Metric short-circuit and metric SQL as examples.**
In the pipeline, before generation, score the question against the 8 metric names, synonyms and descriptions (embedding plus BM25, already available). If the best score is above a tuned threshold and parameters can be filled (window days, plan), render the metric via `core/metric_render.py` and run it through `guard_sql` then `run_guarded` without the model; otherwise include the metric SQL in the prompt as a retrieved example. Add golden items that hit metrics and report accuracy and latency with this on and off. Keep a kill switch in `Settings`.

**Rank 6. Test-suite style evaluation plus an abstention set.**
(a) Add `scripts/check_golden_variants.py`: for each golden item, run gold and prediction on `saas` and on a perturbed scratch DB (re-seed `saas_scratch` with different values via the existing restore script, never `NOW()`), and report items whose gold results are identical across variants (weak tests: likely to give false positives). (b) Add 20 unanswerable questions to the eval set (missing columns, PII requests, future dates) with an `answerable: false` flag and a score for correct abstention; add `answerable` and `reason` to the JSON output schema only once (a) and the set exist. Log in `docs/results/`.

## 3. Not worth doing for us

- **Large-N sampling with selection models (XiYan-SQL style, CHASE-SQL style).** The selection and ensemble methods reached 72-76% on BIRD with large models and many calls; with a 4B model at ~7 s per call the latency target (<10 s p95) is impossible. Revisit only for an optional "slow, careful mode".
- **Multi-agent decomposition (DIN-SQL, CHESS full pipeline, Spider-Agent loops).** Several sequential LLM calls per question; CHESS reports 83% fewer calls than rival systems yet still uses several. Not affordable on this hardware, and our schema is only 36 tables.
- **Heavy schema pruning with LLM linking.** Table recall is already 0.964 and perfect retrieval barely helped in our baseline. RSL-SQL shows pruning can lose needed columns.
- **Switching to OmniSQL-7B / SQLCoder-7B.** 7B at 4 GB VRAM means offload and slow decoding, and neither was trained on our dialect-and-schema conventions (SQLCoder was tested on PostgreSQL, but its 7B-2 training data is undocumented in what I found). Our own bake-off already chose Qwen3-4B.
- **Vanna as a dependency, or Snowflake/Databricks products.** Needs hosted or different infrastructure and gives less control over Guard ordering; copy the ideas (retrieved verified pairs, metric definitions) instead.
- **LLM-judge equivalence scoring.** Adds nondeterminism and an extra model call to evaluation; result-set comparison across a perturbed DB gets most of the benefit (T9).
- **Spider 2.0 / BIRD-scale benchmarking.** Wrong problem size (very long multi-step workflows on cloud warehouses); the numbers (about 21% best agent) tell us nothing about a single schema.
- **LangChain-style "sample rows in prompt".** Violates the no-row-data/PII rule.

## Caveats
All gains above are as stated in the search summaries; none were re-verified against the paper tables. The BIRD numbers use very different model sizes (GPT-4 class to 7B) and databases, so they bound what is possible rather than predict our result. No search was run on LlamaIndex, so no claim about it is made.
