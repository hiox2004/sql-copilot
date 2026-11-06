# 019 - Independent QA of the extra_patterns2 golden items (2026-11-07)

Scope: `data/eval/golden/extra_patterns2.yaml`, 40 items, 20 templates (2 paraphrases each).
Method: every question and SQL read against the business definitions in CLAUDE.md. Each
SQL executed (through `check_golden.py`, which runs Guard, execution, determinism and row cap),
and the key filters checked with direct queries against the `saas` database.

## Verification facts (MEASURED)
- `python scripts/check_golden.py data/eval/golden/extra_patterns2.yaml`: 0 failures, before and after edits.
- `csat_surveys`: scores 1 to 5, exactly one survey per ticket (265 rows, 265 distinct tickets).
- `subscription_events` upgrades/downgrades: latest event 2026-10-25, so **0 events in November**. The
  `xp2_sub_month_plan_changes` window is therefore 2026-10-01 to the pinned time; the question states it.
- `ticket_comments` with author_type `agent`: 890 on assigned tickets, **10 on unassigned tickets**
  (those 10 are dropped by any join to the assigned agent, which the question now says).
- Unassigned tickets: 10 in total, 0 of them resolved or closed (no effect on the resolve-hours item).
- Payments paid in November to the pinned time: 37 rows (revenue item is non-empty).
- Trialing orgs with no active/past_due subscription: 11 (matches the golden result).
- Tickets created or subscriptions canceled after the pinned time: 0.

## Per-item verdicts
Verdict key: ok = SQL and question agree, no change; fixed = wording changed so the question
matches the SQL and the definition (SQL unchanged, so result rows unchanged); ambiguous = left as is.

| id | verdict | what changed |
|---|---|---|
| xp2_support_status_counts_a | ok | - |
| xp2_support_status_counts_b | ok | - |
| xp2_support_unassigned_by_priority_a | fixed | "sorted by priority ascending" -> "sorted alphabetically by priority" (SQL sorts alphabetically; rank order would differ) |
| xp2_support_unassigned_by_priority_b | fixed | "ordered by priority" -> "ordered alphabetically by priority" |
| xp2_support_orgs_with_open_distinct_a | ok | - |
| xp2_support_orgs_with_open_distinct_b | ok | - |
| xp2_support_busy_agents_having_a | ok | - |
| xp2_support_busy_agents_having_b | ok | - |
| xp2_support_urgent_last_14_days_a | ok | window (pinned - 14 days, pinned] verified; no row at the boundary |
| xp2_support_urgent_last_14_days_b | ok | - |
| xp2_support_csat_by_category_a | ok | scale 1-5 and one survey per ticket verified |
| xp2_support_csat_by_category_b | ok | - |
| xp2_support_resolve_hours_by_team_a | fixed | "per agent team" -> "per team of the assigned agent" (team comes from the assigned agent in the join) |
| xp2_support_resolve_hours_by_team_b | ok | already said "team of the assigned agent" |
| xp2_support_top_agents_tiebreak_a | ok | - |
| xp2_support_top_agents_tiebreak_b | ok | - |
| xp2_support_priority_share_pct_a | fixed | "sorted by priority" -> "sorted alphabetically by priority" |
| xp2_support_priority_share_pct_b | fixed | "ordered by priority" -> "ordered alphabetically by priority" |
| xp2_support_unsurveyed_resolved_a | ok | - |
| xp2_support_unsurveyed_resolved_b | ok | - |
| xp2_support_team_agent_reply_tickets_a | fixed | added "team of the agent assigned to the ticket; unassigned tickets are left out" (the 10 unassigned agent comments are dropped by the SQL; the old wording did not say so) |
| xp2_support_team_agent_reply_tickets_b | fixed | same clarification as _a |
| xp2_sub_mrr_dollars_by_tier_a | ok | MRR definition (active + past_due, cents/100.0) matches CLAUDE.md |
| xp2_sub_mrr_dollars_by_tier_b | ok | - |
| xp2_sub_churn_last_30_days_a | ok | status canceled AND canceled_at in (pinned - 30d, pinned] |
| xp2_sub_churn_last_30_days_b | ok | - |
| xp2_sub_trial_only_orgs_a | ok | - |
| xp2_sub_trial_only_orgs_b | fixed | awkward "only paying-or-trial status is trialing" -> plain "trialing and no active or past_due subscription" (SQL unchanged) |
| xp2_sub_past_due_only_orgs_a | ok | - |
| xp2_sub_past_due_only_orgs_b | ok | - |
| xp2_sub_month_plan_changes_a | ok | template was widened from calendar month (no November events exist). Question now states the real window: 2026-10-01 00:00 UTC to the pinned time |
| xp2_sub_month_plan_changes_b | ok | same window stated in the question |
| xp2_sub_net_mrr_change_events_a | ok | - |
| xp2_sub_net_mrr_change_events_b | ok | - |
| xp2_sub_overdue_open_invoices_a | ok | status open AND due_at < pinned; dollars = cents/100.0 |
| xp2_sub_overdue_open_invoices_b | ok | - |
| xp2_sub_revenue_this_month_a | ok | succeeded payments, Nov 1 to pinned time, both orders and invoices (no filter on order_id/invoice_id, per CLAUDE.md) |
| xp2_sub_revenue_this_month_b | ok | - |
| xp2_sub_payment_status_pct_a | fixed | "sorted by status" -> "sorted alphabetically by status" |
| xp2_sub_payment_status_pct_b | fixed | "ordered by status" -> "ordered alphabetically by status" |

## Counts
- ok: 30
- fixed: 10 (wording only; no SQL changed, so no result rows changed)
- ambiguous left open: 0

## Notes
- No SQL was changed. Ids and templates are unchanged. Check: `check_golden.py` 0 failures.
- Not done here: the README row for 019 in `docs/results/README.md` (outside this task's file list).
- NOT VERIFIED: that the golden set test (`tests/integration/test_golden_set.py`) passes; not run in this QA.
