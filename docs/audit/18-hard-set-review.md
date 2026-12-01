# 18 - Hard held-out set review (before freeze)

Date: 2026-11-30. Reviewer: sql-auditor (independent). Commit `73b9ac6` (working tree dirty; `data/eval/hard/` untracked).
Scope: `data/eval/hard/hard_a.yaml`, `hard_b.yaml` (60 items). No LLM calls. YAML files not edited.
Every gold SQL and every probe ran through Guard + read-only role (same path as `scripts/run_sql.py`), twice each.

## Verdict: NO-GO for freezing as written. GO after the fixes below.

| Verdict | hard_a | hard_b | Total |
|---|---|---|---|
| OK | 9 | 3 | **12** |
| FIX-WORDING | 13 | 20 | **33** |
| FIX-SQL | 8 | 4 | **12** |
| DROP | 0 | 3 | **3** |

Three facts that decide it (all MEASURED):
1. **One gold answer is plainly wrong**: `hard_b_02` counts users through a LEFT JOIN to `login_events`, so `COUNT(u.id)` counts login rows, not users. Inflated in 92 organizations; gold returns 52 rows, the correct answer is 7.
2. **Exact-width scorer vs. extra columns**: `results_match` rejects any answer whose column count differs from gold (`result_compare.py` lines 60-66). 25+ golds return helper columns the question never asks for (counts, rank numbers, region, `org_id` next to `org_name`). A correct model answer would be scored wrong. Fix by wording (name every output column), not by SQL.
3. **Definition ambiguity**: "paying" customers include free-plan orgs ($0 MRR) in 6 items (a_07, a_15, a_21, b_01, b_04, b_27). "big account" means active enterprise in a_02 but any-status enterprise in a_17 (13 rows vs 5). "last month/quarter/year" (b_02, b_06, b_16, b_17, b_28) has a rolling and a calendar reading that give different rows (b_02: 7 vs 4; b_16: 4 vs 7 people).

After the fixes: 57 items (below the 60 target). Re-run `scripts/check_golden.py` on both files, then freeze.

## Global fixes (apply to all items)

- **G1 order_matters**: set `order_matters: false` on every item except `hard_a_08` and `hard_b_11`. Every other result has a key column (plan, month, team, rank...), so an unordered compare loses nothing. Ordered compare only adds false misses (model sorts by name, or ties such as a_02 BR/IN = 4 come back in another order). The questions mostly do not ask for any order.
- **G2 output columns**: the scorer needs the exact column count, so each question must name what to show. The wordings below do that.
- **G3 time labels** (a_05, a_06, b_18, b_26): dates are compared as ISO text, so `'2026-06'`, `DATE '2026-06-01'` and a timestamp never match. The wordings ask for `YYYY-MM` / `2026-Q1` labels. Better long-term fix: normalize month labels in the scorer (not done here).
- **G4 percentages**: "share" can come back as 0.166 or 16.6. Wordings say "percentage".
- **Duplicates**: b_04 is the same query as a_14 (same 26 orgs). b_03 is a_13 with a rank column. a_06 and b_26 overlap (kept, different month range after fixes).

## Item table

Data facts used below (MEASURED): 150 orgs, exactly one subscription per org, org names unique; payments link to exactly one of order/invoice; `refunds` = payments with status refunded (151 = 151); the 3 subscriptions started in Nov 2026 are all `trialing`; `feature_usage_daily` covers 139 of 150 orgs every 30 days; latest hire is 2026-04-14.

| id | verdict | problem (MEASURED unless noted) | proposed question text / SQL |
|---|---|---|---|
| a_01 | OK | G1 only | - |
| a_02 | OK | G1 (ties BR/IN, CA/UK) | - |
| a_03 | OK | G1; free row with $0 is correct | - |
| a_04 | FIX-SQL | 5 pro accounts tie at $149, so "top three" is arbitrary (gold picks by s.id). `tier_rank` column not asked. | Q: "Within each paid plan (pro and enterprise), who are the five biggest paying accounts (active or past due) by MRR? Show the plan, account name and MRR in dollars." SQL: same CTE, `SELECT plan_tier, org_name, mrr_cents / 100.0 AS mrr_dollars FROM ranked WHERE tier_rank <= 5` (5th/6th: ent 8500/8000, pro 149/139; 10 rows) |
| a_05 | FIX-WORDING | "how does it compare" = difference, percentage or up/down? Month label format (G3). No missing months (30 months, 30 rows). | "How many new subscriptions started in each calendar month (label months as YYYY-MM), and by how many did each month's count go up or down compared with the month before?" |
| a_06 | FIX-SQL | Author doubt confirmed: Nov 2026 is a partial month (58,515 vs 215,520, change -157,005). June's change uses May (computed before the filter); a model that filters first gets NULL. "whether it went up or down" invites a text column. | Q: "For each full calendar month from June to October 2026, how much revenue did we collect in dollars, and by how many dollars did it change from the previous month (compare June with May)? Label months as YYYY-MM." SQL: gold with `AND paid_at < TIMESTAMPTZ '2026-11-01 00:00:00+00'` in place of `paid_at <= ref` (5 rows) |
| a_07 | FIX-WORDING | "paying customers" = paid in window (gold) vs active/past_due subscription (a_15, a_21). | "How much revenue in dollars did each country bring in over the last 90 days, and how many different customers made at least one successful payment in that period?" |
| a_08 | OK | Author doubt cleared: no tie at cut (5th $7,000, 6th $5,500); "so far" is in the question. Keep order_matters true. | - |
| a_09 | OK | G1 | - |
| a_10 | OK | G1 | - |
| a_11 | FIX-WORDING | `surveys` column not asked (width). | "For each support team, what average satisfaction score did customers give, and how many surveys is each average based on?" |
| a_12 | OK | G1 | - |
| a_13 | FIX-SQL | Tie at the LIMIT: 3 orgs have 3 users, 6 have 2, then 45 tie at 1. Row 10 is picked by o.id. | Q: "Which organizations had at least two different users log in successfully in the last 7 days, and how many such users did each have?" SQL: gold without `LIMIT 10`, add `HAVING COUNT(DISTINCT u.id) >= 2` (9 rows) |
| a_14 | FIX-WORDING | Gold returns id + name; a model returning names only fails (width). | "List the IDs and names of customers with an active subscription where nobody has logged in successfully in the past 30 days." |
| a_15 | FIX-WORDING | 2 of the 4 gold orgs are on the free plan; "paying" excludes them for most readers (2 rows vs 4). | "List the IDs and names of customers with an active or past-due subscription (any plan, including free) that have never opened a support ticket." |
| a_16 | FIX-SQL | Author doubt confirmed: 1 row (sub 43, never invoiced). "still active" also fits past_due (11 past_due subs with late invoices). | Q: "Which pro or enterprise subscriptions with status active or past due have had no paid invoice in the last 60 days? Show the subscription ID and the organization name." SQL: `s.status IN ('active','past_due')`, window `interval '60 days'` (5 rows: 7, 29, 43, 54, 83; closest paid invoice outside is 9 h from the cutoff, inside either way for date-truncated windows) |
| a_17 | FIX-SQL | "big account" here = enterprise in any status (incl. 5 canceled, 3 trialing); the metric `big_accounts` and a_02 use active. 13 rows vs 5. | Q: "List the names of big accounts (organizations with an active enterprise subscription) that have never had a refund on any of their payments." SQL: add `AND s.status = 'active'` in the EXISTS, select `o.name` only (5 rows) |
| a_18 | FIX-SQL | Author doubt confirmed: 66 rows; 1 extra user has only failed attempts ("never logged in" = 67 under the success reading). `org_id` not asked. | Q: "List the IDs of users who have no login attempts recorded at all, successful or failed." SQL: `SELECT u.id AS user_id FROM users u WHERE NOT EXISTS (SELECT 1 FROM login_events l WHERE l.user_id = u.id) ORDER BY u.id` (66 rows, under 100) |
| a_19 | FIX-WORDING | `attempts` column not asked; "share" (G4). bank_transfer and paypal are 0.0% (fine, data). | "For each payment method, show the number of payment attempts in the last 90 days and the percentage of them that failed. Ignore methods with fewer than 20 attempts." |
| a_20 | FIX-WORDING | Count column not asked. | "Which plans have had more than 10% of all subscriptions ever started on them end in cancellation? Show each plan, how many subscriptions it has had in total, and the canceled percentage." |
| a_21 | FIX-WORDING | `paying_customers` counts free-plan orgs; "share" (G4). | "Which countries have at least three customers with an active or past-due subscription? For each, show that number of customers and the percentage of our total MRR it accounts for." |
| a_22 | FIX-WORDING | Count column not asked. | "For each priority level with at least five open or pending tickets, show the number of such tickets and the percentage of them that are billing issues." |
| a_23 | FIX-SQL | Author doubt confirmed: 1 row (only agent 5 >= 80%). team and count columns not asked. | Q: "Which support agents with ten or more assigned tickets have resolved or closed at least 75% of them? Show the agent ID and that percentage." SQL: select `a.id, resolved_pct`, threshold `>= 75` (6 rows; 6th 75.9, next 74.6) |
| a_24 | FIX-WORDING | Rank column not asked. No tie at cut (3rd: 20, 27, 35). | "Who are the top two agents on each support team by tickets resolved in the last 90 days? Show the team, each agent's rank within the team (1 or 2), the agent ID and the number resolved." |
| a_25 | FIX-WORDING | Rank column not asked. No tie at cut. | "In each country, which two customers brought in the most revenue over the last 90 days? Show the country, their rank (1 or 2), the customer name and the revenue in dollars." |
| a_26 | FIX-WORDING | Count column not asked; "share" (G4). | "For each support team, what percentage of the team's resolved or closed tickets did each agent handle? Show the team, agent ID, the agent's number of such tickets and the percentage." |
| a_27 | OK | G1 | - |
| a_28 | FIX-SQL | All 3 subscriptions started this month are `trialing`; summing their `mrr_cents` as "monthly revenue added" breaks the MRR definition (correct answer is $0 MRR). | Q: "How many new subscriptions started this month on each plan?" SQL: drop the MRR column (2 rows). Weak item; DROP is also acceptable. |
| a_29 | OK | G1 | - |
| a_30 | FIX-WORDING | `resolved_tickets` column not asked. | "For tickets resolved in the last 30 days, how many were resolved and what was the average number of hours from opening to resolution, by priority?" |
| b_01 | FIX-WORDING | "still paying us" includes the free plan in gold (free row = 17 users). | "Per plan tier, how many distinct users logged in successfully in the last 7 days, counting only organizations whose subscription is active or past due (free plan included)?" |
| b_02 | FIX-SQL | **Wrong gold**: `COUNT(u.id)` after LEFT JOIN to logins counts login rows (92 orgs inflated; 52 rows instead of 7). "last month": rolling 30 days = 7 rows, October = 4. "logged in" unspecified success. | Q: "Which organizations have five or more users but fewer than a third of those users logged in successfully in the last 30 days? Show the name, the number of users and the number who logged in." SQL: replace both `COUNT(u.id)` with `COUNT(DISTINCT u.id)` (7 rows) |
| b_03 | DROP | Near-duplicate of a_13. `LIMIT 10` is not in the question ("rank our organizations") and cuts inside a 45-way tie at 1. | - |
| b_04 | DROP | Same query as a_14 (same 26 orgs); also calls status-active orgs "paying" while a_15 uses active+past_due. | - |
| b_05 | DROP | Author doubt confirmed: degenerate, 100.0% in every tier (every paying org has feature usage in any 30-day window). | - |
| b_06 | FIX-WORDING | "last quarter" = last 90 days (gold) or Q3 2026. | "Which customers with an active subscription have not opened any support ticket in the last 90 days? List their names." |
| b_07 | FIX-WORDING | `region` column not asked. | "For each sales rep (show rep ID and region), how much MRR in dollars comes from the accounts they won, counting only accounts whose subscription is active or past due?" |
| b_08 | FIX-WORDING | `converted_accounts` column not asked. Checked: no org counted twice per region; won-opp path = `leads.status='converted'` path (90 = 90). | "For each sales region, how many customers did our reps convert through won deals, and how many of those now have an active enterprise subscription?" |
| b_09 | FIX-WORDING | Author doubt: SQL is right (all-time, both payment paths, distinct rep/org). `region` and `accounts` columns not asked. | "For each sales rep (show rep ID and region), what is the total all-time revenue in dollars from customers they won, and how many such customers are there?" |
| b_10 | FIX-WORDING | "In which regions ... the most" reads as a top-1 question; gold lists all 4 with count. | "For each sales region with at least five closed (won or lost) deals, show the number of closed deals and the win rate as a percentage." |
| b_11 | FIX-WORDING | region and opportunity_id not asked; "compare" could be a ratio or difference. Keep order_matters true. | "For each sales rep, show the rep ID, region, the ID and dollar value of their biggest won deal, and the average value of their won deals in dollars. Show the top ten reps by biggest deal." |
| b_12 | FIX-SQL | Author doubt confirmed: 1 row (APAC 1); "broken down by region" implies zero rows for the other regions, which gold drops. | Q: "For each sales region, how many sales reps have not won any deal in the last 90 days? Include regions where that number is zero." SQL: `SELECT sr.region, COUNT(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM opportunities o WHERE o.rep_id = sr.id AND o.stage = 'won' AND o.closed_at > TIMESTAMPTZ '2026-11-05 12:00:00+00' - interval '90 days' AND o.closed_at <= TIMESTAMPTZ '2026-11-05 12:00:00+00')) AS reps_without_recent_win FROM sales_reps sr GROUP BY sr.region ORDER BY sr.region` (APAC 1, EMEA 1, LATAM 0, NA 1; nearest win is 4 days inside the cutoff) |
| b_13 | FIX-WORDING | "sent or opened" is unclear (gold = no email event of any type); output columns not named. | "List the lead IDs and company names of leads with status qualified that have no email events of any kind." |
| b_14 | FIX-WORDING | Author doubt: SQL fine (Campaigns 0-6; Campaign 7's last lead is 2026-05-27, inside). `channel` not asked. | "Which marketing campaigns have not brought in a single new lead in the last 180 days? Show the campaign name, channel and budget in dollars." |
| b_15 | OK | No ties for 1st place in any channel. | - |
| b_16 | FIX-WORDING | Author doubt confirmed: "last year" = last 12 months (4 people) or calendar 2025 (7). "share" (G4). | "For each department, how many current employees were hired in the last 12 months, how many current employees are there in total, and what percentage of current staff are those recent hires?" |
| b_17 | FIX-WORDING | "last quarter" ambiguity. | "Which departments filed more than three expense claims in the last 90 days? Show the number of claims and the dollars of those claims that were approved or paid." |
| b_18 | FIX-SQL | Author doubt confirmed: Q4 2026 is partial (Oct 1-Nov 5), so its change is misleading; date label format (G3). No missing rep-quarters (32 = 8 x 4). | Q: "For each sales rep, how many deals (opportunities) were created in each full quarter of 2026 so far (Q1 to Q3, labeled like 2026-Q1), and what was the change from the previous quarter?" SQL: `created_at < TIMESTAMPTZ '2026-10-01 00:00:00+00'`, label `to_char(quarter_start, 'YYYY-"Q"Q') AS quarter` (24 rows) |
| b_19 | FIX-WORDING | "Which channels convert best" reads as top-1; columns not named. | "For each marketing channel with at least five leads, show the number of leads, how many converted, and the conversion rate as a percentage." |
| b_20 | OK | - | - |
| b_21 | FIX-SQL | Degenerate: answer is 0 (no hires after 2026-04-14), so many wrong queries score right. 180 days is also 0. | Q: "How many people hired since 1 January 2026 are still employed with us today?" SQL: `hired_at >= TIMESTAMPTZ '2026-01-01 00:00:00+00' AND hired_at <= TIMESTAMPTZ '2026-11-05 12:00:00+00' AND terminated_at IS NULL` (answer 3) |
| b_22 | FIX-WORDING | "share" (G4). | "Of the deals created in the last 90 days, what percentage have already been won, and how many deals is that based on?" |
| b_23 | FIX-WORDING | "enterprise customers" any status gives other numbers (support 436 vs 263). | "How many units from each product category did big accounts (organizations with an active enterprise subscription) buy in paid orders?" |
| b_24 | FIX-WORDING | "still waiting on us" conflicts with the dictionary: pending = "waiting on the customer". open-only reading = 1 row vs 4. | "Which organizations placed more than three paid orders in the last 90 days and also have more than one open ticket (status open or pending)? Show the name, paid orders and open tickets." |
| b_25 | OK | - | - |
| b_26 | FIX-WORDING | Last row is partial Nov 2026; label format (G3). Keep the SQL, say it in the question. | "Month by month (label months as YYYY-MM, include the current month so far), how much revenue did we collect in dollars, and by how many dollars was each month higher or lower than the one before?" |
| b_27 | FIX-WORDING | "no longer have a paying subscription": gold keeps 8 trialing orgs (never paid) and excludes 31 free-plan orgs. | "Which customers came from a converted sales lead but now have no active or past-due subscription? List their names." |
| b_28 | FIX-WORDING | "last month" ambiguity (usage data covers October too). HAVING >= 5 does not filter anything (all 12 features pass); harmless. | "Which product features were used by at least five different customers in the last 30 days? Show the feature name, number of customers and total event count." |
| b_29 | FIX-WORDING | won_deals count not asked. No ties at 1st place. | "In each sales region, which rep has won the most deals so far in 2026, and how many deals did they win?" |
| b_30 | FIX-WORDING | Count columns not asked; "ever-employed" phrasing. | "Which departments have had at least one person leave? Show the department, the number who left, the total number of people ever employed there, and the percentage who left." |

All proposed FIX-SQL queries were run (Guard + read-only, twice, deterministic, <= 100 rows). Script and SQL: scratchpad `fixes.yaml`, not in the repo.

## Author doubts, answered
- a_06 confirmed (partial month, LAG before filter). a_08 cleared. a_16 confirmed (1 row). a_18 confirmed (66 vs 67). a_23 confirmed (1 row).
- b_02 worse than doubted (wrong SQL). b_05 confirmed (drop). b_09 cleared (wording only). b_12 confirmed. b_14 cleared (wording only). b_16 confirmed. b_18 confirmed.

## Not checked
- Whether the wording fixes leak the answer shape too much (naming columns makes items easier). This is the price of an exact-width scorer; the alternative is a scorer that accepts a superset of columns (READ: not implemented).
- No leak check of these 60 questions against `data/training/` or the example store (not in scope).
- Session time zone assumed UTC (results show `Etc/UTC`); not tested under another TZ.
