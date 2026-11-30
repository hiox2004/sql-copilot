"""Trust state for one answer: 'confident', 'check' or 'none'. Pure logic, no model, no database.

decide_state(agreement, flags, answered) applies this rule, in order:

  1. 'none'      if not answered (the model gave no usable SQL or answer).
  2. 'check'     if agreement is None (not measured). The highest state possible is 'check'.
  3. 'confident' only if agreement == 1.0 AND there are no flags at all.
  4. 'check'     otherwise.

Flags come from the checks in validation (sanity, units_check, definition_check). A flag
with a code in HARD_FLAGS is a hard warning: it is listed first in the reasons and shown as
such. Soft flags (for example empty_result) also move the state to 'check', as agreed.

The reasons are plain English for the UI. Unknown codes fall back to the flag's own message.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal, Protocol

State = Literal["confident", "check", "none"]

HARD_FLAGS = frozenset(
    {"money_in_cents", "single_revenue_source", "mrr_active_only", "hit_row_cap"}
)

PLAIN_REASONS: dict[str, str] = {
    "money_in_cents": "A money column is in cents, but the definition is dollars.",
    "single_revenue_source": "Revenue uses only orders or only invoices; it needs both.",
    "mrr_active_only": "MRR counts only active subscriptions; past_due should count too.",
    "hit_row_cap": "The result hit the row limit, so the answer may be cut off.",
    "empty_result": "The query returned no rows.",
    "all_null": "Every value in the result is empty.",
    "negative_amount": "An amount column has negative values.",
    "huge_scale": "The number is very large for this question; check the units.",
    "single_cell_zero": "The whole answer is a single zero.",
}


class _Flagged(Protocol):
    code: str
    message: str


@dataclass(frozen=True)
class TrustVerdict:
    state: State
    reasons: list[str] = field(default_factory=list)


def _reason(flag: _Flagged) -> str:
    text = PLAIN_REASONS.get(flag.code, flag.message)
    if flag.code in HARD_FLAGS:
        return f"Hard warning: {text}"
    return text


def decide_state(
    agreement: float | None,
    flags: Iterable[_Flagged],
    answered: bool,
) -> TrustVerdict:
    """Trust state for one answer. See the module docstring for the rule."""
    if not answered:
        return TrustVerdict("none", ["The model did not return a usable answer."])

    flag_list = list(flags)
    reasons = [_reason(f) for f in flag_list if f.code in HARD_FLAGS]
    reasons += [_reason(f) for f in flag_list if f.code not in HARD_FLAGS]

    if agreement is None:
        return TrustVerdict(
            "check",
            reasons + ["Agreement was not measured, so this answer is not confident."],
        )
    if agreement < 1.0:
        reasons.append(f"Only {agreement:.0%} of the sampled answers agree.")
    if agreement == 1.0 and not flag_list:
        return TrustVerdict("confident", ["All sampled answers agree and no checks were raised."])
    return TrustVerdict("check", reasons)
