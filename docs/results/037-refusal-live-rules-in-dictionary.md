# 037 - Refusal live in the product; business rules moved into the dictionary

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none new (no model runs)

## Hypothesis
Two engineering steps, no new numbers expected: (1) ship the v4 refusal contract (entry 036) and the
placeholder detector to the API and UI; (2) roadmap step 13, move saas-specific business rules out of
Python so a second database (Northwind) gets no false saas flags, with identical saas behaviour.

## Change
- `REFUSAL_CONTRACT` (default on, read only in `core/config.py`); API passes it; `pipeline.py` runs
  `validation/placeholder.is_placeholder` before verify/Guard (placeholder -> refused, nothing executed);
  API JSON has `refused` + `reason`, trust state `none`; Streamlit shows "Cannot answer: <reason>";
  `paired_stats` has an explicit `refused` class (counted as not correct).
- `data/dictionaries/saas.yaml`: new `checks:` section (definition rules, units, ambiguity terms, hard
  flags, reasons) and `match:` hints on metrics; `definition_check`, `units_check`, `ambiguity`,
  `trust`, `metric_match` read them. A dictionary without `checks:` (Northwind) produces no saas flags.
  New test fails if saas table names reappear in those modules.
- `saas_sem.yaml` given the same two additions (200 lines, copied verbatim, 0 lines removed) after a
  blocked sub-agent write; done in the main session with the user's approval.

## Setup
No model. Behaviour identity checked by a 284-record flag fingerprint (byte-identical) and the
offline trust audit (identical output). Eval freeze re-run once (dictionary content; no golden change).

## Results
| Check | Result |
|---|---|
| Unit + API + app tests | 1421 passed |
| ruff / freeze_eval --check | clean / OK |
| saas flag fingerprint before vs after | identical |
| Northwind dictionary through the checkers | no saas flags (by construction, tested) |

## What failed
A sub-agent's write to `saas_sem.yaml` was blocked by the auto-mode safety check; it was surfaced to the
user, not worked around. One known gap kept for identity: the cents rule keys on the `_cents` column
suffix, not on a unit tag.

## Learned / next
Rules as data, not code, is what makes the copilot portable: Northwind can now get its own `checks:`
without touching Python. Next: per-profile reference date ("today"), since Northwind data ends in 1998;
then serving measurement for the agreement check, and the `/trust` API flow.
