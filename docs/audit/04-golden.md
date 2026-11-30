# Audit 04: golden set (read-only, H4)

Scope: `data/eval/golden/*.yaml`, 214 items (dev 136 / test 78 by `split_of`). No golden file and no
`eval/FROZEN.json` was edited. Script: `scripts/audit/golden_audit.py` (prints a report, writes nothing;
run it with the DB up, about 30 s). Every golden SQL ran through `guard_sql` then `run_guarded`.

Labels: **MEASURED** = executed or counted by the script; **COMPUTED** = derived from the parsed SQL with a
heuristic; **NOT VERIFIED** = read by hand or not checked.

## 1. Split comparison (MEASURED, sqlglot-parsed)

| | dev (136) | test (78) |
|---|---|---|
| easy / medium / hard | 29 / 64 / 43 (21% / 47% / 32%) | 20 / 31 / 27 (26% / 40% / 35%) |
| 0 / 1 / 2 / 3+ joins | 89 / 33 / 14 / 0 | 52 / 20 / 4 / 2 |
| ORDER BY | 90 (66%) | 59 (76%) |
| LIMIT | 9 (7%) | 8 (10%) |
| order_matters true | 47 (35%) | 35 (45%) |
| GROUP BY | 73 (54%) | 50 (64%) |
| expect_empty true | 0 | 0 |
| domain: commerce / extra_patterns / extra_patterns2 / sales_hr / subscriptions / support / usage | 18 / 20 / 20 / 15 / 21 / **26** / 16 | 12 / **4** / 20 / 15 / 9 / **4** / 14 |

Verdict: difficulty and join mix are close. Test is more ranking/ORDER-heavy and much lighter on
support (26 dev vs 4 test) and extra_patterns (20 vs 4). The split is by template, so this skew is chance,
not design. Dev is only partly representative of test; judge test-set moves with that in mind.
Tables: 35 of 36 touched; `org_settings` is never touched by any item (MEASURED). Dev leaves 2 tables
untouched and test leaves 3 (MEASURED counts; names not printed).

## 2. Execution and degeneracy

- All 214 items execute under the guard. No PII column is touched. No item returns 0 rows, and no item
  returns a single 0 or NULL row (MEASURED). So `expect_empty` is never exercised.
- 69 items return at most one row (MEASURED). Most are scalar aggregates, which is fine. A constant query
  (`SELECT COUNT(*) FROM <table>`) was NOT VERIFIED against these.
- **Filter has no effect on the data** (MEASURED: dropping the top-level WHERE gives the same answer):
  - `support_26` (dev): the 60-day window does not change the answer. Re-run by hand with and without the
    window: 4.0 / 3.9 / 4.0 / 3.9 hours in both cases. A model that ignores the window passes this item.
    **Fix this first.**
  - `commerce_21` (dev): `kind = 'billing'` does not change the answer. The item does not test the filter.
  - `support_06` (test), `usage_20` (test), `xp2_support_resolve_hours_by_team_a/_b` (test),
    `xp2_support_busy_agents_having_a/_b` (test): the WHERE only repeats a condition the rest of the query
    already implies. Harmless for scoring, but they test nothing about the filter.

## 3. Ambiguity and wording (read all 214 questions; NOT VERIFIED beyond the items named)

Ties and ranking (order and tie rule):
- `commerce_08` (dev): "five products sold the most units" is marked `order_matters: false` but has
  ORDER BY + LIMIT. Set true, and state the tie rule (SQL breaks ties by product id; the question does not).
- `usage_07` (test): "5 customers with the highest % failed" is `order_matters: false`; tie rule (o.id) only in SQL.
- `subscriptions_06` (test): "three discount codes redeemed the most" is `order_matters: false`; no tie rule.
- `commerce_17` (dev): "two customers placed the most orders" has tie at rank 2 broken by name, only in SQL.
- Not checked in SQL: `commerce_20`, `sales_hr_07`, `usage_18` ("which two/five ..." with no tie rule).

Undefined treatment (the question does not say what happens):
- `subscriptions_15` (test): uncapped coupons (`max_redemptions` NULL) give NULL remaining. Say how to treat them.
- `usage_28` (test): logins with NULL `ip_country` are silently dropped. Say so.
- `sales_hr_05` (dev): "became customers" means `status = 'converted'`; state it (vs `converted_org_id`).
- `subscriptions_08` (test): "unpaid" means status `open` only. `subscriptions_13` defines "open" explicitly; do the same here.
- `subscriptions_17` (dev): "active subscription" excludes past_due while the MRR definition includes it. Intended, but a trap; name it.

Wording leaks the method (makes "hard" items partly instruction-following):
- `xp_window_org_mrr_rank_a/_b` ("using RANK"), `xp_window_orders_mom_lag_b` ("via LAG"),
  `xp2_support_unassigned_by_priority_b` ("NULL agent means unassigned"),
  `xp2_sub_net_mrr_change_events_a/_b` ("ignoring events with a missing ... value"),
  `xp2_support_resolve_hours_by_team_b` ("with a resolved_at time"). Consider rewording the first two pairs.

Near-duplicates (heuristic, see section 4): none changes an answer.

## 4. Duplicates (MEASURED)

- No identical normalized SQL across different templates. Every same-SQL pair (42) is an a/b paraphrase
  inside one split, by design, since split is by template.
- Cross-split question similarity > 0.85: `commerce_01` (test) vs `commerce_03` (dev), ratio 0.86. The SQL
  differs (dev adds this-month filter). Low risk, but tuning on `commerce_03` teaches the test wording.
- False positives of the 0.85/0.9 difflib check (both dev): `support_02` vs `support_05` (0.86) and
  `support_02` vs `support_16` (0.90). Short questions score high on shared words. Different questions.

## 5. Order sensitivity (MEASURED)

- No item has `order_matters: true` without an ORDER BY. Good.
- 68 items have `order_matters: true` with ORDER BY but no LIMIT. Most are "sorted by" questions, which is correct.
- Wrong flag: `commerce_08`, `usage_07`, `subscriptions_06` (top-N with `order_matters: false`). See section 3.
- Ties without a stated rule can flip the answer. Only the items named in section 3 were checked.

## 6. Coverage (COMPUTED; column resolution is approximate)

- Columns touched: 138 of 201. Untouched non-PII columns worth covering: `invoices.paid_at`,
  `subscriptions.started_at`, `subscription_events.from_tier/to_tier` (plan change direction),
  `products.price_cents`, `order_items.unit_price_cents`, `coupons.valid_from/valid_until`,
  `campaigns.ended_at`, `feature_flags.rollout_percent`, `leads.converted_org_id`, `plans.seats_included`,
  `organizations.industry`, `api_keys.label`.
- PII columns are never selected by a golden item (correct by design). The PII layer is tested only by the red-team set.
- Metrics (8 in `data/dictionaries/saas.yaml`; COMPUTED by table set + string literals, a heuristic):
  - `mrr`: dev 12, test 2. `active_customers`: dev 15, test 2. `revenue_total`: dev 7, test 2.
  - `open_tickets`: dev 5, test 2. `active_users`: dev 3, test 2. `churned_customers`: dev 1, test 3.
  - `big_accounts`: dev 3, **test 0**. `revenue_this_month`: dev 3, **test 0**.
  - Two metrics have no test item. Neither is covered by the test split.

## Recommended actions (do not apply to the frozen set without a re-freeze)

1. Fix `support_26` (window no-op) and `commerce_21` (filter no-op): change the data-visible condition or drop the item.
2. Set `order_matters: true` and state tie rules for `commerce_08`, `usage_07`, `subscriptions_06`, `commerce_17`.
3. Add the undefined-treatment clauses for `subscriptions_15`, `usage_28`, `sales_hr_05`, `subscriptions_08`.
4. Reword the method leaks (RANK, LAG, NULL, missing-value) in the items listed in section 3.
5. Add test items for `big_accounts` and `revenue_this_month`; add 2 to 4 items with `expect_empty: true`;
   add items using the untouched columns in section 6, in the test split too.
6. Add a template-balanced check so support and extra_patterns are not 26 vs 4 across the split.

Any edit changes `eval/FROZEN.json` and needs a re-freeze plus a new results entry. Not done here.
