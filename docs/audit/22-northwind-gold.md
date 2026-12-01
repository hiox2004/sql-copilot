# 22 - Northwind dictionary and golden set (2026-11-30)

Scope: second database, after `docs/audit/19-northwind-setup.md`. Files added:
- `data/dictionaries/northwind.yaml`: finished dictionary, loads with `load_dictionary`.
- `data/eval/northwind/nw_golden.yaml`: 50 golden items, domain `northwind`.
- No model calls. No database writes. Training data and eval results were not opened.

## Dictionary
- 14 tables, 5 metrics (revenue, revenue_in_year, order_count, customer_count, discontinued_product_count), 6 terms.
- 25 PII columns flagged `pii: true`, matching the grants file in `data/schema_northwind/grants/copilot_ro.sql`
  (the draft flagged only 15).
- Metrics never use `{today}`. The year is an explicit integer parameter (`revenue_in_year`, default 1997).
- Revenue = `SUM(unit_price * quantity * (1 - discount))` over `order_details`. No payments table exists.

## Golden set: 50 items
| Pattern | Items | Count |
|---|---|---|
| Simple aggregates and filters | nw_01 to nw_15 | 15 |
| Multi-join | nw_16 to nw_30 | 15 |
| Window functions | nw_31 to nw_38 | 8 |
| Anti-joins | nw_39 to nw_44 | 6 |
| HAVING and ratios | nw_45 to nw_50 | 6 |

- Templates: 49. nw_01 and nw_02 share `nw_t01` (the only paraphrase pair).
- All time is explicit (year or month named). No PII columns are selected (scanned the file for the 25 names).

## Verification
- `scripts/check_golden.py` is hard-wired to the saas profile (`load_profile(... "saas.yaml")` and its dictionary).
  Its `check_item()` was reused, with the northwind profile and dictionary, from a scratch script
  (`scratchpad/nw_check.py`, not in the repo). Same checks: Guard, execution, two runs for determinism, row cap, NULL-only, `expect_empty`.
- Run: `POSTGRES_DB=northwind python nw_check.py` gives `items: 50`, `failures: 0`.

## Unsure items
- Thresholds in nw_46 (100000), nw_48 (1700) and nw_49 (130) were chosen after a probe query. The first guesses (200000, 2500, 200) returned zero rows. Treat them as tuned to this data.
- nw_40, nw_41, nw_42 were first written with zero-row answers, then reworded to add a filter (Germany, Mexico, 1998). Their final text is what is verified.
- Revenue uses `real` columns, so sums are float. Scoring rounds to 2 decimals, which should absorb this.
- nw_16 and nw_27 use `LIMIT 1`. Ties are unlikely but the tie-breaker is included.
- nw_38 ("second order ever") orders by order date, then order id.
- nw_06 ("staff members") counts employees. The answer is a count, so no personal data is shown.
