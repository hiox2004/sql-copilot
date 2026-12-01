# 24 - Business rules moved into the dictionary (roadmap step 13)

Date: 2026-12-01. Scope: the checkers and trust layer no longer hard-code saas tables, columns,
status values, metric ids or wording. Those now live in `checks:` (and `match:` on metrics) in
`data/dictionaries/saas.yaml`. Behaviour for saas is unchanged. No model calls, no commits.

## 1. Inventory of saas literals (before)

| Module | Literals moved | Now in |
|---|---|---|
| `validation/definition_check.py` | tables `subscriptions`, `payments`, `support_tickets`, `login_events`; columns `mrr_cents`, `amount_cents`, `status`, `canceled_at`, `occurred_at`, `success`; values `active`, `past_due`, `trialing`, `canceled`, `succeeded`, `open`, `pending`; defaults 30 and 7 days; question regexes for MRR, revenue, open tickets, churn, active users, "this month"; the pinned month `2026-11`; all 20 flag codes and messages | `checks.definitions` (6 rules) |
| `validation/units_check.py` | `_cents` suffix; money words `dollar usd revenue amount mrr`; `orders`/`invoices` keys and scope words; `payments`; `order_id`/`invoice_id`; `subscriptions`; `active` values; population regex; 3 messages | `checks.units` |
| `retrieval/ambiguity.py` | defined terms (`mrr`, `churn`, `revenue`, `active user`, `this month`, `big account`, ...); 8 vague words with their clarifying questions | `checks.ambiguity` |
| `core/trust.py` | hard flags `money_in_cents`, `single_revenue_source`, `mrr_active_only`; their plain reasons | `checks.hard_flags`, `checks.reasons` |
| `retrieval/metric_match.py` | synonym text per metric id; time phrases per metric id (`revenue_this_month`, `churned_customers`, `active_users`) | `metrics.<id>.match` |

Generic English stays in code: negation and breakdown words, number words, day-count parsing,
"named period" words, the history words are now in the dictionary (`checks.history_question`).

## 2. Design

- `core/dictionary_models.py`: new optional `checks:` section, all models strict and frozen,
  unknown fields rejected. A `DefinitionRule` has one of three shapes (status / success / window
  checks on a table, optionally a summed measure; or a calendar rule). Its `flags` must name
  exactly the events its shape can raise, and every message's placeholders are checked. Regexes
  must compile. Table names are cross-checked against `tables`.
- `retrieval/active_dictionary.py` (new): the dictionary of the active profile (`PROFILE_ID`).
  Checkers that take `dictionary=None` use it, so existing call sites (pipeline, eval scripts,
  unit tests) keep their signatures and behaviour.
- A dictionary with no `checks:` section makes every checker silent (tested with northwind).

## 3. Behaviour check (identical for saas)

- Fingerprint: `check_units`, `check_definitions`, `detect_ambiguity`, `decide_state`, and
  `match_metric` over all golden questions, the saved RAG SQL (`rag_b1_hybrid_ex3`) and 45
  probe pairs (214 + 45 + 25 metric questions): 284 records, byte-identical before and after (flags, messages, verdict reasons,
  metric matches).
- `scripts/audit/eval_trust_offline.py`: output identical before and after.
- Unit tests: all existing tests pass unchanged (none weakened). New: `tests/unit/test_rules_in_dictionary.py`
  (16 test cases): a grep that fails if a moved saas literal returns to a checker module, the
  northwind silence test, and model rejection tests.
- `tests/integration/test_dictionary_vs_db.py`: 15 passed (DB up).
- `ruff check .`: passes.

## 4. Eval freeze

`saas.yaml` changed (content only: `checks:` and `match:` added, no golden change).
`python scripts/freeze_eval.py` then `--check`: OK. **Caveat:** the re-freeze also recorded
other uncommitted work in the tree: `src/t2sql/generation/prompt.py` has a new code hash
(`cd374e3f...` -> `467b7a0a...`), and the `hard/` and `northwind/` golden files and their
dictionary/profile are now in the frozen list. Those edits are not from this step. The owner of
`prompt.py` should confirm that change is intended before any run relies on the freeze.

## 5. Open items

1. **`data/dictionaries/saas_sem.yaml` is NOT updated (blocked).** It is a copy of saas.yaml
   with the views added. Its `metrics` must equal saas's, and `tests/unit/test_semantic_layer.py::test_sem_dictionary_is_raw_plus_the_five_views`
   now fails for that reason. Until the same `match:` hints and `checks:` section are copied
   there, the `saas_sem` profile has no business checks and no metric synonyms. This is a
   behaviour change for that profile. The write was outside this task's file list and was
   denied, so it is not done. Fix: copy the two additions from saas.yaml into saas_sem.yaml.
2. `pipeline.py` still calls the checkers without `dictionary=`. They fall back to the active
   profile, so the API is correct today. Passing the pipeline's dictionary explicitly is cleaner;
   that is the other agent's file.
3. Cents rule uses the `cents_suffix` setting (`_cents`), not the `unit: cents` tags. The tags
   also mark `subscription_events.mrr_cents_before/after`, which the suffix rule misses. Changing
   this would change behaviour, so it is kept as is. Decide whether to widen it.
4. `training/data_gen/gates.py` has its own copy of the definition rules. Not touched here.
5. `trust.py` imports the active dictionary lazily, so `core/` has no import-time dependency on
   `retrieval/`.
