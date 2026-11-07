# 024 - Round-trip check of LLM-written questions, v1 vs v2 prompt (2026-11-07)

MEASURED by `training/data_gen/roundtrip.py` (raw: data/training/roundtrip_report.jsonl for v1,
data/training/roundtrip_v2_sample.jsonl for v2). Method: for a seeded sample of SQL, give the base
Qwen3-4B-Instruct-2507 (Q4_K_M, retrieved gold tables + 1-2 distractors, prompt v2, no repair) each
LLM-written question, run its SQL through the Guard and the DB, and compare rows with the gold SQL.
A "pass" means the model reached the same rows from that wording. n = 40 SQL, so results are directional.

| | v1 verbalizer prompt | v2 prompt (SQL facts + literal gate) |
|---|---|---|
| Paraphrase questions passing | 40/80 = 50% | 53/77 = 68.8% |
| Template question for the same SQL | 27/40 = 67.5% | 25/40 = 62.5% |
| Paraphrase passes when template passes | 34/54 = 63% | 43/49 = 88% |
| Paraphrase passes when template fails | 6/26 = 23% | 10/28 = 36% |
| Drift suspects (template passes, paraphrase fails) | 20 (about 25% of paraphrases) | 6 of 49 (about 12%) |

A manual review of 240 v1 candidates (entry 021) estimated 30% drifted or wrong (one reviewer).
The v2 prompt adds a must-cover list of SQL facts (conditions, aggregates, ordering, limit, date window,
NULL rules), removes the "vague" style (55% bad) and drops candidates that omit a literal from the SQL.

Reading and caveats
- Most paraphrase failures sit on SQL the 4B also fails with the plain template question, so they reflect
  model difficulty, not bad wording. The drift suspects are the cleaner signal: about 25% -> 12%.
- The 4B wrote the questions it is then asked to answer (self-consistency bias). n=40 SQL, 2 samples each.
- The v2 sample was filtered by qfilter first (90 of 198 candidates kept); v1 was measured on unfiltered
  candidates, so the two columns are not a pure prompt-only comparison.
- Not measured: a manual drift review of v2 output; the full run (1,006 SQL verbalized, 887 kept) was not
  round-trip tested.
