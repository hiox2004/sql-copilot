"""Trust state for one answer: 'confident', 'check' or 'none'. Pure logic, no model, no database.

decide_state(agreement, flags, answered, dictionary=None) applies this rule, in order:

  1. 'none'      if not answered (the model gave no usable SQL or answer).
  2. 'check'     if agreement is None (not measured). The highest state possible is 'check'.
  3. 'confident' only if agreement == 1.0 AND there are no flags at all.
  4. 'check'     otherwise.

Flags come from the checks in validation (sanity, units_check, definition_check). A flag
whose code is a hard flag is a hard warning: it is listed first in the reasons and shown as
such. The generic hard flag is HARD_FLAGS below; a dictionary adds its own in `checks.hard_flags`.
Soft flags (for example empty_result) also move the state to 'check', as agreed.

The reasons are plain English for the UI. The generic wording is in PLAIN_REASONS below; a
dictionary adds or overrides wording in `checks.reasons`. Unknown codes fall back to the flag's
own message. When `dictionary` is None, the active profile's dictionary is used.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from t2sql.core.dictionary_models import Dictionary

State = Literal["confident", "check", "none"]

# Generic hard flags: true for any database. Dictionary-specific ones come from checks.hard_flags.
HARD_FLAGS = frozenset({"hit_row_cap"})

# Generic wording. Dictionary-specific wording comes from checks.reasons.
PLAIN_REASONS: dict[str, str] = {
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


def _rules(dictionary: Dictionary | None) -> tuple[frozenset[str], dict[str, str]]:
    """(hard flag codes, plain reasons) for this database."""
    # Imported here: core/ stays free of retrieval/ at import time.
    from t2sql.retrieval.active_dictionary import resolve_dictionary

    checks = resolve_dictionary(dictionary).checks
    return HARD_FLAGS | set(checks.hard_flags), {**PLAIN_REASONS, **checks.reasons}


def _reason(flag: _Flagged, hard: frozenset[str], reasons: dict[str, str]) -> str:
    text = reasons.get(flag.code, flag.message)
    if flag.code in hard:
        return f"Hard warning: {text}"
    return text


def decide_state(
    agreement: float | None,
    flags: Iterable[_Flagged],
    answered: bool,
    *,
    dictionary: Dictionary | None = None,
) -> TrustVerdict:
    """Trust state for one answer. See the module docstring for the rule."""
    if not answered:
        return TrustVerdict("none", ["The model did not return a usable answer."])

    hard, reasons_for = _rules(dictionary)
    flag_list = list(flags)
    reasons = [_reason(f, hard, reasons_for) for f in flag_list if f.code in hard]
    reasons += [_reason(f, hard, reasons_for) for f in flag_list if f.code not in hard]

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
