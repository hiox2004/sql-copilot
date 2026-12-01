# 23 - Northwind golden set review (before freeze)

Date: 2026-11-30. Reviewer: sql-auditor (independent). Commit `73b9ac6`, working tree dirty.
Scope: `data/eval/northwind/nw_golden.yaml` (50 items) against database `northwind`. No LLM calls. YAML not edited.
Standard: same as `docs/audit/18-hard-set-review.md` (every output column named, one definition per word, explicit periods, order_matters policy).

## Verdict: NO-GO for freezing as written. GO after the fixes below (wording only, plus 1 SQL fix).

| Verdict | Count |
|---|---|
| OK | **25** |
| FIX-WORDING | **24** |
| FIX-SQL | **1** |
| DROP | **0** |

MEASURED: `POSTGRES_DB=northwind scripts/check_golden.py --profile northwind ...` gives 0 failures. I also ran every item twice through Guard + read-only (all deterministic, at most 88 rows).

Three facts that decide it:
1. **No wrong gold SQL, but one LIMIT-1 tie.** nw_20: "Pavlova, Ltd." and "Specialty Biscuits, Ltd." both supply 4 current products. Gold picks one by alphabet.
2. **Column width (same issue as doc 18).** 20 items return columns the question does not ask for: the measured value next to a "which X" answer, id next to name, rank/place numbers, `order_id`, `title`. `results_match` rejects any column-count difference, so correct answers would score as wrong.
3. **Real second readings in 4 items:**
   - nw_05: average over all France orders vs shipped ones only (55.04 vs 55.96).
   - nw_23: "shipped ... in 1998" by order year vs ship year ($22,623.53 vs $27,008.57).
   - nw_48: "average order value" net, gross or with freight gives 2 vs 5 employees.
   - nw_09: discontinued products in or out (18 vs 17).

Good news (MEASURED):
- Customer country = ship country on all 830 orders, so "customers in X" vs "shipped to X" never splits.
- Float revenue (`real` columns) differs from a numeric-cast sum by 0.001 on $617k, well inside the scorer tolerance.
- No ties at the cutoffs in nw_16, 18, 22, 27, 29, 31, 34.

## Global fixes
- **G1 order_matters**: set `false` on every item except nw_18. Every multi-row result has a key column, and several have ties in the sort key: nw_10 (eight countries with 2 suppliers), nw_37 (rank ties are broken by name). The questions do not ask for an order.
- **G2 output columns**: the wordings below name each column.
- **G3 month labels** (nw_32, nw_35): gold returns `EXTRACT(MONTH)`, i.e. 1-12. A `date_trunc` month or a `'1997-01'` label can never match. The wording asks for the month number.
- **Partial years**: data runs 1996-07-04 to 1998-05-06. The named years are explicit, so this is not ambiguous. Readers should still know that 1996 and 1998 are partial. Optional: put this in the dictionary rule `dates_are_1996_1998`.

## Tuned HAVING thresholds (author note)
| item | threshold | result and margin | reads naturally? |
|---|---|---|---|
| nw_46 | > $100,000 | Dairy 115,388, Beverages 103,924; next is 82,658 | Yes, a round number with a wide margin. Keep. |
| nw_48 | > $1,700 | emp 2 1,718.15, emp 5 1,706.47; next is 1,693.60 | The number reads fine, but the margin is under 0.4% and "order value" has 3 readings. Keep 1,700 and define the value (see table). |
| nw_49 | > 130 orders | 153, 133; next is 122 | Acceptable. "130" is a slightly odd number, but there is no ambiguity. Keep. |

## Item table
| id | verdict | problem (MEASURED) | proposed question text / SQL |
|---|---|---|---|
| nw_01 | OK | paraphrase of nw_02 (shared template) | - |
| nw_02 | OK | - | - |
| nw_03 | OK | - | - |
| nw_04 | OK | - | - |
| nw_05 | FIX-WORDING | 2 of 77 France orders not shipped yet; "orders shipped to France" can exclude them (55.96 vs 55.04) | "What is the average freight charge on all orders whose ship-to country is France, including orders not shipped yet?" |
| nw_06 | OK | - | - |
| nw_07 | OK | - | - |
| nw_08 | OK | - | - |
| nw_09 | FIX-WORDING | 1 discontinued product is below its reorder level (18 vs 17); `<=` would give 22 | "How many products, including discontinued ones, have fewer units in stock than their reorder level?" |
| nw_10 | OK | G1 only | - |
| nw_11 | OK | - | - |
| nw_12 | OK | - | - |
| nw_13 | OK | - | - |
| nw_14 | OK | - | - |
| nw_15 | OK | G1 | - |
| nw_16 | FIX-WORDING | revenue column not asked | "Which product category earned the most revenue in 1997, and how much revenue was that in dollars?" |
| nw_17 | OK | - | - |
| nw_18 | FIX-WORDING | customer_id and company_name both returned (width). No tie at 10/11 (11,644.60 vs 11,338.55). Keep order_matters true. | "Who were the ten biggest customer companies by spending on orders placed in 1998? Show the customer ID, company name and spend in dollars." |
| nw_19 | OK | G1 | - |
| nw_20 | FIX-SQL | Tie at the top: Pavlova, Ltd. and Specialty Biscuits, Ltd. both have 4; `LIMIT 1` keeps one by name | Q: "Which supplier companies supply the most products that are not discontinued, and how many? List all suppliers tied for first." SQL: `WITH m AS (SELECT s.supplier_id, s.company_name, COUNT(*) AS product_count FROM products p JOIN suppliers s ON s.supplier_id = p.supplier_id WHERE p.discontinued = 0 GROUP BY s.supplier_id, s.company_name) SELECT company_name, product_count FROM m WHERE product_count = (SELECT MAX(product_count) FROM m) ORDER BY company_name` (2 rows, run) |
| nw_21 | OK | G1 | - |
| nw_22 | FIX-WORDING | count column not asked | "Which shipping company handled the most orders placed in 1997, and how many orders was that?" |
| nw_23 | FIX-WORDING | "shipped ... in 1998": order year (gold) vs ship year give different totals ($22,623.53 vs $27,008.57) | "What was the total revenue on orders placed in 1998 with the United Kingdom as the ship-to country?" |
| nw_24 | OK | G1; all years, as the question says nothing about a year | - |
| nw_25 | OK | - | - |
| nw_26 | OK | Names only, as asked. G1. | - |
| nw_27 | OK | - | - |
| nw_28 | OK | G1 | - |
| nw_29 | FIX-WORDING | freight column not asked | "Which shipping company charged the most freight in total over all orders, and what was that total?" |
| nw_30 | OK | - | - |
| nw_31 | FIX-WORDING | revenue column not asked. No ties for first place. | "For each product category, which single product earned the most revenue in 1997? Show the category, product name and revenue in dollars." |
| nw_32 | FIX-WORDING | monthly revenue column not asked; month label (G3) | "For each month of 1997, shown as the month number 1 to 12, give that month's revenue and the running total of revenue since January." |
| nw_33 | FIX-WORDING | order count and rank both returned; question names neither | "Rank the sales employees by the number of orders they took in 1997, highest first. Show the employee ID, the order count and the rank." |
| nw_34 | FIX-WORDING | `place` column not asked. No tie at 3rd/4th (closest gap is $581). 50 rows. | "Who were the top three customer companies by spend within each country in 1997? Show the country, their place (1 to 3), the company name and spend in dollars." |
| nw_35 | FIX-WORDING | revenue column not asked; month label (G3); January could be compared with Dec 1996 (gold leaves it empty) | "For each month of 1997, shown as the month number 1 to 12, give the revenue and the dollar change from the previous month within 1997 (January has no change)." |
| nw_36 | OK | - | - |
| nw_37 | FIX-WORDING | order count not asked (rank is) | "Rank customer companies by how many orders they placed in 1997, with companies on the same count sharing a rank. Show the company name, the order count and the rank." |
| nw_38 | FIX-WORDING | `customer_id` and `order_id` not asked; "which customers placed their second order ever" is awkward. 88 rows (CENTC has one order). | "For every customer company with at least two orders, show the customer ID, company name, order ID and date of its second order (ordered by date, then order ID)." |
| nw_39 | FIX-WORDING | id + name (width) | "Which customer companies never placed an order? Show the customer ID and company name." |
| nw_40 | FIX-WORDING | id + name (width) | "Which products were never ordered by a customer in Germany? Show the product ID and product name." |
| nw_41 | FIX-WORDING | `title` not asked; employees take orders, they do not ship them | "Which employees have never taken an order shipped to Mexico? Show the employee ID and job title." |
| nw_42 | FIX-WORDING | id + name (width). 1 row (product 15) because 1998 ends in May. A single exact answer is acceptable. | "Which products were not ordered at all in 1998? Show the product ID and product name." |
| nw_43 | FIX-WORDING | id + name (width) | "Which customer companies placed no orders in 1998? Show the customer ID and company name." |
| nw_44 | FIX-WORDING | id + description (width) | "Which sales territories have no employee assigned? Show the territory ID and territory name." |
| nw_45 | FIX-WORDING | count column not asked | "Which countries have more than ten customer companies, and how many does each have?" |
| nw_46 | FIX-WORDING | revenue column not asked. Threshold fine. | "Which product categories earned more than 100000 dollars in revenue in 1997, and how much did each earn?" |
| nw_47 | OK | - | - |
| nw_48 | FIX-WORDING | Gross (before discount) or freight-included readings give 5 or 3 employees instead of 2. Average column not named. | "Which employees have an average order value above 1700 dollars for orders placed in 1997, where order value is line revenue after discounts and excludes freight? Show the employee ID and the average." |
| nw_49 | FIX-WORDING | count column not asked | "Which shipping companies handled more than 130 of the orders placed in 1997, and how many each?" |
| nw_50 | OK | - | - |

## Not checked
- Leak check of these 50 questions against training data or the example store (not in scope).
- Whether naming every column makes items too easy. That is the cost of the exact-width scorer; a superset-column scorer would remove the need (not implemented).
- `difficulty` labels were not reviewed.
