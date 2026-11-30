# Audit 03: leak and duplicate check (training arms vs golden set)

Task H3, read-only. Script: `scripts/audit/leak_audit.py` (prints JSON; run with `python scripts/audit/leak_audit.py --json <out>`).
Held-out list: `docs/audit/03-heldout-templates.txt`. No model server was used.

Labels: MEASURED = counted by the script on the files as they are now. COMPUTED = derived from those counts by hand. NOT VERIFIED = not checked.

Method
- Golden: 214 items, dev 136 / test 78, split by `t2sql.validation.splits.split_of`.
- Training rows: `data/training/arms/{A1,A2,A3}/{train,val,val_paraphrase}.jsonl`. Question = text after `## Question`; SQL = `sql` in the assistant JSON.
- SQL normalized with sqlglot (Postgres dialect name read from `data/profiles/saas.yaml`).
- Near SQL: difflib ratio > 0.9 on normalized SQL. Near question: token Jaccard > 0.85 AND difflib ratio > 0.85 (both required).
- Literals: string, date and integer literals from normalized SQL, plus dates and 2+ digit numbers in the question text. The pinned timestamp `2026-11-05 12:00:00+00` is excluded.

## Findings

**(1) Golden overlap, all three arms (MEASURED)**

| Check | A1 | A2 | A3 |
|---|---|---|---|
| Exact normalized SQL match with golden dev/test | 0 | 0 | 0 |
| Near SQL (difflib > 0.9), unique rows | 41 (37 train + 4 in val files) | 52 (48 train + 4 val) | 54 (50 train + 4 val) |
| Golden items hit by near SQL | 13 (dev 7, test 6) | 13 (dev 7, test 6) | 13 (dev 7, test 6) |
| Near question (Jaccard > 0.85 and difflib > 0.85) | 0 | 0 | 0 |
| Token Jaccard > 0.85 alone | 0 | 0 | 0 |

Notes: the near-SQL rows are "twins": same query shape, different constant or alias (for example 14 vs 30 days, or `ORDER BY channel` vs `ORDER BY n DESC`). None is a copy of a golden answer. The dev/test split does not stop this, because the twins sit under different training template names.

Golden items with at least one near-twin in A3 training (train rows, plus val rows marked VAL):

| Golden item | Split | A3 rows |
|---|---|---|
| commerce_04 | dev | L612 L616 L621 L636 L1022 L1024 L1891 L1892 L2119 L2120 L2772 L2773 L3070 L3685 L4057 L4126; VAL L70 L71 (val.jsonl); val_paraphrase L31 L32 |
| sales_hr_14 | dev | L492 L2131 L2132 L4131 L4132 |
| subscriptions_03 | dev | L791 |
| support_01 | dev | L1234 L3870 |
| support_09 | dev | L1234 L3870 |
| support_02 | dev | L1437 L3926 |
| support_10 | dev | L1437 L3926 |
| sales_hr_11 | test | L516 L2944 L2945 L3503 |
| subscriptions_04 | test | L778 L779 L780 L781 L1069 |
| subscriptions_16 | test | L1034 L1036 L1040 L3813 L3815 |
| support_11 | test | L524 L2171 L2172 |
| usage_03 | test | L534 L1976 L1977 L3669 L4080 |
| usage_04 | test | L1388 L1390 |

Totals for A3: 34 dev-twin hits and 24 test-twin hits (hit pairs; one row can hit two items). 7 of 136 dev items and 6 of 78 test items have a twin. A1 and A2 hit the same 13 golden ids. Line numbers are in each arm's own file (`L<n>` = 1-based line). Full per-arm lists are in the JSON from the script.

**(2) Template overlap with golden (MEASURED)**

- Training `meta.template` names share no string with golden `template` ids. Dev-template overlap = 0 and test-template overlap = 0 in all arms and files.
- That zero is weak evidence. Golden template names use a different naming scheme, so a name match cannot find a conceptual leak. The real overlap is the shape-level twins in (1).

**(3) Val versus train templates (MEASURED)**

- `val.jsonl`: 0 of 357 rows (0%) have a template seen in train. It is template-disjoint, which is the right design.
- `val_paraphrase.jsonl`: 75 of 75 rows (100%) have a template seen in train. These are paraphrases of trained templates.
- Why the paraphrase val is optimistic: the model has already seen the same SQL and close wording under the same template. Its loss and accuracy there measure recall of a template, not generalization. Use `val.jsonl` for early stopping. Treat `val_paraphrase.jsonl` as a memorization signal only.
- The val split is not leak-free for golden dev: the same 4 val-file rows in every arm (`val.jsonl` L70, L71 and `val_paraphrase.jsonl` L31, L32) are commerce_04 twins. They are a small tuning leak, not an answer leak.

**(4) Duplicates inside train (MEASURED)**

| | A1 | A2 | A3 |
|---|---|---|---|
| Train rows | 3066 | 3739 | 4241 |
| Exact duplicate rows (full messages) | 0 | 0 | 0 |
| Distinct normalized SQL | 1599 | 1599 | 2043 |
| Rows per SQL: 1 / 2 / 3 / 4 / 5 / 6+ | 843 / 45 / 711 / 0 / 0 / 0 | 600 / 271 / 399 / 256 / 62 / 11 | 1037 / 278 / 367 / 271 / 77 / 13 |
| Question clusters (same SQL, Jaccard > 0.8) | 7 clusters, 14 rows | 677 clusters, 1357 rows | 728 clusters, 1459 rows |

Clusters of same-SQL questions in A2 and A3 are mostly paraphrase rows (the same question reworded), as the arm design intends. The largest cluster is 3 rows in every arm. Why A1 has spikes at 1 and 3 rows per SQL was not checked (NOT VERIFIED).

**(5) Literal overlap with golden answers (MEASURED)**

- Dates: the only shared date-like literal is `2026-11-05` (the pinned day written without its time), in 37 / 43 / 51 rows (A1 / A2 / A3, all files). No other golden date appears in training.
- Ids: no golden integer id of 10 or more appears in training, except `10`, which is `LIMIT 10` and is noise (310 / 368 / 413 rows).
- Values: 43 distinct string literals in A3 match golden strings, all common vocabulary such as `pending`, `paid`, `canceled`, `open`, `succeeded`, `%Y-%m`. These are shared enums, not answers. No golden answer value is copied.
- Conclusion: no golden answer literal (id or date) is copied into training. The leak is at shape level (1), not at value level.

## Template-held-out validation proposal

- Rule: a template is held out if `sha256("heldout-v1:" + template)` first byte * 100 // 256 < 10. Fixed salt, frozen the same way as `splits.py`.
- Universe: the 1022 distinct training templates across A1 to A3 train files.
- Result: 109 templates held out (10.7%, COMPUTED).
- Rows held out from each arm's train file (MEASURED): A1 347 of 3066 (11.3%); A2 418 of 3739 (11.2%); A3 468 of 4241 (11.0%).
- Use: remove these templates (all kinds, including their paraphrases) from train, and use them as a validation set with no template overlap. Note that `val.jsonl` already has zero template overlap, so this proposal matters mainly for a stricter check that also covers paraphrases.
- Not applied: the arms and manifests are unchanged. Adopting this means regenerating the arm train files, which is a separate decision.

## Recommendations (COMPUTED from the above)

1. Do not treat `val_paraphrase.jsonl` as a generalization number. It is 100% template-seen.
2. Remove the 4 commerce_04 twins from `val.jsonl` before using it for model selection, or exclude commerce_04 from dev scoring. The shape overlap is small but real.
3. Consider dropping near-SQL twins of golden test items (about 24 A3 rows) from train, since they make the test split less informative. Test results on the 6 affected items may be optimistic.
4. Fix the constant-variation issue in training (`14` vs `30` days, `ORDER BY` order) only if the model is shown to memorize shapes. NOT VERIFIED.

## Not verified

- Whether the twin rows change model answers. That needs an eval run, which this audit did not do.
- Whether the within-train question clusters are harmful. They are expected paraphrases.
