# 005 - Training data recipes for small text-to-SQL, and a Data v3 spec

Date 2026-11-07. Research agent. Labels: VERIFIED = read in the primary paper (arXiv HTML), SECONDARY = search snippet or citing paper only, NOT FOUND = looked, absent. No number below is invented; "my proposal" marks my judgement.

## 1. What published recipes say

### OmniSQL / SynSQL-2.5M (VERIFIED, https://arxiv.org/html/2503.02240v1, first 100k chars read)
- Questions are made by SQL-to-question back-translation: the LLM first explains the SQL, then writes a question in a sampled style, with column names and descriptions as context.
- Nine styles: formal, colloquial, imperative, interrogative, descriptive, concise, vague, metaphorical, conversational. Vague and metaphorical ones get synthesized external knowledge to clarify intent.
- Question filter is consistency by embedding: sample several candidate questions, embed, keep the one with the highest mean cosine to the others. A true SQL-to-question-to-SQL round trip: NOT FOUND in the part read.
- SQL filters: rules drop non-SELECT; execute and drop syntax errors/timeouts; mask values and keep one query per template (template dedup); majority vote over execution results picks the CoT solution (8 candidates, temp 0.8).
- Complexity: 4 levels (simple, moderate, complex, highly complex), exact proportions NOT FOUND. Averages 1.75 joins, 1.49 functions, 57 tokens.
- Inputs include column descriptions, 2 sample values per column, and question-relevant values.
- CoT output: "CoT-enhanced Spider+BIRD" 58.5 vs 54.9 original (avg, greedy). Data-size ablation (20-100%) only in a figure; values NOT FOUND. Scale is 2.5M rows over 16k DBs, so it says nothing about 1k-10k rows on one schema.

### Arctic-Text2SQL-R1 (VERIFIED, https://arxiv.org/html/2505.20315)
- Filtering: drop samples whose gold SQL returns empty (about 1,400 BIRD and 1,700 Spider samples) and any over 5 s. Model-based filter on synthetic data: keep a query only if at least 1 of 10 samples (temp 1.0) from Qwen2.5-Coder-32B is correct.
- Table 4, 14B BIRD-dev/Spider-test: BIRD+Spider 64.9/86.8; plus unfiltered synthetic 64.6/86.4 (no gain); plus filtered synthetic 66.5/88.3. Unfiltered LLM-augmented BIRD 62.5/86.1 (worse); filtered 64.9/86.8 (no gain; authors say augmentation largely failed).
- Lesson: unfiltered synthetic data is neutral to harmful; filtering is what turns it positive. This is RL (GRPO), no SFT-only baseline, no direct-vs-CoT comparison (NOT FOUND). Training code/data pipeline release: SECONDARY (one summary says not released).

### SENSE (VERIFIED, https://arxiv.org/html/2408.03256)
- Strong data: GPT-4 writes domain+schema+question+SQL, steered away from over-represented domains, at chosen difficulty Easy/Medium/Hard; 8,216 examples over 503 DBs (about 16 per DB). Removing it drops BIRD-dev to 22.5 (7B).
- Weak/error data via preference learning (small model outputs, execution-match = positive, mismatch = negative): +1.9 BIRD for 7B (51.8 vs 49.9), +2.6 for 13B (55.5 vs 52.9); Spider-dev EX gain 0.1-0.9. Modest. Data-size ablation NOT FOUND. OmniSQL criticizes SENSE's question-first generation as yielding wrong SQL (SECONDARY, from search summary).

### CodeS (VERIFIED, https://arxiv.org/html/2402.16347, first 100k chars)
- New-domain data: 30 seed annotated samples grew to 4,901 / 5,427 training rows. Two directions: question-to-SQL (LLM invents new questions from seeds, shuffled seed order, high temperature, then writes SQL) and SQL-to-question (75 Spider SQL templates filled with the new schema, then LLM rephrases the templated questions).
- EX on the new DBs (Bank / Aminer): 3-shot 61.5 / 43.3; SFT on Spider 11.0 / 27.8; SFT on augmented data 71.4 / 51.5. This is the closest analogue to our setup (template + LLM rephrase for one new schema) and it beat few-shot by +9.9 / +8.2. No isolated ablation of augmentation; filtering NOT FOUND. Schema augmentation: only slot filling.

### Think2SQL (VERIFIED, https://arxiv.org/html/2504.15077v5)
- Only 1,142 distilled examples (913 train / 229 val), R1 traces, Qwen2.5-Coder 3B and 7B, BIRD-dev weighted EX. Direct SQL (no trace): 0.427 (3B), 0.443 (7B); with reasoning: 0.460, 0.494; base models 0.382, 0.476.
- So 913 rows moved 3B by +4.5 points (direct) but the 7B direct SFT went BELOW base (0.443 vs 0.476; authors guess overfitting). Reasoning won by +3.3 / +5.1 points. Latency: NOT FOUND; 75th pct trace length 509-869 tokens (a 4B on a 4 GB GPU would add roughly 10x tokens, my estimate; not measured).

### Others (SECONDARY only)
- DTS-SQL (https://arxiv.org/abs/2402.01117): fine-tune schema-linking then SQL generation separately; "3-7%" gain per a review, unverified. Our retrieval already plays the schema-linking role.
- JOLT-SQL (https://arxiv.org/pdf/2505.14305): title mentions "confusion-aware noisy schema sampling" (distractor-style schema noise during training); not read.
- Dr.Spider (https://arxiv.org/html/2301.08881v2): 17 perturbations (3 DB, 9 NLQ, 5 SQL test sets, ~15K examples); all models drop significantly under DB and NLQ perturbation. Not read beyond snippet; use its idea (perturbed-wording test sets) for our held-out measure.
- LIMA (https://arxiv.org/pdf/2305.11206): 1,000 curated examples can suffice for style/format behaviour (SECONDARY snippet; general LLM, not SQL).
- Not found: any paper giving a clean learning curve at 1k-10k rows for single-schema text-to-SQL, or a measured benefit of table/column order shuffling or distractor tables from a primary source I read. NOT FOUND, treat as hypotheses to test.

## 2. Answers to the questions
1. Size vs gain: no verified single-schema learning curve. Evidence points: ~1k rows already moves a 3B (Think2SQL), 5k LLM-rephrased template rows beat few-shot by ~8-10 EX points on a new schema (CodeS), filtered synthetic beats unfiltered (Arctic). Plan to measure our own curve.
2. Back-translation vs templates: published pipelines use SQL-first then verbalize (OmniSQL, CodeS). Guarantees correct SQL because SQL is executed first. Fits us: our verified SQL is the anchor.
3. Style diversity: OmniSQL's 9-style list is the only concrete taxonomy verified. Persona/typos/abbreviation effects: NOT FOUND (add as my proposal; Dr.Spider-style NLQ perturbations exist as test idea).
4. Schema-side augmentation: no verified result. Cheap and free for us, so do it as an ablation, not a belief.
5. Difficulty: OmniSQL 4 levels, SENSE 3; proportions NOT FOUND. Our baseline says hard questions are 35% EX, so oversample hard (my proposal).
6. Filtering: execution (drop errors, timeouts, non-SELECT, empty results, template dedup) VERIFIED across OmniSQL and Arctic. Self-consistency VERIFIED in two forms: embedding agreement for questions (OmniSQL), and a stronger model must solve it (Arctic).
7. Repair pairs: SENSE error-data gave +1.9 to +2.6 BIRD, but via preference learning, not SFT repair pairs. SFT repair-pair benefit: NOT FOUND.
8. Direct vs CoT: CoT beat direct by +3 to +5 points on 3B/7B (Think2SQL, tiny data) and +3.6 in OmniSQL (avg). Latency cost unmeasured for us; our p95 target is 10 s and the 4B already hits 17 s with one retry, so keep JSON-direct as the default and test a short CoT field as an ablation only.
9. Evidence/definitions: OmniSQL gives descriptions + sample values + relevant values in the prompt. We already put dictionary metrics in context; keep them in the training prompt (same builder).

## 3. Risks specific to us and mitigations
- Memorising one schema: this is the goal of strategy A, but it also means invented-column errors are reduced by memorising names, not by reading context. Mitigation: schema-shuffled variants (category C) plus the rename/shuffle probes below, to check the model still reads the context.
- Template leakage: split by template (already done); extend to "SQL skeleton" (OmniSQL masks values and keeps one per template). Dedup on normalized SQL with literals masked, group split by that key.
- Phrasing overfit: the train questions share template wording. Arctic shows unfiltered augmentation is neutral, so use filtered LLM paraphrases and cap per-SQL copies. Measure: build a PARAPHRASE-HELD-OUT validation set = 150-200 train-distribution SQLs (template-held-out from training) re-verbalized by a different style/seed than training; plus the 214 golden. Gap between template-phrased val and paraphrase val = phrasing overfit. Gap between golden and paraphrase val = residual style shift.
- Memorisation probe: (a) rename one table/column in prompt and DB view and check whether accuracy collapses; (b) shuffle column order; (c) loss on train vs paraphrase-val. These are my proposals, not verified protocols.
- Forgetting JSON format: keep 100% of rows in the exact JSON output shape; mask loss to the response only (already in training/masking.py); check JSON parse rate on every eval. Keep LoRA rank/LR modest; 7B direct SFT regressing below base in Think2SQL (VERIFIED) is a warning, so always compare to the untuned base on the same eval.
- Class imbalance: coverage report 015 shows 16 enum values and 3 booleans never used, window/case patterns at zero. Fix by quota per (pattern x table) cell, not by raw count.

## 4. Data v3 spec (my proposal, sized for local overnight generation)
Target ~4,000 rows (about 3x current 1.2k); a learning curve decides whether to go further. Local generator calls: about 3-5 s each, so 6,000 calls is about 6-8 h; fine overnight. Run the 4B (better phrasing) for verbalization; the 1.5B only for cheap pre-filtering.

| Category | Rows | % | How |
|---|---|---|---|
| A. Template-verified (existing 1.2k, deduped, plus coverage fill: window, case, 16 enum values, 3 booleans, 3-table joins) | 1,300 | 33 | execution-verified, non-empty, <=100 rows |
| B. LLM-verbalized paraphrases of verified SQL (SQL-first; each verified SQL gets 2-3 questions in OmniSQL-style styles, plus persona/typo/abbrev variants) | 1,300 | 33 | see filters |
| C. Schema-shuffled variants (same rows as A/B with context column/table order shuffled, distractor table added, 1-2 irrelevant tables dropped from non-needed set) | 600 | 15 | no new SQL, only prompt context change; never drop a needed table |
| D. Repair pairs (bad SQL from baseline failures + engine error + fixed SQL) | 400 | 10 | only if the repair loop is used in serving; else 0 |
| E. Hard-negative/ambiguity (similar questions needing different SQL: tie-break, "active" vs "paying", "this month") | 300 | 8 | oracle SQL; assumptions field filled |
| F. Abstention (optional ablation arm, off in the main run) | 100 | 2 | train A-E with and without F |

Enforce difficulty mix inside A+B: roughly 35% easy, 35% medium, 30% hard/multi-join (my proposal; baseline hard accuracy is 35%).

Style mix for B (use OmniSQL's list as the pool; weights are my proposal): colloquial 25, concise 20, formal 15, imperative 10, interrogative 10, vague-with-definition 10, typos/abbreviations 10. Cap at 3 questions per SQL; max 40% of B from one style.

Filters, in order:
1. SQL: Guard passes, executes within 5 s, non-empty, deterministic (run twice), no PII columns, no NOW().
2. Dedup SQL by literal-masked normalized form; cap rows per skeleton (e.g. <=8) so templates cannot dominate.
3. Question: generate k=4 candidates, embed, keep the 2 closest to the mean (OmniSQL rule, VERIFIED) and drop pairs with cosine > 0.95 to an existing question; drop questions that copy column names verbatim more than 70% of tokens (anti-leakage; my proposal).
4. Round-trip consistency (my proposal, not verified in primary source): the 4B generates SQL from the new question with retrieval; keep if its result rows match the verified SQL, else keep only if the question passes a manual spot check of 50. Rows where the model matches show wording is unambiguous; rows where it fails but SQL is right are the valuable hard ones, so do NOT discard all of them: keep up to 30% of failures (Arctic keeps rows where >=1 of 10 samples is correct, which is the same idea).
5. Near-duplicate check vs the 214 golden items (difflib > 0.9, same as brief) and vs dev/test splits via `split_of`.

Held-out strategy: split by SQL skeleton group, not by row. Hold out 15% of skeleton groups as template-held-out validation; additionally keep the paraphrase-held-out set from section 3. Golden dev (136) is for tuning, test (78) for rare confirmation.

Learning-curve plan (1.5B first, cheap): train on 25 / 50 / 100% of v3 (about 1k / 2k / 4k rows), same hyperparameters, 3 seeds if time allows; report dev EX, paraphrase-held-out EX, JSON validity, invented-column rate. If 50->100% gains < 2 points (noise is about 1 question per 2 points at n=50, but at n=136 about 0.7 points per question), stop adding rows and improve quality instead. Ablations on top of 100%: drop C; drop B; add F; add D; CoT field.

What NOT to do:
- Do not add unfiltered LLM paraphrases or augmented rows (Arctic: neutral to negative when unfiltered, VERIFIED).
- Do not generate SQL from the question first without execution checks (SENSE critique; wrong labels).
- Do not let the generator see the golden questions or dev/test wording; do not use golden items as few-shot for verbalization.
- Do not train on empty-result or PII queries; do not drop needed tables in schema variants.
- Do not claim schema-shuffle or distractor gains: unverified until our ablation.
- Do not use thinking mode/CoT as the default for latency reasons until measured on our GPU.
- Do not treat a rising train-phrased val score as progress; only paraphrase-held-out and golden count.

## 5. Not verified in this note
Arctic training-data pipeline release status; DTS-SQL gains; JOLT-SQL details; Dr.Spider column-shuffle definition; OmniSQL last 24k chars (may contain more filter details); any benefit of repair-pair SFT; all percentages in section 4 (proposals).
