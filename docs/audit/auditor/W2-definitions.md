# W2: business-definition checker (findings)

## What was built
- `src/t2sql/validation/definition_check.py`: `check_definitions(question, sql, *, sqlglot_dialect=None) -> list[Flag]`. `Flag` is a frozen dataclass (`code`, `message`). It flags only, never rewrites SQL. The dialect name is a keyword argument; the eval script gets it from `get_dialect(profile).sqlglot_name`, the same pattern as `scripts/audit/definition_audit.py`.
- Rules, each a question keyword gate plus sqlglot AST checks on the SELECTs that bind the relevant table:
  - MRR (subscriptions, status must be active + past_due): `mrr_status_missing`, `mrr_status_includes_excluded`, `mrr_status_incomplete`
  - Revenue (payments, status succeeded, dollars): `revenue_status_missing`, `revenue_status_not_succeeded`, `revenue_not_dollars`
  - Open tickets (status open + pending): `open_tickets_status_missing`, `open_tickets_status_wrong`
  - Churn (status canceled, canceled_at window, default 30 days): `churn_status_missing`, `churn_status_wrong`, `churn_window_missing`, `churn_window_mismatch`
  - Active users (successful login, default 7 days): `active_users_success_missing`, `active_users_success_wrong`, `active_users_window_missing`, `active_users_window_mismatch`
  - This month (pinned calendar month): `this_month_uses_now`, `this_month_rolling_window`, `this_month_no_month_bound`
- Anything the checker cannot read (CASE, NOT IN, OR chains, filters in another SELECT) is "unknown" and not flagged. Unparseable SQL gives no flags. Known limits are in the module docstring.
- `tests/unit/test_definition_check.py`: 41 tests with one passing and one flagged SQL per rule, a no-mention case per rule, and the known-limit behaviour. All pass.
- `scripts/audit/eval_signal_definitions.py`: reads `eval/results/rag_b1_hybrid_ex3.json`, joins each item to its golden question by id, keeps dev items only (`split_of`), and prints the 2x2 table and the flagged items. Read-only, no model calls.

## Measured (rag_b1_hybrid_ex3, dev, n=136, correct = `match` true)

| | correct | wrong | total |
|---|---|---|---|
| flagged | 2 | 0 | 2 |
| not flagged | 106 | 28 | 134 |
| total | 108 | 28 | 136 |

- Precision of "flag => wrong": 0/2 (0%). Recall of wrong answers: 0/28 (0%).
- Flagged items: `commerce_05` (revenue_not_dollars) and `subscriptions_17` (mrr_status_incomplete). Both are false alarms on correct answers. See caveats.
- Only 2 of the 28 wrong answers have a question that mentions a defined metric at all (both are "running revenue" questions). Their SQL already uses succeeded payments in dollars, so the checker is right to stay silent: their errors are in cumulative and month logic, not in a definition.

## Caveats (read these before using the numbers)
- **Dev only, n=136, one run.** Two flags is too few to estimate anything. The test split (78 items) has not been touched.
- **Rules come from CLAUDE.md**, not from the results. But I did look at dev results before writing the rules: the summary line (79.4% execution accuracy, by difficulty) and two raw items (commerce_02, commerce_26) to learn the JSON shape. After the eval I looked at the two flagged items and the wrong-answer question keywords, which is where the coverage count above comes from.
- **No rule was tuned on dev outcomes.** The two false alarms are real rule-design gaps, and I left them as they are so the dev numbers stay honest:
  - `revenue_not_dollars` fires on a percentage query (`100.0 * SUM(...) / NULLIF(SUM(...), 0)`). A ratio does not need `/ 100`. Possible fix, to be decided with the user: skip the dollar rule when the SQL divides by a non-100 expression.
  - `mrr_status_incomplete` fires on "MRR per active subscription", where the question narrows scope to active on purpose. Possible fix: skip the status rules when the question names its own status scope ("active subscriptions", "past due").
- **Recall is structurally low.** Most wrong answers are on metrics outside these six definitions (joins, rankings, cumulative logic). The checker can only ever see definition conflicts, so a low count here does not mean the checker is broken, but it also means it adds little to dev accuracy on this run.
- **Known silent spots by design:** MRR and revenue questions that talk about history; status breakdowns with GROUP BY; window checks on named periods (month, year, since, all time); revenue with no payments table; plan tier, customer = organization, and distinct counting (not in the requested rule list).
- **Next step, if wanted:** freeze the two fixes above first, then measure once on the frozen rules, and spend the test split once for the final number. Not done here.

## Housekeeping
- Regexes first drafted with word boundaries as backslash-b; converted to equivalent `(?<!\w)` / `(?!\w)` lookarounds so no file contains backslash-b, per the project rule. Behaviour unchanged (tests and eval output identical before and after).
- No existing file was edited. The only new files are the four listed above plus this note.

## Update 2026-11-24: two false alarms fixed by question scope

### What changed (`src/t2sql/validation/definition_check.py`)
- `mrr_status_includes_excluded`: a churn/cancel/lost question (`CHURN_CONTEXT_Q`) accepts a pure
  `status = 'canceled'` filter. The MRR lost to churn is summed over canceled rows, so the churn rule
  owns the status. Any other excluded status (trialing) is still flagged, and a MRR question without
  a churn or loss word is still flagged for canceled rows.
- `mrr_status_incomplete`: when the question contains the word "active" (`ACTIVE_SCOPE_Q`), the flag is
  silent. The question narrows the population on purpose ("MRR per active subscription").
  `mrr_status_includes_excluded` is unchanged by this.
- `mrr_status_missing` is unchanged. A lost-MRR query with no status filter is still flagged.

### Why it is principled
- Both rules compared the SQL against the MRR definition without asking what population the question
  names. The definition is for "MRR right now". "MRR lost" and "MRR per active subscription" name a
  different population, so the status filter should be judged against that population.
- The change reads the question, not the answer. It adds no dev-specific rule, and the checks
  stay syntactic: a regex on the question and the existing AST status state.
- The true positive is kept on purpose: "average MRR per customer in each industry" does not name an
  active scope, so a status = 'active' filter still gets `mrr_status_incomplete` (test added).

### Known limits after the change
- Any "active" word silences `mrr_status_incomplete`, including "active customers". CLAUDE.md says
  past_due is not an active customer, so a question about "active customers" with MRR summed over
  status = 'active' is now silent. This is a recall loss, accepted on purpose.
- The churn context accepts only a pure canceled filter. A mix such as canceled plus active still
  gets `mrr_status_includes_excluded`.
- `scripts/audit/eval_trust_offline.py` (C1) has its own `mrr_active_only` rule in `units_check.py`,
  which already skips questions that name the active population. This change does not touch it.

### Tests
- `tests/unit/test_definition_check.py`: three added tests. Suppressed churn context (the lost-MRR
  question on canceled rows gives no flag, and the same SQL is flagged for a plain MRR question).
  Suppressed explicit-active question ("MRR per active subscription"). Preserved true positive
  (industries question with status = 'active' still gives `mrr_status_incomplete`). 44 tests in the
  file, all passing.

### Honesty note: the probe set is no longer a clean held-out check for these two rules
- The two false alarms behind this change (`subscriptions_17` in dev, and the churn-MRR probe question
  reported in the task brief) were seen before the change, and the fixes were written after looking
  at them. The probe questions in this update are therefore not held-out evidence. Re-measure these two rules on the
  test split (not yet spent) before quoting any number for them.
- The fix was motivated by the two items and then generalized to the question wording. That is a
  principled rule, but it was not validated on new questions. The next check is a fresh set of
  churn-MRR and "per active" questions written without looking at SQL outputs.
