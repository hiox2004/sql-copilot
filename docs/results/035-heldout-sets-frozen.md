# 035 - Held-out sets written blind, reviewed and frozen (hard set, Northwind)

**Date:** 2026-12-01  **Commit:** 73b9ac6 + uncommitted  **Raw results:** none (no model runs)

## Hypothesis
Roadmap Phase 1: freeze evaluation data nobody tunes on, before any Phase 2 tuning, so the final
numbers can be trusted. Two sets: a fresh hard set on our schema, and a second database.

## Change
- **Hard set** `data/eval/hard/hard_a.yaml` + `hard_b.yaml`: 60 drafted by two Haiku agents under a
  blind rule (no access to example stores, probes or run results). Near-duplicate check against
  `examples_b1` + `examples_hand` (2,496 rows): 0 items with question similarity > 0.85 or SQL > 0.9.
  Opus review (`docs/audit/18-hard-set-review.md`): 12 OK, 33 wording, 12 SQL fixes (one wrong gold:
  hard_b_02 counted login rows, not users), 3 dropped. **57 items frozen.**
- **Second database: Northwind** (user choice; Ms-PL; `scripts/setup_northwind.sh`, pinned commit
  cd0ef28, SHA-256 checked, database `northwind`, 25 PII columns blocked for the read-only role).
  Dictionary `data/dictionaries/northwind.yaml`; 50 gold items `data/eval/northwind/nw_golden.yaml`
  written blind with explicit years (data is 1996-1998). Opus review (`docs/audit/23-...`): 25 OK,
  24 wording, 1 SQL (a tie hidden by LIMIT 1), 0 dropped. **50 items frozen.**
- Review lessons applied to both: every output column named in the question, one definition per term,
  calendar vs rolling windows stated, `order_matters: false` unless the question is about order.
- `scripts/check_golden.py --profile <id>` (with `POSTGRES_DB`) so the checker covers any database.
- `eval/FROZEN.json` now hashes the held-out files, Northwind dictionary and profile, and records
  `heldout: {hard: 57, northwind: 50}`. Golden dev/test unchanged (136 / 78).

## Setup
No model. All gold SQL passes `check_golden.py` (Guard, execution twice, <= 100 rows).

## Results
| Set | Items | Reviewed by | Wrong gold found | Frozen |
|---|---|---|---|---|
| Hard (our schema) | 57 | Opus | 1 (fixed) | yes |
| Northwind | 50 | Opus | 0 (1 tie fixed) | yes |

## What failed
First drafts were not freeze-ready: more than half the hard items returned columns the question
never asked for, which a row-comparing scorer would mark wrong even for a correct answer.

## Learned / next
A held-out set is only as good as its review: blind drafting stops leakage, but ambiguity and
unnamed columns would have made the final numbers look worse than the system is. These sets are
spent once, in Phase 3, after the Phase 2 configuration is frozen; tuning on them is not allowed.
Northwind will start with no example store (cold start), which is the point of the test.
